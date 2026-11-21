package org.example;

import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import io.netty.channel.ChannelOption;
import org.example.trace.TraceContext;
import org.example.trace.TraceRestTemplateInterceptor;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.http.MediaType;
import org.springframework.http.client.SimpleClientHttpRequestFactory;
import org.springframework.http.client.reactive.ReactorClientHttpConnector;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.client.RestTemplate;
import org.springframework.web.reactive.function.client.WebClient;
import org.springframework.web.servlet.mvc.method.annotation.SseEmitter;
import reactor.core.Disposable;
import reactor.netty.http.client.HttpClient;

import java.time.Duration;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.concurrent.atomic.AtomicBoolean;

import static net.logstash.logback.argument.StructuredArguments.kv;

@RestController
@RequestMapping("/api")
public class ChatController {

    private static final Logger log = LoggerFactory.getLogger(ChatController.class);

    /** 缓存 Key 前缀，避免和其他业务共用 Redis 时冲突 */
    private static final String CACHE_PREFIX = "nl2sql:q:";
    private static final Duration CACHE_TTL = Duration.ofHours(1);
    /** 缓存回放时每次推给前端的字符数（视觉上的“打字”节奏交给前端控制） */
    private static final int REPLAY_CHUNK = 6;

    private final String pythonBaseUrl;
    private final long sseTimeoutMs;
    private final RestTemplate restTemplate;
    private final WebClient webClient;
    private final StringRedisTemplate redis;
    private final ObjectMapper objectMapper;

    public ChatController(@Value("${python.base-url:http://127.0.0.1:8000}") String pythonBaseUrl,
                          @Value("${python.timeout-ms:35000}") int timeoutMs,
                          @Value("${python.sse-timeout-ms:180000}") long sseTimeoutMs,
                          StringRedisTemplate redis,
                          ObjectMapper objectMapper) {
        this.pythonBaseUrl = pythonBaseUrl.endsWith("/")
                ? pythonBaseUrl.substring(0, pythonBaseUrl.length() - 1)
                : pythonBaseUrl;
        this.sseTimeoutMs = sseTimeoutMs;
        this.redis = redis;
        this.objectMapper = objectMapper;

        // 大模型调用慢，必须显式设置超时，否则线程会被一直占住
        SimpleClientHttpRequestFactory factory = new SimpleClientHttpRequestFactory();
        factory.setConnectTimeout(5000);
        factory.setReadTimeout(timeoutMs);
        this.restTemplate = new RestTemplate(factory);
        // 非流式链路：RestTemplate 出站时自动带上 X-Trace-Id
        this.restTemplate.getInterceptors().add(new TraceRestTemplateInterceptor());

        // 流式走 WebClient：Netty 的 responseTimeout 只约束“收到响应头”，
        // 不会因为模型生成得久就把流掐断（RestTemplate 的 readTimeout 会）
        HttpClient httpClient = HttpClient.create()
                .option(ChannelOption.CONNECT_TIMEOUT_MILLIS, 5000)
                .responseTimeout(Duration.ofMillis(Math.max(timeoutMs, 30000)));

        this.webClient = WebClient.builder()
                .baseUrl(this.pythonBaseUrl)
                .clientConnector(new ReactorClientHttpConnector(httpClient))
                .build();
    }

    /**
     * 流式问答：GET /api/ask/stream?query=xxx  →  text/event-stream
     * 帧格式：data:{"type":"delta","content":"SELECT"} ... data:{"type":"final","sql":...}
     * 为什么用 GET：浏览器 EventSource 只能 GET；前端用 fetch 读流，同样走 GET 最省事。
     */
    @GetMapping(value = "/ask/stream", produces = MediaType.TEXT_EVENT_STREAM_VALUE)
    public SseEmitter askStream(@RequestParam("query") String query) {
        SseEmitter emitter = new SseEmitter(sseTimeoutMs);
        AtomicBoolean closed = new AtomicBoolean(false);
        String cacheKey = CACHE_PREFIX + query;
        boolean cacheable = query != null && !query.isBlank();
        long startedAt = System.currentTimeMillis();

        // SSE 的回调跑在 Netty / 容器异步线程上，MDC 不会自动跟过去：
        // 先把 traceId 抓进局部变量，回调里用 TraceContext.runWith 手动补上，链路才不会断。
        final String traceId = TraceContext.currentTraceId();

        log.info("开始流式查询",
                kv("step", "stream_in"), kv("user_query", query),
                kv("cacheable", cacheable), kv("cacheKey", cacheKey));

        // 命中缓存就不必再烧一次 token，直接把答案“重放”成流，前端打字机效果不变
        if (cacheable) {
            String cached = cacheGet(cacheKey);
            if (cached != null) {
                log.info("缓存命中（流式重放）",
                        kv("step", "cache"), kv("status", "HIT_STREAM"), kv("cacheKey", cacheKey));
                replayFromCache(emitter, closed, cached, traceId, startedAt);
                return emitter;
            }
            log.info("缓存未命中", kv("step", "cache"), kv("status", "MISS"), kv("cacheKey", cacheKey));
        }

        Map<String, String> body = new HashMap<>();
        body.put("query", query);

        Disposable subscription = webClient.post()
                .uri("/chat/stream")
                .contentType(MediaType.APPLICATION_JSON)
                .accept(MediaType.TEXT_EVENT_STREAM)
                // 关键：traceId 在这里就写进请求头（此时还在 Tomcat 线程上），
                // 一旦进了 Reactor 线程再取 MDC 就已经是空的了
                .header(TraceContext.HEADER, traceId)
                .bodyValue(body)
                .retrieve()
                .bodyToFlux(String.class)          // SSE 解码后拿到的就是 data 载荷（单行 JSON）
                .subscribe(
                        payload -> TraceContext.runWith(traceId, () -> {
                            forward(emitter, closed, payload);
                            maybeCache(cacheKey, query, payload, cacheable);
                        }),
                        error -> TraceContext.runWith(traceId, () -> {
                            log.warn("Python 流异常", kv("step", "python_call"),
                                    kv("status", "FAILED"), kv("error", error.toString()),
                                    kv("duration_ms", System.currentTimeMillis() - startedAt));
                            sendError(emitter, closed,
                                    "调用 Python AI 服务失败（" + pythonBaseUrl + "）：" + error.getMessage());
                            finish(emitter, closed);
                        }),
                        () -> TraceContext.runWith(traceId, () -> {
                            log.info("Python 流结束", kv("step", "python_call"), kv("status", "SUCCESS"),
                                    kv("duration_ms", System.currentTimeMillis() - startedAt));
                            finish(emitter, closed);
                        })
                );

        // 浏览器关页面 / 超时：立刻掐断上游，别让 Python 继续生成
        emitter.onCompletion(() -> TraceContext.runWith(traceId, () -> {
            closed.set(true);
            subscription.dispose();
            log.info("SSE 连接已关闭", kv("step", "stream_out"),
                    kv("duration_ms", System.currentTimeMillis() - startedAt));
        }));
        emitter.onTimeout(() -> TraceContext.runWith(traceId, () -> {
            log.warn("SSE 连接超时", kv("step", "stream_out"), kv("status", "TIMEOUT"),
                    kv("duration_ms", System.currentTimeMillis() - startedAt));
            closed.set(true);
            subscription.dispose();
            emitter.complete();
        }));
        emitter.onError(e -> TraceContext.runWith(traceId, () -> {
            log.warn("SSE 连接异常", kv("step", "stream_out"), kv("status", "ERROR"),
                    kv("error", e.getMessage()));
            closed.set(true);
            subscription.dispose();
        }));

        return emitter;
    }

    /** 非流式接口保留，老前端/排障用 */
    @PostMapping("/ask")
    public Object askAgent(@RequestBody QueryRequest request) {
        long startedAt = System.currentTimeMillis();
        String query = request == null ? null : request.getQuery();
        boolean cacheable = query != null && !query.isBlank();
        String cacheKey = CACHE_PREFIX + query;

        if (!cacheable) {
            log.warn("请求参数为空", kv("step", "ask_in"), kv("status", "BAD_REQUEST"));
            return Map.of("code", 400, "trace_id", TraceContext.currentTraceId(), "data", "query 不能为空");
        }

        log.info("收到查询请求", kv("step", "ask_in"), kv("user_query", query));

        if (cacheable) {
            String cached = cacheGet(cacheKey);
            if (cached != null) {
                log.info("缓存命中", kv("step", "cache"), kv("status", "HIT"), kv("cacheKey", cacheKey),
                        kv("duration_ms", System.currentTimeMillis() - startedAt));
                try {
                    return withTraceId(objectMapper.readValue(cached, new TypeReference<Map<String, Object>>() {}));
                } catch (Exception e) {
                    log.warn("缓存反序列化失败，忽略缓存",
                            kv("step", "cache"), kv("status", "ERROR"), kv("error", e.getMessage()));
                }
            }
        }

        Map<String, String> requestBody = new HashMap<>();
        requestBody.put("query", query);

        Object result;
        long pythonStartedAt = System.currentTimeMillis();
        try {
            result = restTemplate.postForObject(pythonBaseUrl + "/chat", requestBody, Map.class);
            log.info("调用 Python AI 服务成功", kv("step", "python_call"), kv("status", "SUCCESS"),
                    kv("target", pythonBaseUrl), kv("duration_ms", System.currentTimeMillis() - pythonStartedAt));
        } catch (Exception e) {
            log.error("调用 Python AI 服务失败", kv("step", "python_call"), kv("status", "FAILED"),
                    kv("target", pythonBaseUrl), kv("duration_ms", System.currentTimeMillis() - pythonStartedAt),
                    kv("error", e.getMessage()));
            Map<String, Object> error = new HashMap<>();
            error.put("code", 502);
            error.put("trace_id", TraceContext.currentTraceId());
            error.put("user_query", query);
            error.put("generated_sql", "");
            error.put("data", "调用 Python AI 服务失败（" + pythonBaseUrl + "）：" + e.getMessage());
            return error; // 失败结果不写缓存
        }

        if (cacheable && result != null) {
            cacheSet(cacheKey, result);
        }

        log.info("查询处理完成", kv("step", "ask_out"), kv("status", "SUCCESS"),
                kv("user_query", query), kv("duration_ms", System.currentTimeMillis() - startedAt));
        return withTraceId(result);
    }

    // ==================== 带 traceId 的响应体 ====================

    /**
     * 把当前 traceId 回填进响应体，前端/调用方可以直接拿去对日志。
     * 缓存命中的 JSON 里带的是上一次请求的 trace_id，必须覆盖成当前值，否则排查会被误导。
     */
    @SuppressWarnings("unchecked")
    private Object withTraceId(Object result) {
        if (result instanceof Map<?, ?> map) {
            ((Map<String, Object>) map).put("trace_id", TraceContext.currentTraceId());
        }
        return result;
    }

    // ==================== SSE 细节 ====================

    /** 把上游的一帧 JSON 原样转给前端 */
    private void forward(SseEmitter emitter, AtomicBoolean closed, String payload) {
        if (closed.get() || payload == null) {
            return;
        }
        String data = payload.trim();
        if (data.startsWith("data:")) {         // 兜底：万一拿到的是未解码的原始 SSE 行
            data = data.substring(5).trim();
        }
        if (data.isEmpty() || data.startsWith(":") || "[DONE]".equals(data)) {
            return;
        }
        try {
            emitter.send(SseEmitter.event().data(data));
        } catch (Exception e) {
            // 客户端断开属于正常现象，只记 debug，不要刷堆栈
            closed.set(true);
            log.debug("SSE 推送失败，连接已断开: {}", e.getMessage());
            emitter.completeWithError(e);
        }
    }

    /**
     * 缓存回放：把已缓存的 SQL 切块成 delta 帧 + final 帧，
     * 这样前端仍然是同一套渲染逻辑，且省掉一次大模型调用。
     */
    private void replayFromCache(SseEmitter emitter, AtomicBoolean closed, String cachedJson,
                                 String traceId, long startedAt) {
        try {
            Map<String, Object> cached = objectMapper.readValue(
                    cachedJson, new TypeReference<Map<String, Object>>() {});
            String sql = String.valueOf(cached.getOrDefault("generated_sql", ""));
            String data = String.valueOf(cached.getOrDefault("data", ""));
            String status = String.valueOf(cached.getOrDefault("status", "ok"));

            sendRaw(emitter, closed, "{\"type\":\"start\"}");
            for (int i = 0; i < sql.length(); i += REPLAY_CHUNK) {
                String piece = sql.substring(i, Math.min(i + REPLAY_CHUNK, sql.length()));
                Map<String, Object> delta = new LinkedHashMap<>();
                delta.put("type", "delta");
                delta.put("content", piece);
                sendRaw(emitter, closed, objectMapper.writeValueAsString(delta));
            }
            Map<String, Object> fin = new LinkedHashMap<>();
            fin.put("type", "final");
            fin.put("status", status);
            fin.put("sql", sql);
            fin.put("data", data);
            fin.put("cached", true);
            fin.put("trace_id", traceId);
            sendRaw(emitter, closed, objectMapper.writeValueAsString(fin));
            sendRaw(emitter, closed, "{\"type\":\"done\"}");

            log.info("缓存重放完成", kv("step", "stream_out"), kv("status", "OK"),
                    kv("generated_sql", sql), kv("duration_ms", System.currentTimeMillis() - startedAt));
        } catch (Exception e) {
            log.warn("缓存回放失败，降级为实时请求",
                    kv("step", "cache"), kv("status", "ERROR"), kv("error", e.getMessage()));
            sendError(emitter, closed, "读取缓存失败，请重新提问");
        } finally {
            finish(emitter, closed);
        }
    }

    /** 只缓存成功结果（被安全拦截 / 报错的不缓存，避免把错误固化下来） */
    private void maybeCache(String cacheKey, String query, String payload, boolean cacheable) {
        if (!cacheable || payload == null) {
            return;
        }
        try {
            Map<String, Object> frame = objectMapper.readValue(
                    payload, new TypeReference<Map<String, Object>>() {});
            if (!"final".equals(frame.get("type")) || !"ok".equals(frame.get("status"))) {
                return;
            }
            Map<String, Object> result = new HashMap<>();
            result.put("code", 200);
            result.put("user_query", query);
            result.put("generated_sql", frame.getOrDefault("sql", ""));
            result.put("data", frame.getOrDefault("data", ""));
            result.put("status", "ok");
            // 必须按 cacheSet 的返回值打日志，否则 Redis 挂了也会打印“写缓存成功”
            if (cacheSet(cacheKey, result)) {
                log.info("写缓存成功", kv("step", "cache"), kv("status", "SET"),
                        kv("cacheKey", cacheKey), kv("ttl", "1h"));
            }
        } catch (Exception e) {
            log.debug("落缓存失败：{}", e.getMessage());
        }
    }

    private String cacheGet(String cacheKey) {
        try {
            return redis.opsForValue().get(cacheKey);
        } catch (Exception e) {
            // Redis 不可用不能拖垮主流程，降级直连 Python
            log.warn("缓存读取失败，降级直连 Python",
                    kv("step", "cache"), kv("status", "ERROR"), kv("error", e.getMessage()));
            return null;
        }
    }

    private boolean cacheSet(String cacheKey, Object value) {
        try {
            redis.opsForValue().set(cacheKey, objectMapper.writeValueAsString(value), CACHE_TTL);
            return true;
        } catch (Exception e) {
            log.warn("缓存写入失败", kv("step", "cache"), kv("status", "ERROR"), kv("error", e.getMessage()));
            return false;
        }
    }

    private void sendRaw(SseEmitter emitter, AtomicBoolean closed, String json) {
        if (closed.get()) {
            return;
        }
        try {
            emitter.send(SseEmitter.event().data(json));
        } catch (Exception e) {
            closed.set(true);
        }
    }

    private void sendError(SseEmitter emitter, AtomicBoolean closed, String message) {
        if (closed.get()) {
            return;
        }
        Map<String, Object> payload = new LinkedHashMap<>();
        payload.put("type", "final");
        payload.put("status", "error");
        payload.put("sql", "");
        payload.put("data", message);
        payload.put("message", message);
        payload.put("corrected", false);
        payload.put("trace_id", TraceContext.currentTraceId());
        try {
            emitter.send(SseEmitter.event().data(objectMapper.writeValueAsString(payload)));
            emitter.send(SseEmitter.event().data("{\"type\":\"done\"}"));
        } catch (Exception ignored) {
            // 连接已断，忽略
        }
    }

    /** 只 complete 一次，避免 onCompletion 里重复关闭 */
    private void finish(SseEmitter emitter, AtomicBoolean closed) {
        if (!closed.compareAndSet(false, true)) {
            return;
        }
        try {
            emitter.complete();
        } catch (Exception ignored) {
            // 已经结束
        }
    }
}

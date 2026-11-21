package org.example.trace;

import jakarta.servlet.AsyncContext;
import jakarta.servlet.AsyncEvent;
import jakarta.servlet.AsyncListener;
import jakarta.servlet.FilterChain;
import jakarta.servlet.ServletException;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.core.Ordered;
import org.springframework.core.annotation.Order;
import org.springframework.stereotype.Component;
import org.springframework.web.filter.OncePerRequestFilter;

import java.io.IOException;
import java.util.List;

import static net.logstash.logback.argument.StructuredArguments.kv;

/**
 * 每个 HTTP 请求的 traceId 生命周期管理：进入时生成/继承 -> 写入 MDC -> 打入口 INFO 日志
 * -> 请求结束打出口日志（含耗时、状态码）-> 清理 MDC。
 *
 * <p>order 设为最高优先级，保证它在业务代码（含 Controller、下游调用）之前执行，
 * 这样链路上任何一行日志都能拿到 traceId。
 *
 * <p>SSE（/api/ask/stream）是异步请求：controller 返回后 filter 就结束了，
 * 真正的响应还要流很久。这种请求的收尾日志交给 AsyncListener，否则耗时和状态码都是错的。
 */
@Component
@Order(Ordered.HIGHEST_PRECEDENCE)
public class TraceIdFilter extends OncePerRequestFilter {

    private static final Logger log = LoggerFactory.getLogger(TraceIdFilter.class);

    /** 静态资源和探针不打日志：docker-compose 每 15s 探一次 /index.html，否则日志会被刷屏 */
    private static final List<String> SKIP_PREFIXES = List.of("/health", "/actuator");
    private static final List<String> SKIP_SUFFIXES =
            List.of(".html", ".css", ".js", ".ico", ".png", ".jpg", ".svg", ".map", ".woff", ".woff2");

    @Override
    protected boolean shouldNotFilter(HttpServletRequest request) {
        String uri = request.getRequestURI();
        if (uri == null) {
            return false;
        }
        if (SKIP_PREFIXES.stream().anyMatch(uri::startsWith)) {
            return true;
        }
        return SKIP_SUFFIXES.stream().anyMatch(uri::endsWith);
    }

    @Override
    protected void doFilterInternal(HttpServletRequest request,
                                    HttpServletResponse response,
                                    FilterChain chain) throws ServletException, IOException {

        long startedAt = System.currentTimeMillis();

        // 1) 优先继承网关/上游传来的 traceId，没有才自己生成，保证一次端到端调用只有一个 ID
        String traceId = resolveTraceId(request.getHeader(TraceContext.HEADER));

        TraceContext.put(traceId);
        request.setAttribute(TraceContext.REQUEST_ATTR, traceId);
        // 2) 回写给前端：页面出问题时，用户报这个 ID 就能直接定位整条链路
        response.setHeader(TraceContext.HEADER, traceId);

        // traceId 不写进消息体：logback 会从 MDC 自动输出成独立字段，避免重复
        log.info("请求进入",
                kv("step", "http_in"),
                kv("method", request.getMethod()),
                kv("uri", request.getRequestURI()),
                kv("clientIp", clientIp(request)),
                kv("queryString", str(request.getQueryString())));

        try {
            chain.doFilter(request, response);
        } finally {
            String uri = request.getRequestURI();
            if (request.isAsyncStarted()) {
                // SSE：此刻还没开始推流，收尾日志由 AsyncListener 在流真正结束时补
                log.info("请求转为异步流式处理",
                        kv("step", "async_start"), kv("uri", uri),
                        kv("duration_ms", System.currentTimeMillis() - startedAt));
                registerAsyncEndLog(request, traceId, uri, startedAt);
            } else {
                log.info("请求结束",
                        kv("step", "http_out"), kv("uri", uri),
                        kv("status_code", response.getStatus()),
                        kv("duration_ms", System.currentTimeMillis() - startedAt));
            }
            // 3) 必须清理，否则 Tomcat 线程复用时 traceId 会串到下个请求
            TraceContext.clear();
        }
    }

    /** 异步请求（SSE）真正的收尾日志：流结束 / 超时 / 异常都在这里记，耗时才是准的 */
    private void registerAsyncEndLog(HttpServletRequest request, String traceId, String uri, long startedAt) {
        try {
            request.getAsyncContext().addListener(new AsyncEndLogger(traceId, uri, startedAt));
        } catch (IllegalStateException e) {
            // 流已经结束 / 已提交，拿不到 AsyncContext：收尾日志打不出来，但不能影响主流程
        }
    }

    /** 抽成内部类，避免 filter 里嵌三层匿名类；也方便这里用构造参数固化 traceId */
    private static final class AsyncEndLogger implements AsyncListener {

        private final String traceId;
        private final String uri;
        private final long startedAt;

        private AsyncEndLogger(String traceId, String uri, long startedAt) {
            this.traceId = traceId;
            this.uri = uri;
            this.startedAt = startedAt;
        }

        @Override
        public void onComplete(AsyncEvent event) {
            end(event, "COMPLETED");
        }

        @Override
        public void onTimeout(AsyncEvent event) {
            end(event, "TIMEOUT");
        }

        @Override
        public void onError(AsyncEvent event) {
            end(event, "ERROR");
        }

        @Override
        public void onStartAsync(AsyncEvent event) {
            // 用不到：本请求不会二次异步
        }

        private void end(AsyncEvent event, String outcome) {
            int status = event.getSuppliedResponse() instanceof HttpServletResponse resp ? resp.getStatus() : 0;
            long costMs = System.currentTimeMillis() - startedAt;
            // 回调线程的 MDC 是空的，必须把 traceId 显式带过来，日志才能和入口串上
            TraceContext.runWith(traceId, () -> log.info("异步流式请求结束",
                    kv("step", "async_out"), kv("uri", uri), kv("outcome", outcome),
                    kv("status_code", status), kv("duration_ms", costMs)));
        }
    }

    /** 上游传了合法值就用上游的（长度做个上限，防止被塞超长字符串污染日志） */
    private String resolveTraceId(String incoming) {
        if (incoming != null) {
            String trimmed = incoming.trim();
            if (!trimmed.isEmpty() && trimmed.length() <= 64) {
                return trimmed;
            }
        }
        return TraceContext.generate();
    }

    private String clientIp(HttpServletRequest request) {
        String forwarded = request.getHeader("X-Forwarded-For");
        if (forwarded != null && !forwarded.isBlank()) {
            int comma = forwarded.indexOf(',');
            return comma > 0 ? forwarded.substring(0, comma).trim() : forwarded.trim();
        }
        return str(request.getRemoteAddr());
    }

    private static String str(String value) {
        return value == null ? "" : value;
    }
}

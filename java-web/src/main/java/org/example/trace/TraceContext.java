package org.example.trace;

import org.slf4j.MDC;

import java.util.UUID;

/**
 * 全链路 traceId 的统一出入口。
 *
 * <p>traceId 存放在 SLF4J 的 MDC（Mapped Diagnostic Context）里，MDC 底层是 ThreadLocal，
 * 所以同一个线程上打的所有日志都会自动带上同一个 traceId——这正是 logback 日志模板
 * {@code %X{traceId}} 取值的来源，也是不用在每个 log.xxx() 里手写 traceId 的原因。
 */
public final class TraceContext {

    /** 上游透传 / 下游传递 traceId 的 HTTP 头，Java -> Python 也用这个头 */
    public static final String HEADER = "X-Trace-Id";

    /** MDC 里的 key，必须和 logback-spring.xml 中 %X{traceId} 保持一致 */
    public static final String MDC_KEY = "traceId";

    /** 放进 request attribute，Controller 里可用 @RequestAttribute 取 */
    public static final String REQUEST_ATTR = "traceId";

    private TraceContext() {
    }

    /** 取当前线程的 traceId，不在请求上下文里时返回 "-"，避免日志出现 null */
    public static String currentTraceId() {
        String traceId = MDC.get(MDC_KEY);
        return (traceId == null || traceId.isEmpty()) ? "-" : traceId;
    }

    public static void put(String traceId) {
        MDC.put(MDC_KEY, traceId);
    }

    /**
     * 清理 MDC。必须放在 finally 里调用：
     * Tomcat 线程是复用的，不清理会让下一个请求"继承"上一个请求的 traceId。
     */
    public static void clear() {
        MDC.remove(MDC_KEY);
    }

    /**
     * 生成 32 位 hex 的 traceId（去掉 UUID 的横线），足够唯一且不占日志宽度。
     * 上游没传 traceId 时才用，保证链路起点也能有 ID。
     */
    public static String generate() {
        return UUID.randomUUID().toString().replace("-", "");
    }

    /**
     * 在指定 traceId 的 MDC 上下文里执行一段逻辑，执行完恢复原值。
     *
     * <p>为什么需要它：MDC 是 ThreadLocal，只在发起请求的那个 Tomcat 线程上有效。
     * 而 SSE 场景下，WebClient 的 subscribe 回调跑在 reactor-http-nio 线程、
     * SseEmitter 的 onCompletion 回调跑在容器的异步派发线程——这些线程的 MDC 是空的，
     * 直接打日志会丢 traceId。用这个方法把 traceId 显式带过去，链路才不会断。
     */
    public static void runWith(String traceId, Runnable action) {
        String previous = MDC.get(MDC_KEY);
        MDC.put(MDC_KEY, traceId);
        try {
            action.run();
        } finally {
            if (previous == null) {
                MDC.remove(MDC_KEY);
            } else {
                MDC.put(MDC_KEY, previous);
            }
        }
    }
}

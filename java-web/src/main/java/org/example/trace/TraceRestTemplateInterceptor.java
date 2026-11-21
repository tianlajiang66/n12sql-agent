package org.example.trace;

import org.slf4j.MDC;
import org.springframework.http.HttpRequest;
import org.springframework.http.client.ClientHttpRequestExecution;
import org.springframework.http.client.ClientHttpRequestInterceptor;
import org.springframework.http.client.ClientHttpResponse;

import java.io.IOException;

/**
 * RestTemplate 出站拦截器：把当前线程 MDC 里的 traceId 塞进请求头，传给 Python 服务。
 *
 * <p>用拦截器而不是在每个调用点手写 header，好处是以后新增任何 Python 接口都会自动带上 traceId，
 * 不会漏。注意必须在 Controller 线程里同步调用 RestTemplate，MDC 才拿得到值
 * （若改成 @Async / 线程池，需手动传递 MDC，见 README 里的说明）。
 */
public class TraceRestTemplateInterceptor implements ClientHttpRequestInterceptor {

    @Override
    public ClientHttpResponse intercept(HttpRequest request,
                                        byte[] body,
                                        ClientHttpRequestExecution execution) throws IOException {
        String traceId = MDC.get(TraceContext.MDC_KEY);
        if (traceId != null && !traceId.isEmpty()) {
            request.getHeaders().set(TraceContext.HEADER, traceId);
        }
        return execution.execute(request, body);
    }
}

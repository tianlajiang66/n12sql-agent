# syntax=docker/dockerfile:1
# ---------- 阶段 1：用 Maven 在容器里构建，宿主机不需要装 JDK/Maven ----------
FROM maven:3.9-eclipse-temurin-17 AS build
WORKDIR /build

# 阿里云镜像，国内拉依赖快很多；不需要可删除这一行
COPY settings-docker.xml /root/.m2/settings.xml

# 先只拷 pom 预热依赖，pom 不变就能命中缓存
COPY pom.xml .
RUN mvn -B -ntp dependency:go-offline || true

COPY src ./src

# 产物是 target/app.jar（pom 里 finalName=app，并加了 spring-boot repackage）
RUN mvn -B -ntp clean package -DskipTests

# ---------- 阶段 2：只带 JRE 运行，镜像从 ~700MB 降到 ~200MB ----------
FROM eclipse-temurin:17-jre-alpine

ENV TZ=Asia/Shanghai \
    JAVA_OPTS="-XX:MaxRAMPercentage=75.0 -Dfile.encoding=UTF-8"

WORKDIR /app

RUN addgroup -S app && adduser -S -G app app
COPY --from=build /build/target/app.jar /app/app.jar
RUN chown -R app:app /app
USER app

EXPOSE 8080

ENTRYPOINT ["sh", "-c", "exec java $JAVA_OPTS -jar /app/app.jar"]

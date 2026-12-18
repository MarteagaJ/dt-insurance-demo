# syntax=docker/dockerfile:1
# Build context: services/policy-management-backend

# ---- build stage ----
FROM eclipse-temurin:21-jdk AS build
WORKDIR /build

COPY .mvn .mvn
COPY mvnw pom.xml ./
RUN chmod +x mvnw && ./mvnw -B -q dependency:go-offline

COPY src src
RUN ./mvnw -B -DskipTests package \
 && cp target/*.jar /build/app.jar

# OpenTelemetry Java agent, only used when OTEL_AUTO_INSTRUMENTATION=true (see entrypoint.sh)
ARG OTEL_JAVAAGENT_VERSION=2.34.0
ADD https://github.com/open-telemetry/opentelemetry-java-instrumentation/releases/download/v${OTEL_JAVAAGENT_VERSION}/opentelemetry-javaagent.jar /otel/opentelemetry-javaagent.jar
RUN chmod 0644 /otel/opentelemetry-javaagent.jar

# ---- runtime stage ----
FROM eclipse-temurin:21-jre

ENV APP_NAME=policy-management-backend \
    APP_JAR=/app/app.jar

RUN groupadd --gid 10001 lakeside \
 && useradd --uid 10001 --gid 10001 --no-create-home --home-dir /app --shell /usr/sbin/nologin lakeside \
 && mkdir -p /app /otel \
 && chown lakeside:lakeside /app

WORKDIR /app
COPY --from=build /otel/opentelemetry-javaagent.jar /otel/opentelemetry-javaagent.jar
COPY --from=build /build/app.jar /app/app.jar
COPY entrypoint.sh /app/entrypoint.sh

USER 10001:10001

EXPOSE 8090 61613 61616

ENTRYPOINT ["/bin/sh", "/app/entrypoint.sh"]

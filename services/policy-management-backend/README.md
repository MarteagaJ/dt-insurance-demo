# ![Lakeside Mutual Logo](../../resources/logo-32x32.png) Lakeside Mutual: Policy Management Backend

The Policy Management backend provides an HTTP resource API for the Customer Self-Service frontend and the Policy Management frontend. It also sends change events to
the Risk-Management server through an [ActiveMQ](http://activemq.apache.org/) message queue. Additionally, there are multiple message queues that are used to communicate
with the Customer Self-Service backend in order to handle insurance quote requests.

## IDE

To view and edit the source code, we recommend the official Eclipse-based IDE [Spring Tool Suite](https://spring.io/tools/sts) (STS). Other IDEs might work as well, but this application has only been tested with STS.

## Installation

The Policy Management backend is a [Spring Boot](https://projects.spring.io/spring-boot/) application and its dependencies are managed with [Apache Maven](https://maven.apache.org/). To get started, install Java and Maven:

1. Make sure you have [Java 21 or higher](https://adoptium.net/) installed.
2. Install Maven (see [https://maven.apache.org](https://maven.apache.org) for installation instructions). Note that most IDEs, such as the Spring Tool Suite, already contain a bundled copy of Maven. If this project is only built and launched from within the IDE, this step can be skipped.

## Launch Application

In order to launch the Policy Management backend, you can run the command `mvn spring-boot:run`. When startup is completed, the output should look like this:

```
2018-05-07 14:21:13.011  INFO 12773 --- [  restartedMain] c.l.policymanagement.DataLoader              : DataLoader has successfully imported all application dummy data, the application is now ready.
``` 

Alternatively, you can download and install the Spring Tool Suite:

1. Install Spring Tool Suite (you can download the IDE from [https://spring.io/tools/sts](https://spring.io/tools/sts))
2. Start Spring Tool Suite and create a new workspace or open an existing one
3. Import the project:<br>
      1. Go to File -> Import -> Maven -> Existing Maven Projects
      2. Select the `LakesideMutual` repository as the root directory
      3. Enable the check mark for the `policy-management-backend` project
      4. Click *Finish* to import the project
4. Right-click on the project and select Run As -> Spring Boot App to start the application

By default, the Spring Boot application starts on port 8090. Additionally, it provides an [ActiveMQ](http://activemq.apache.org/) message queue on ports 61613 (STOMP, used by the risk management server) and 61616 (OpenWire, used by the Customer Self-Service backend).

If any of these ports is already used by a different application, you can change it in the `src/main/resources/application.properties` file.

Warnings about a `java.net.ConnectException: Connection refused` can safely be ignored. See the [FAQ](../../docs/upstream/FAQ.md#im-getting-a-connection-refused-connect-exception-on-startup) for details.

## Springdoc Open API documentation
[Springdoc](https://springdoc.org/) is an automated JSON API documentation tool for APIs built with Spring.
To access the documentation for the Policy Management backend, go to [http://localhost:8090/swagger-ui/index.html](http://localhost:8090/swagger-ui/index.html). The native Swagger file is available at [http://localhost:8090/v3/api-docs](http://localhost:8090/v3/api-docs).

## Testing
To run the automated tests for the Policy Management backend, right-click on the project in the Spring Tool 
Suite and then click on `Run As -> JUnit Test`. The test classes are located in the `src/test/java` folder.

## Logging
The Policy Management Backend uses [SLF4J (Simple Logging Facade for Java)](https://www.slf4j.org) to write logs to the console. SLF4J loggers have various log levels to denote
the importance of a log entry. For example, `ERROR` log entries are considered more important than `WARN` log entries which in turn are more important than `INFO` log entries.
You can configure the granularity of the log output by setting the root level in the `src/main/resources/logback-spring.xml` file. By default it is set to `INFO` which means
that `DEBUG` log entries are not shown. Alternatively, you could change it to `DEBUG` to see all log output or you could change it to `WARN` to hide the `INFO` log entries
and only show warnings and errors.

The Policy Management Backend includes a `RequestTracingFilter` class which generates a random request ID for each HTTP request. This request ID is shown in the log output and it
can be used to correlate different log entries with each other. For example, when you delete a policy you get log output that looks like this:

```
2019-10-04 09:04:49.695 [http-nio-8090-exec-8] INFO 3208 c.l.p.i.PolicyInformationHolder - Creating a new policy for customer with id 'bunlo9vk5f' 
2019-10-04 09:04:49.746 [http-nio-8090-exec-8] INFO 3208 c.l.p.i.RiskManagementMessageProducer - Successfully sent a policy event to the risk management message queue. 
```

In this example, the number `3208` is the random request ID which means that both log entries were caused by the same HTTP request. From the log output we can see that
a new policy is created in the `PolicyInformationHolder` and then the `RiskManagementMessageProducer` sends a message to the Risk Management server via a message queue
in order to notify it about that new policy.

## Enabling Persistence
By default, the database will be re-created when the application is started and any changes that were made are lost. This is configured in `src/main/resources/application.properties` by the following setting:

```
spring.jpa.hibernate.ddl-auto=create-drop
```
If you want to persist your changes across restarts, change the setting to:
```
spring.jpa.hibernate.ddl-auto=update
```

## Spring Boot Admin
The application is configured to connect to the Spring Boot Admin on startup. See the [README](../spring-boot-admin/README.md#how-it-works) to learn more.

## Dynatrace demo extensions

| Variable | Default | Meaning |
|---|---|---|
| `CUSTOMERCORE_BASEURL` | `http://localhost:8110` | Customer Core base URL |
| `CUSTOMERCORE_APIKEY` | `999ab497f8ec1052` | API key sent to Customer Core |
| `AUTO_QUOTE_RESPONSE` | `true` | Answer new insurance quote requests automatically |
| `LAKESIDE_QUOTEREQUESTS_LISTLIMIT` | `200` | `GET /insurance-quote-requests` returns only the newest N (the list grows without bound under load; `?limit=0` returns all) |
| `LAKESIDE_POLICIES_LISTLIMIT` | `200` | `GET /customers/{id}/policies` returns only the newest N (same reason; `?limit=0` returns all) |
| `QUOTE_SERVICE_URL` | `http://localhost:8210` | quote-rating-service (`POST /api/quotes/rate`) |
| `BILLING_SERVICE_URL` | `http://localhost:8240` | billing-service (`POST /api/invoices`) |
| `QUOTE_VALIDITY_MINUTES` | `60` | How long an automatic quote stays valid (stands for the usual 30 days; expired quotes are checked every minute) |

**Automated quote flow**: 1-3 s after an insurance quote request arrives over ActiveMQ, the backend asks the quote-rating-service
for a premium (insurance type mapped to `auto`/`home`/`life`, the deductible and a product-specific coverage) and responds through
the same code path as the underwriter UI (`PATCH /insurance-quote-requests/{id}` with `QUOTE_RECEIVED`, the monthly premium,
the coverage as policy limit and an expiration `QUOTE_VALIDITY_MINUTES` later). If the rating service fails, a locally computed premium is used (WARN log).
The customer still accepts or rejects the quote in the self-service backend; once a policy is created (by acceptance or by
`POST /policies`), the first monthly premium invoice is opened asynchronously in billing-service (failures are only logged).

**Business-event log lines**: the Quote-to-Policy flow in Dynatrace parses these INFO messages, so keep their wording
(`business-observability/quote-to-policy/capture/pipeline-logs.json` matches the exact text):

* `Automatic quote: quote-rating-service rated request N (product) at P CUR per month (quoteId=Q)`
* `Automatic quote: quote-rating-service failed for request N (error); using the local premium P CUR` (fallback)
* `The insurance quote for request N has been accepted` / `... has been rejected`
* `Policy P issued for insurance quote request N (customer C, premium A CUR per month)`

Problem patterns:

* `policy.slowQuery` (`delayMs`, default 1500): `GET /policies`, `GET /policies/{id}` and `GET /customers/{id}/policies` run
  `SELECT pg_sleep(?)` on PostgreSQL (`Thread.sleep` on H2).
* `policy.messagingBacklog` (`delayMs`, default 5000): the insurance-quote-request JMS consumer sleeps before each message,
  so the queue backs up.


Common to all Spring Boot services (see [docs/ARCHITECTURE.md](../../docs/ARCHITECTURE.md)):

* **Container image**: built with `eclipse-temurin:21-jdk`, runs on `eclipse-temurin:21-jre` as a non-root user. `entrypoint.sh`
  honours `JAVA_OPTS` (default `-XX:MaxRAMPercentage=60.0 -XX:+ExitOnOutOfMemoryError`: heap at 60% of the container limit, leaving room for metaspace, threads and an injected OneAgent) and, when `OTEL_AUTO_INSTRUMENTATION=true`,
  adds the bundled OpenTelemetry Java agent (`/otel/opentelemetry-javaagent.jar`) with the export target resolved from
  `OTEL_EXPORT_TARGET`, `DT_ENV_URL`/`DT_API_TOKEN` or `OTEL_COLLECTOR_*` (section 6.2). OneAgent needs none of this.
* **Logging**: `LOG_FORMAT=json` switches the console output to JSON (logstash-logback-encoder, MDC included, so `trace_id`/`span_id`
  appear when present); anything else logs plain text.
* **Release info**: `APP_VERSION` and `DEPLOYMENT_ENV` are exposed at `/actuator/info` and in JSON logs. Health: `/actuator/health`.
* **Feature flags**: `FLAG_SERVICE_URL` (default `http://localhost:8200`) is polled every `FLAG_POLL_INTERVAL_SECONDS` (default 5);
  the client fails open (unreachable means every flag is off) and logs `feature flag <key> changed: ...` on every change.
* **PostgreSQL**: `SPRING_PROFILES_ACTIVE=postgres` uses `jdbc:postgresql://${DB_HOST:postgres}:${DB_PORT:5432}/${DB_NAME:policymanagement}`
  with `DB_USER`/`DB_PASSWORD` (default `lakeside`/`lakeside`), `ddl-auto=update` and a Hikari pool of at most 10 connections.
  Without a profile the embedded H2 database is used as before. Sample data is only loaded into empty tables.

# ![Lakeside Mutual Logo](../../resources/logo-32x32.png) Lakeside Mutual: Customer Management Backend

The Customer Management backend provides an HTTP resource API for the Customer Self-Service frontend and the Customer Management frontend.

## IDE 

To view and edit the source code, we recommend the official Eclipse-based IDE [Spring Tool Suite](https://spring.io/tools/sts) (STS). Other IDEs might work as well, but this application has only been tested with STS.

## Installation

The Customer Management backend is a [Spring Boot](https://projects.spring.io/spring-boot/) application and its dependencies are managed with [Apache Maven](https://maven.apache.org/). To get started, install Java and Maven:

1. Make sure you have [Java 21 or higher](https://adoptium.net/) installed.
2. Install Maven (see [https://maven.apache.org](https://maven.apache.org) for installation instructions). Note that most IDEs, such as the Spring Tool Suite, already contain a bundled copy of Maven. If this project is only built and launched from within the IDE, this step can be skipped.

## Launch Application

In order to launch the Customer Management backend, you can run the command `mvn spring-boot:run`. When startup is completed, the output should look like this:

```
2018-09-06 14:52:42.792  INFO 99285 --- [  restartedMain] l.c.CustomerManagementApplication : --- Customer Management backend started ---
``` 

Alternatively, you can download and install the Spring Tool Suite: 

1. Install Spring Tool Suite (you can download the IDE from [https://spring.io/tools/sts](https://spring.io/tools/sts))
2. Start Spring Tool Suite and create a new workspace or open an existing one
3. Import the project:<br>
      1. Go to File -> Import -> Maven -> Existing Maven Projects
      2. Select the `LakesideMutual` repository as the root directory
      3. Enable the check mark for the `customer-management-backend` project
      4. Click *Finish* to import the project
4. Right-click on the project and select Run As -> Spring Boot App to start the application

By default, the Spring Boot application starts on port 8100. If this port is already used by a different application, you can change it in the 
`src/main/resources/application.properties` file.

Warnings about a `java.net.ConnectException: Connection refused` can safely be ignored. See the [FAQ](../../docs/upstream/FAQ.md#im-getting-a-connection-refused-connect-exception-on-startup) for details.

## Springdoc Open API documentation
[Springdoc](https://springdoc.org/) is an automated JSON API documentation tool for APIs built with Spring. 
To access the documentation for the Customer Management backend, go to [http://localhost:8100/swagger-ui/index.html](http://localhost:8100/swagger-ui/index.html). The native Swagger file is available at [http://localhost:8100/v3/api-docs](http://localhost:8100/v3/api-docs).

<!-- There are currently no tests in this project. Once we have some, uncomment the following lines: -->
<!--## Testing
To run the automated tests for the Customer Self-Service backend, right-click on the project in the Spring Tool 
Suite and then click on `Run As -> JUnit Test`. The test classes are located in the `src/test/java` folder.-->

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
| `CUSTOMERCORE_APIKEY` | `9b93ebe19e16bbbd` | API key sent to Customer Core |

This service has no problem pattern of its own, but it runs the feature-flag client like every backend.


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
* **PostgreSQL**: `SPRING_PROFILES_ACTIVE=postgres` uses `jdbc:postgresql://${DB_HOST:postgres}:${DB_PORT:5432}/${DB_NAME:customermanagement}`
  with `DB_USER`/`DB_PASSWORD` (default `lakeside`/`lakeside`), `ddl-auto=update` and a Hikari pool of at most 10 connections.
  Without a profile the embedded H2 database is used as before. Sample data is only loaded into empty tables.

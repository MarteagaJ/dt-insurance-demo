#!/bin/sh
# Container entrypoint for the Lakeside Mutual Spring Boot services.
#
# * OneAgent (if present) instruments the JVM without any help from this script.
# * When OTEL_AUTO_INSTRUMENTATION=true the bundled OpenTelemetry Java agent is added and the
#   export target is resolved with the rules from docs/ARCHITECTURE.md section 6.2.
# * JAVA_OPTS is passed to the JVM (default: heap at 60% of the container limit, leaving room for
#   metaspace, threads and an injected OneAgent; exit on OOM).
#
# The Dynatrace API token is never written to the log.

APP_NAME="${APP_NAME:-spring-boot-service}"
APP_JAR="${APP_JAR:-/app/app.jar}"
OTEL_AGENT_JAR="/otel/opentelemetry-javaagent.jar"

log() {
	echo "[entrypoint] $*"
}

# Dynatrace accepts classic access tokens (dt0c01..., "Api-Token" scheme) and platform tokens
# (dt0s16..., "Bearer" scheme). DT_API_TOKEN_TYPE=platform|classic overrides the prefix detection.
dt_auth_header() {
	case "${DT_API_TOKEN_TYPE:-auto}" in
		platform) printf 'Bearer %s' "$DT_API_TOKEN" ;;
		classic) printf 'Api-Token %s' "$DT_API_TOKEN" ;;
		*)
			case "$DT_API_TOKEN" in
				"Bearer "* | "Api-Token "*) printf '%s' "$DT_API_TOKEN" ;;
				dt0s*) printf 'Bearer %s' "$DT_API_TOKEN" ;;
				*) printf 'Api-Token %s' "$DT_API_TOKEN" ;;
			esac
			;;
	esac
}

lower() {
	printf '%s' "$1" | tr '[:upper:]' '[:lower:]'
}

# Resource attributes collected so far (comma separated key=value pairs).
resource_attrs=""

# add_attr key=value: appends the pair unless the key is already present.
add_attr() {
	pair="$1"
	key="${pair%%=*}"
	if [ -z "$key" ] || [ "$key" = "$pair" ]; then
		return 0
	fi
	case ",${resource_attrs}," in
		*",${key}="*) return 0 ;;
	esac
	if [ -z "$resource_attrs" ]; then
		resource_attrs="$pair"
	else
		resource_attrs="${resource_attrs},${pair}"
	fi
}

JAVA_AGENT_OPTS=""

if [ "$(lower "${OTEL_AUTO_INSTRUMENTATION:-false}")" = "true" ]; then
	if [ ! -r "$OTEL_AGENT_JAR" ]; then
		log "OTEL_AUTO_INSTRUMENTATION=true but ${OTEL_AGENT_JAR} is missing; starting without the OpenTelemetry agent"
	else
		export OTEL_SERVICE_NAME="${OTEL_SERVICE_NAME:-$APP_NAME}"

		# Resource attributes (section 6.3). Values from an existing OTEL_RESOURCE_ATTRIBUTES win.
		if [ -n "${OTEL_RESOURCE_ATTRIBUTES:-}" ]; then
			old_ifs="$IFS"
			IFS=','
			for pair in $OTEL_RESOURCE_ATTRIBUTES; do
				add_attr "$pair"
			done
			IFS="$old_ifs"
		fi
		if [ -n "${APP_VERSION:-}" ]; then
			add_attr "service.version=${APP_VERSION}"
		fi
		add_attr "service.namespace=lakeside-mutual"
		add_attr "deployment.environment=${DEPLOYMENT_ENV:-demo}"
		for enrichment_file in /var/lib/dynatrace/enrichment/dt_metadata.properties /var/lib/dynatrace/enrichment/dt_host_metadata.properties; do
			if [ -r "$enrichment_file" ]; then
				while IFS= read -r line || [ -n "$line" ]; do
					case "$line" in
						''|'#'*) ;;
						*=*) add_attr "$line" ;;
					esac
				done < "$enrichment_file"
			fi
		done
		export OTEL_RESOURCE_ATTRIBUTES="$resource_attrs"

		# Export target (section 6.2).
		if [ -n "${OTEL_EXPORTER_OTLP_ENDPOINT:-}" ]; then
			target="standard"
		else
			target="$(lower "${OTEL_EXPORT_TARGET:-auto}")"
			if [ -z "$target" ] || [ "$target" = "auto" ]; then
				if [ -n "${OTEL_COLLECTOR_ENDPOINT:-}" ]; then
					target="collector"
				elif [ -n "${DT_ENV_URL:-}" ] && [ -n "${DT_API_TOKEN:-}" ]; then
					target="dynatrace"
				else
					target="none"
				fi
			fi

			case "$target" in
				dynatrace)
					if [ -z "${DT_ENV_URL:-}" ] || [ -z "${DT_API_TOKEN:-}" ]; then
						log "OTEL_EXPORT_TARGET=dynatrace requires DT_ENV_URL and DT_API_TOKEN; falling back to none"
						target="none"
					else
						export OTEL_EXPORTER_OTLP_ENDPOINT="${DT_ENV_URL%/}/api/v2/otlp"
						export OTEL_EXPORTER_OTLP_PROTOCOL="http/protobuf"
						export OTEL_EXPORTER_OTLP_HEADERS="Authorization=$(dt_auth_header)"
						export OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE="delta"
					fi
					;;
				collector)
					if [ -z "${OTEL_COLLECTOR_ENDPOINT:-}" ]; then
						log "OTEL_EXPORT_TARGET=collector requires OTEL_COLLECTOR_ENDPOINT; falling back to none"
						target="none"
					else
						export OTEL_EXPORTER_OTLP_ENDPOINT="${OTEL_COLLECTOR_ENDPOINT%/}"
						export OTEL_EXPORTER_OTLP_PROTOCOL="${OTEL_COLLECTOR_PROTOCOL:-http/protobuf}"
						if [ -n "${OTEL_COLLECTOR_HEADERS:-}" ]; then
							export OTEL_EXPORTER_OTLP_HEADERS="$OTEL_COLLECTOR_HEADERS"
						fi
						if [ "$(lower "${OTEL_COLLECTOR_METRICS_TEMPORALITY:-delta}")" = "cumulative" ]; then
							export OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE="cumulative"
						else
							export OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE="delta"
						fi
					fi
					;;
				none)
					;;
				*)
					log "Unknown OTEL_EXPORT_TARGET '${target}'; falling back to none"
					target="none"
					;;
			esac
		fi

		if [ "$target" = "none" ]; then
			export OTEL_TRACES_EXPORTER="none"
			export OTEL_METRICS_EXPORTER="none"
			export OTEL_LOGS_EXPORTER="none"
			log "OpenTelemetry agent enabled for ${OTEL_SERVICE_NAME}; OTel export is disabled (target=none)"
		else
			log "OpenTelemetry agent enabled for ${OTEL_SERVICE_NAME}; target=${target} endpoint=${OTEL_EXPORTER_OTLP_ENDPOINT} protocol=${OTEL_EXPORTER_OTLP_PROTOCOL:-default}"
		fi

		JAVA_AGENT_OPTS="-javaagent:${OTEL_AGENT_JAR}"
	fi
fi

JAVA_OPTS="${JAVA_OPTS:--XX:MaxRAMPercentage=60.0 -XX:+ExitOnOutOfMemoryError}"

# JAVA_AGENT_OPTS and JAVA_OPTS are intentionally unquoted so that they split into separate arguments.
# shellcheck disable=SC2086
exec java $JAVA_AGENT_OPTS $JAVA_OPTS -jar "$APP_JAR" "$@"

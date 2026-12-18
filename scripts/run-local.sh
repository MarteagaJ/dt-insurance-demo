#!/usr/bin/env bash
# Runs Lakeside Mutual on this machine WITHOUT containers, for development.
#
#   scripts/run-local.sh                 # every service whose toolchain is installed
#   scripts/run-local.sh customer-core quote-rating-service   # only these
#   scripts/stop-local.sh                # stop everything started here
#
# Defaults: Java services use H2 (no SPRING_PROFILES_ACTIVE), claims-service uses SQLite, billing-service
# keeps data in memory, flags persist to ./.local-data. Logs: ./.local-logs/<service>.log, PIDs: ./.local-logs/pids.
#
# There is no web-gateway locally. The frontends talk to the backends on their direct ports
# (8080/8090/8100), so the upstream portal flows work, but the new-service features of the portal
# (instant estimate, claims, payments, flags) expect the gateway paths: use `docker compose up` and
# http://localhost:8000 for the full experience.
#
# Optional env:
#   DT_ENV_URL / DT_API_TOKEN / OTEL_* / BIZEVENTS_ENABLED   passed through (docs/ARCHITECTURE.md §6)
#   WITH_ADMIN=true        also start spring-boot-admin (:9000)
#   NO_FRONTENDS=true      skip the three npm dev servers
#   WAIT_TIMEOUT=240       seconds to wait for the Java backends
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SVC_DIR="$ROOT/services"
LOG_DIR="$ROOT/.local-logs"
PID_DIR="$LOG_DIR/pids"
DATA_DIR="$ROOT/.local-data"
WAIT_TIMEOUT="${WAIT_TIMEOUT:-240}"
mkdir -p "$LOG_DIR" "$PID_DIR" "$DATA_DIR"

c_info=$'\033[1;34m'; c_ok=$'\033[1;32m'; c_warn=$'\033[1;33m'; c_err=$'\033[1;31m'; c_off=$'\033[0m'
info() { printf '%s[local]%s %s\n' "$c_info" "$c_off" "$*"; }
ok()   { printf '%s[local]%s %s\n' "$c_ok" "$c_off" "$*"; }
warn() { printf '%s[local]%s %s\n' "$c_warn" "$c_off" "$*" >&2; }
die()  { printf '%s[local]%s %s\n' "$c_err" "$c_off" "$*" >&2; exit 1; }

# Each background job gets its own process group, so stop-local.sh can stop mvnw/npm and their children.
set -m

# ----------------------------------------------------------------------------- service catalogue
# name|toolchain|port|health path
CATALOGUE="
customer-core|java|8110|/actuator/health
feature-flag-service|node|8200|/health
quote-rating-service|node|8210|/health
fraud-detection-service|dotnet|8230|/health
payment-gateway-mock|go|8250|/health
billing-service|go|8240|/health
policy-management-backend|java|8090|/actuator/health
customer-self-service-backend|java|8080|/actuator/health
customer-management-backend|java|8100|/actuator/health
claims-service|python|8220|/health
risk-management-server|node|50051|
spring-boot-admin|java|9000|/actuator/health
customer-self-service-frontend|npm|3000|/
customer-management-frontend|npm|3020|/
policy-management-frontend|npm|3010|/
"

field() { echo "$CATALOGUE" | awk -F'|' -v n="$1" -v f="$2" '$1==n {print $f}'; }
all_services() { echo "$CATALOGUE" | awk -F'|' 'NF>1 {print $1}'; }

# ----------------------------------------------------------------------------- prerequisites
have() { command -v "$1" >/dev/null 2>&1; }

java_ok() {
  have java || return 1
  local v
  v="$(java -version 2>&1 | awk -F'"' '/version/ {print $2; exit}')"
  [[ "${v%%.*}" -ge 21 ]] 2>/dev/null
}
node_ok()   { have node && have npm && [[ "$(node -p 'process.versions.node.split(".")[0]')" -ge 20 ]]; }
python_ok() { have python3 && python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)'; }
go_ok()     { have go; }
dotnet_ok() { have dotnet && dotnet --list-sdks 2>/dev/null | grep -q '^8\.'; }

TOOLS_YES=" "; TOOLS_NO=" "   # cache (plain strings: works with macOS bash 3.2)
check_tool() {
  local t="$1"
  [[ "$TOOLS_YES" == *" $t "* ]] && return 0
  [[ "$TOOLS_NO" == *" $t "* ]] && return 1
  local fn hint
  case "$t" in
    java)   fn=java_ok;   hint="Java 21+ (e.g. brew install --cask temurin@21, or sdk install java 21-tem)" ;;
    node|npm) fn=node_ok; hint="Node.js 20+ and npm (e.g. brew install node@22, or nvm install 22)" ;;
    python) fn=python_ok; hint="Python 3.11+ (3.12 recommended; brew install python@3.12)" ;;
    go)     fn=go_ok;     hint="Go 1.23+ (brew install go)" ;;
    dotnet) fn=dotnet_ok; hint=".NET 8 SDK (brew install --cask dotnet-sdk@8, or https://dot.net)" ;;
  esac
  if "$fn"; then TOOLS_YES="$TOOLS_YES$t "; return 0; fi
  TOOLS_NO="$TOOLS_NO$t "
  warn "Missing toolchain '$t': install $hint"
  return 1
}

port_busy() {
  if have lsof; then lsof -nP -iTCP:"$1" -sTCP:LISTEN >/dev/null 2>&1
  else (exec 3<>"/dev/tcp/127.0.0.1/$1") 2>/dev/null; fi
}

running() {
  local f="$PID_DIR/$1.pid"
  [[ -f "$f" ]] && kill -0 "$(cat "$f")" 2>/dev/null
}

# ----------------------------------------------------------------------------- environment
# Shared variables (docs/ARCHITECTURE.md §3, §6), pointed at localhost.
export APP_VERSION="${APP_VERSION:-local}"
export DEPLOYMENT_ENV="${DEPLOYMENT_ENV:-local}"
export LOG_FORMAT="${LOG_FORMAT:-text}"
export DT_RELEASE_VERSION="$APP_VERSION" DT_RELEASE_PRODUCT=lakeside-mutual DT_RELEASE_STAGE="${DT_RELEASE_STAGE:-local}"
export OTEL_EXPORT_TARGET="${OTEL_EXPORT_TARGET:-auto}"
export OTEL_AUTO_INSTRUMENTATION="${OTEL_AUTO_INSTRUMENTATION:-false}"
export BIZEVENTS_ENABLED="${BIZEVENTS_ENABLED:-true}"
export FLAG_SERVICE_URL="http://localhost:8200"
export FLAG_POLL_INTERVAL_SECONDS="${FLAG_POLL_INTERVAL_SECONDS:-5}"
export CUSTOMERCORE_BASEURL="http://localhost:8110"
export CUSTOMERCORE_APIKEY="${CUSTOMERCORE_APIKEY:-b318ad736c6c844b}"
unset SPRING_PROFILES_ACTIVE DB_HOST || true

svc_env() {
  # Per-service variables, printed as KEY=VALUE lines for `env`.
  echo "DT_TAGS=dt-insurance-demo-service=$1"
  echo "OTEL_SERVICE_NAME=$1"
  case "$1" in
    policy-management-backend)
      echo "QUOTE_SERVICE_URL=http://localhost:8210"
      echo "BILLING_SERVICE_URL=http://localhost:8240"
      echo "AUTO_QUOTE_RESPONSE=${AUTO_QUOTE_RESPONSE:-true}" ;;
    customer-self-service-backend)
      echo "POLICYMANAGEMENT_TCPBROKERBINDADDRESS=tcp://localhost:61616" ;;
    customer-core|customer-management-backend)
      ;;
    spring-boot-admin) ;;
    risk-management-server)
      echo "ACTIVEMQ_HOST=localhost"; echo "ACTIVEMQ_PORT=61613" ;;
    feature-flag-service)
      echo "PORT=8200"; echo "FLAG_STATE_FILE=$DATA_DIR/flags-state.json" ;;
    quote-rating-service)
      echo "PORT=8210" ;;
    claims-service)
      echo "PORT=8220"
      echo "POLICYMANAGEMENT_BASEURL=http://localhost:8090"
      echo "FRAUD_SERVICE_URL=http://localhost:8230"
      echo "BILLING_SERVICE_URL=http://localhost:8240"
      echo "FRAUD_APPROVAL_THRESHOLD=${FRAUD_APPROVAL_THRESHOLD:-0.7}"
      echo "SQLITE_PATH=$DATA_DIR/claims.db" ;;
    fraud-detection-service)
      echo "PORT=8230"; echo "ASPNETCORE_URLS=http://localhost:8230" ;;
    billing-service)
      echo "PORT=8240"; echo "PAYMENT_GATEWAY_URL=http://localhost:8250" ;;
    payment-gateway-mock)
      echo "PORT=8250" ;;
    customer-self-service-frontend)
      echo "PORT=3000"; echo "BROWSER=none"
      echo "REACT_APP_CUSTOMER_SELF_SERVICE_BACKEND=http://localhost:8080"
      echo "REACT_APP_POLICY_MANAGEMENT_BACKEND=http://localhost:8090"
      echo "REACT_APP_CUSTOMER_MANAGEMENT_BACKEND=http://localhost:8100" ;;
    customer-management-frontend)
      echo "PORT=3020"; echo "BROWSER=none"
      echo "REACT_APP_CUSTOMER_SELF_SERVICE_BACKEND=http://localhost:8080"
      echo "REACT_APP_CUSTOMER_MANAGEMENT_BACKEND=http://localhost:8100"
      echo "REACT_APP_POLICY_MANAGEMENT_FRONTEND=http://localhost:3010" ;;
    policy-management-frontend)
      echo "VUE_APP_POLICY_MANAGEMENT_BACKEND=http://localhost:8090"
      echo "VUE_APP_CUSTOMER_MANAGEMENT_FRONTEND=http://localhost:3020" ;;
  esac
}

# ----------------------------------------------------------------------------- start commands
start_cmd() {
  local name="$1" dir="$SVC_DIR/$1"
  case "$(field "$name" 2)" in
    java)
      if [[ -x "$dir/mvnw" ]]; then echo "./mvnw -q -B spring-boot:run"; else echo "mvn -q -B spring-boot:run"; fi ;;
    node)
      if (cd "$dir" && node -e "process.exit(require('./package.json').scripts?.start ? 0 : 1)") 2>/dev/null; then echo "npm start"
      elif [[ -f "$dir/server.js" ]]; then echo "node server.js"
      else echo "node index.js"; fi ;;
    npm)
      if [[ "$name" == policy-management-frontend ]]; then echo "npx vue-cli-service serve --port 3010"
      else echo "npm start"; fi ;;
    python)
      echo "$dir/.venv/bin/python -m app" ;;
    go)
      echo "go run ." ;;
    dotnet)
      local proj; proj="$(cd "$dir" && ls ./*.csproj 2>/dev/null | head -1)"
      echo "dotnet run --project ${proj:-.} --no-launch-profile" ;;
  esac
}

prepare() {
  local name="$1" dir="$SVC_DIR/$1"
  case "$(field "$name" 2)" in
    node|npm)
      if [[ ! -d "$dir/node_modules" ]]; then
        info "$name: npm install (first run)"
        (cd "$dir" && { [[ -f package-lock.json ]] && npm ci --no-audit --no-fund || npm install --no-audit --no-fund; }) \
          >>"$LOG_DIR/$name.log" 2>&1 || { warn "$name: npm install failed, see $LOG_DIR/$name.log"; return 1; }
      fi ;;
    python)
      if [[ ! -x "$dir/.venv/bin/python" ]]; then
        info "$name: creating virtualenv (first run)"
        python3 -m venv "$dir/.venv" >>"$LOG_DIR/$name.log" 2>&1 || { warn "$name: venv failed"; return 1; }
      fi
      if [[ -f "$dir/requirements.txt" && ( ! -f "$dir/.venv/.installed" || "$dir/requirements.txt" -nt "$dir/.venv/.installed" ) ]]; then
        info "$name: pip install -r requirements.txt"
        "$dir/.venv/bin/pip" install -q -r "$dir/requirements.txt" >>"$LOG_DIR/$name.log" 2>&1 \
          && touch "$dir/.venv/.installed" || { warn "$name: pip install failed, see $LOG_DIR/$name.log"; return 1; }
      fi ;;
  esac
}

start_service() {
  local name="$1" dir="$SVC_DIR/$1" port tool cmd
  port="$(field "$name" 3)"; tool="$(field "$name" 2)"
  [[ -d "$dir" ]] || { warn "$name: $dir not found, skipping"; return 0; }
  if running "$name"; then info "$name already running (pid $(cat "$PID_DIR/$name.pid"))"; return 0; fi
  check_tool "$tool" || { warn "$name: skipped"; return 0; }
  if port_busy "$port"; then warn "$name: port $port is already in use, skipping"; return 0; fi
  prepare "$name" || return 0
  cmd="$(start_cmd "$name")"
  local env_args=()
  while IFS= read -r line; do [[ -n "$line" ]] && env_args+=("$line"); done < <(svc_env "$name")
  info "starting $name on :$port  ($cmd)"
  echo "=== $(date '+%F %T') $cmd" >>"$LOG_DIR/$name.log"
  # shellcheck disable=SC2086
  (cd "$dir" && exec env "${env_args[@]}" $cmd) >>"$LOG_DIR/$name.log" 2>&1 &
  echo $! >"$PID_DIR/$name.pid"
}

wait_http() {
  local name="$1" port path deadline
  port="$(field "$name" 3)"; path="$(field "$name" 4)"
  running "$name" || return 0
  [[ -n "$path" ]] || return 0
  deadline=$(( $(date +%s) + WAIT_TIMEOUT ))
  info "waiting for $name (http://localhost:$port$path)"
  until curl -fsS -o /dev/null "http://localhost:$port$path" 2>/dev/null; do
    if ! running "$name"; then warn "$name exited, see $LOG_DIR/$name.log"; return 0; fi
    if (( $(date +%s) > deadline )); then warn "$name not healthy after ${WAIT_TIMEOUT}s (still starting?)"; return 0; fi
    sleep 3
  done
  ok "$name is up"
}

# ----------------------------------------------------------------------------- main
have curl || die "curl is required."

if [[ $# -gt 0 ]]; then
  SELECTED=("$@")
  for s in "${SELECTED[@]}"; do [[ -n "$(field "$s" 2)" ]] || die "Unknown service '$s'. Known: $(all_services | tr '\n' ' ')"; done
else
  SELECTED=()
  while IFS= read -r s; do
    [[ "$s" == spring-boot-admin && "${WITH_ADMIN:-false}" != true ]] && continue
    [[ "$s" == *-frontend && "${NO_FRONTENDS:-false}" == true ]] && continue
    SELECTED+=("$s")
  done < <(all_services)
fi
selected() { local x; for x in "${SELECTED[@]}"; do [[ "$x" == "$1" ]] && return 0; done; return 1; }

info "logs: $LOG_DIR   data: $DATA_DIR"
[[ -n "${DT_ENV_URL:-}" ]] && info "Dynatrace: $DT_ENV_URL (OTEL_EXPORT_TARGET=$OTEL_EXPORT_TARGET)" \
  || info "DT_ENV_URL not set: OTel export, events and bizevents are off (host OneAgent still works)."

# Wave 1: no dependencies. Wave 2: the ActiveMQ broker (policy-management-backend) and customer-core
# must be up before the self-service backend and risk server connect.
for s in customer-core feature-flag-service quote-rating-service fraud-detection-service payment-gateway-mock billing-service policy-management-backend spring-boot-admin; do
  selected "$s" && start_service "$s"
done
for s in customer-core policy-management-backend; do selected "$s" && wait_http "$s"; done
for s in customer-self-service-backend customer-management-backend claims-service risk-management-server; do
  selected "$s" && start_service "$s"
done
for s in customer-self-service-frontend customer-management-frontend policy-management-frontend; do
  selected "$s" && start_service "$s"
done
for s in customer-self-service-backend customer-management-backend; do selected "$s" && wait_http "$s"; done

echo
ok "Started. Status:"
for s in "${SELECTED[@]}"; do
  if running "$s"; then printf '  %-32s up    :%s\n' "$s" "$(field "$s" 3)"
  else printf '  %-32s down  (see .local-logs/%s.log)\n' "$s" "$s"; fi
done
cat <<INFO

  Customer portal        http://localhost:3000   (frontends need ~1 min to compile)
  Call-center console    http://localhost:3020
  Underwriter console    http://localhost:3010
  Problem control panel  http://localhost:8200
  Tail logs:             tail -f .local-logs/*.log
  Stop:                  scripts/stop-local.sh

  New-service portal features (estimate, claims, payments) need the gateway paths:
  docker compose up -d --build   ->  http://localhost:8000
INFO

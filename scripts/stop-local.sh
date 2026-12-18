#!/usr/bin/env bash
# Stops the services started by scripts/run-local.sh (all, or the ones named).
#   scripts/stop-local.sh                  # stop everything
#   scripts/stop-local.sh claims-service   # stop one
#   scripts/stop-local.sh --clean          # stop everything and delete .local-logs and .local-data
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LOG_DIR="$ROOT/.local-logs"
PID_DIR="$LOG_DIR/pids"
CLEAN=false
names=()
for a in "$@"; do
  case "$a" in
    --clean) CLEAN=true ;;
    -h|--help) sed -n '2,5p' "$0"; exit 0 ;;
    *) names+=("$a") ;;
  esac
done

if [[ ! -d "$PID_DIR" ]]; then
  echo "[local] nothing to stop (no $PID_DIR)"
else
  if [[ ${#names[@]} -eq 0 ]]; then
    for f in "$PID_DIR"/*.pid; do [[ -e "$f" ]] && names+=("$(basename "$f" .pid)"); done
  fi
  for name in ${names[@]+"${names[@]}"}; do
    f="$PID_DIR/$name.pid"
    [[ -f "$f" ]] || { echo "[local] $name: not started by run-local.sh"; continue; }
    pid="$(cat "$f")"
    if kill -0 "$pid" 2>/dev/null; then
      echo "[local] stopping $name (process group $pid)"
      # run-local.sh starts each service as its own process group (set -m): stop mvnw/npm and their children.
      kill -TERM -- "-$pid" 2>/dev/null || kill -TERM "$pid" 2>/dev/null || true
      for _ in 1 2 3 4 5 6 7 8 9 10; do kill -0 "$pid" 2>/dev/null || break; sleep 1; done
      if kill -0 "$pid" 2>/dev/null; then
        echo "[local] $name did not stop in 10s, sending SIGKILL"
        kill -KILL -- "-$pid" 2>/dev/null || kill -KILL "$pid" 2>/dev/null || true
      fi
    else
      echo "[local] $name: already stopped"
    fi
    rm -f "$f"
  done
fi

if [[ "$CLEAN" == true ]]; then
  rm -rf "$LOG_DIR" "$ROOT/.local-data"
  echo "[local] removed .local-logs and .local-data"
fi

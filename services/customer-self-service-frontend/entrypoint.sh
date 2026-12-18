#!/bin/sh
# Runtime environment injection for the single-page app.
#
# Runs from /docker-entrypoint.d/ of the official nginx image before nginx starts.
# It writes __ENV.js (window.__ENV = {...}), the same file react-env generates,
# from the defaults in env.defaults (baked into the image at /etc/runtime-env/defaults.env)
# overlaid with any matching environment variables of the container. This lets
# one image run behind any hostname/gateway without rebuilding, and needs no
# Node.js in the runtime image.
set -eu

PREFIX="${RUNTIME_ENV_PREFIX:-REACT_APP_}"
HTML_DIR="${RUNTIME_ENV_DIR:-/usr/share/nginx/html}"
DEFAULTS="${RUNTIME_ENV_DEFAULTS:-/etc/runtime-env/defaults.env}"
OUT="${HTML_DIR}/__ENV.js"

json_escape() {
  printf '%s' "$1" | tr -d '\r\n' | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g'
}

default_value() {
  [ -f "$DEFAULTS" ] || return 0
  # last definition wins, optional surrounding quotes are removed
  grep -E "^$1=" "$DEFAULTS" | tail -n 1 | cut -d= -f2- | tr -d '\r' \
    | sed -e 's/^"\(.*\)"$/\1/' -e "s/^'\(.*\)'\$/\1/"
}

keys=$( {
  [ -f "$DEFAULTS" ] && grep -E "^${PREFIX}[A-Za-z0-9_]*=" "$DEFAULTS" | cut -d= -f1
  env | grep -E "^${PREFIX}[A-Za-z0-9_]*=" | cut -d= -f1
} | sort -u )

tmp="${OUT}.tmp"
{
  printf 'window.__ENV = {'
  sep=""
  for key in $keys; do
    # keys only contain [A-Za-z0-9_], so eval is safe here
    if eval "[ -n \"\${$key+set}\" ]"; then
      eval "value=\${$key}"
    else
      value=$(default_value "$key")
    fi
    printf '%s"%s":"%s"' "$sep" "$key" "$(json_escape "$value")"
    sep=","
  done
  printf '};\n'
} > "$tmp"
mv "$tmp" "$OUT"

echo "runtime-env: wrote ${OUT}:"
cat "$OUT"

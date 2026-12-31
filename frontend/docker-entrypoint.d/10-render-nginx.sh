#!/bin/sh
set -eu

export PORT="${PORT:-80}"
export CONFIG_BACKEND_URL="${CONFIG_BACKEND_URL:-http://configuration-backend:8001}"
export INFERENCE_BACKEND_URL="${INFERENCE_BACKEND_URL:-http://inference-backend:8000}"

# Strip trailing slashes to keep proxy_pass URI forwarding exact
CONFIG_BACKEND_URL="${CONFIG_BACKEND_URL%/}"
INFERENCE_BACKEND_URL="${INFERENCE_BACKEND_URL%/}"
export CONFIG_BACKEND_URL INFERENCE_BACKEND_URL

if [ -n "${PROXY_API_KEY:-}" ]; then
  export PROXY_API_KEY_DIRECTIVE="proxy_set_header X-API-Key \"${PROXY_API_KEY}\";"
else
  export PROXY_API_KEY_DIRECTIVE=""
fi

envsubst '${PORT} ${CONFIG_BACKEND_URL} ${INFERENCE_BACKEND_URL} ${PROXY_API_KEY_DIRECTIVE}' \
  < /etc/nginx/nginx.conf.template \
  > /etc/nginx/conf.d/default.conf

#!/bin/sh
set -eu
cat > /usr/share/nginx/html/config.js <<JS
window.APP_CONFIG = { apiUrl: "${API_URL:-http://localhost:8000}", deviceId: "${DEVICE_ID:-rpi5-cam-01}", mediamtxUrl: "${MEDIAMTX_URL:-}" };
JS
echo "app config: API_URL=${API_URL:-} DEVICE_ID=${DEVICE_ID:-}"

#!/usr/bin/env bash
# E2E panel: Docker imajıyla aynı biçimde üretim derlemesi (standalone) çalıştırılır.
set -euo pipefail
cd "$(dirname "$0")/.."
export API_INTERNAL_URL="http://127.0.0.1:${E2E_API_PORT:-8100}" NEXT_TELEMETRY_DISABLED=1
npm run build >/dev/null
rm -rf .next/standalone/.next/static .next/standalone/public
cp -r .next/static .next/standalone/.next/static
cp -r public .next/standalone/public
PORT="${E2E_WEB_PORT:-3100}" HOSTNAME=127.0.0.1 exec node .next/standalone/server.js

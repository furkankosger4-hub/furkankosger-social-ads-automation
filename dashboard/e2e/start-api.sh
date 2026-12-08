#!/usr/bin/env bash
# E2E API: ayrı veritabanını sıfırlar → migration → demo verisi → uvicorn (DRY_RUN).
# Gerekli: E2E_DATABASE_URL (SQLAlchemy URL; veritabanı adı ne olursa olsun "<ad>_e2e" kullanılır).
set -euo pipefail
cd "$(dirname "$0")/../../backend"
PY="${PYTHON:-python}"
: "${E2E_DATABASE_URL:?E2E_DATABASE_URL gerekli (ör. postgresql+psycopg://socialads:socialads@localhost:5432/socialads_test)}"

export DATABASE_URL="$("$PY" - <<'PY'
import os
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
url = make_url(os.environ["E2E_DATABASE_URL"])
target = url.set(database=f"{url.database.removesuffix('_e2e')}_e2e")
admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
with admin.connect() as c:
    c.execute(text(f'DROP DATABASE IF EXISTS "{target.database}" WITH (FORCE)'))
    c.execute(text(f'CREATE DATABASE "{target.database}"'))
print(target.render_as_string(hide_password=False))
PY
)"
export APP_ENV=test DRY_RUN=true LLM_MODE=mock ANTHROPIC_API_KEY="" BRAND_CONFIG_PATH=config/brand.demo.yaml
export SECRET_KEY="e2e-only-secret-key-0123456789abcdef"
export DASHBOARD_ADMIN_EMAIL="admin@e2e.test"
export DASHBOARD_ADMIN_PASSWORD_HASH="$("$PY" -c 'from app.api.auth import hash_password; print(hash_password("e2e-test-password-123"))')"
export API_ADMIN_TOKEN="e2e-api-token-0123456789abcdef"
# Dış kanallar kapalı: bildirimler yalnızca log/audit'e yazılır.
export TELEGRAM_BOT_TOKEN="" SLACK_BOT_TOKEN="" SMTP_HOST="" WHATSAPP_ACCESS_TOKEN=""
# Yerel .env içindeki gerçek platform kimlikleri E2E'ye sızmasın (simülatör kullanılır).
export META_SYSTEM_USER_TOKEN="" TIKTOK_ADS_ACCESS_TOKEN="" META_PAGE_ACCESS_TOKEN=""

alembic upgrade head >/dev/null
"$PY" -m app.cli seed-demo
exec "$PY" -m uvicorn app.api.main:app --host 127.0.0.1 --port "${E2E_API_PORT:-8100}" --log-level warning

TEST_DATABASE_URL ?= postgresql+psycopg://socialads:socialads@localhost:5432/socialads_test

.PHONY: install db-up db-down migrate test check lint dashboard-install dashboard-build e2e \
        up down logs ps preflight hash-password

install:
	cd backend && pip install -e ".[dev]"

dashboard-install:
	cd dashboard && npm ci

db-up:
	docker compose up -d --wait postgres redis

db-down:
	docker compose down

migrate:
	cd backend && alembic upgrade head

# Modeller ile migration'lar arasında fark varsa hata verir
check:
	cd backend && alembic check

lint:
	cd backend && ruff check --select F,E9,B app tests
	cd dashboard && npm run typecheck

test:
	cd backend && TEST_DATABASE_URL="$(TEST_DATABASE_URL)" python -m pytest

dashboard-build:
	cd dashboard && npm run build

# Uçtan uca: ayrı bir E2E veritabanında API + panel üretim derlemesi + Playwright (bkz. dashboard/e2e/README)
e2e:
	cd dashboard && E2E_DATABASE_URL="$(TEST_DATABASE_URL)" npm run e2e -- --trace off

# --- Tam yığın (Docker) ---
up:
	docker compose up -d --build

down:
	docker compose down

logs:
	docker compose logs -f --tail=200 api worker beat

ps:
	docker compose ps

# Canlıya geçmeden önce zorunlu kontrol (bkz. docs/GO_LIVE.md)
preflight:
	docker compose run --rm --no-deps api python -m app.cli preflight

hash-password:
	cd backend && python -m app.cli hash-password

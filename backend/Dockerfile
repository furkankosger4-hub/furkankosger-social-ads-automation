# syntax=docker/dockerfile:1
# Derleme bağlamı depo köküdür (config/ dizini gerekir):  docker build -f backend/Dockerfile .
# Aynı imaj api, worker, beat, migrate ve cli için kullanılır; yalnızca komut değişir.

FROM python:3.13-slim AS deps
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /build
COPY backend/pyproject.toml .
# Uygulama kaynak ağacından çalışır (REPO_ROOT config/ dizinini bulur); yalnızca bağımlılıklar kurulur.
RUN python -c "import tomllib; print('\n'.join(tomllib.load(open('pyproject.toml','rb'))['project']['dependencies']))" \
      > requirements.txt \
 && python -m venv /opt/venv \
 && /opt/venv/bin/pip install -r requirements.txt

FROM python:3.13-slim AS runtime
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Europe/Istanbul \
    LOCAL_STORAGE_DIR=/data/storage
RUN groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid app --home-dir /srv --shell /usr/sbin/nologin app \
 && mkdir -p /data/storage && chown app:app /data/storage
COPY --from=deps /opt/venv /opt/venv
WORKDIR /srv/backend
COPY --chown=root:root config /srv/config
COPY --chown=root:root backend/alembic.ini ./
COPY --chown=root:root backend/migrations ./migrations
COPY --chown=root:root backend/app ./app
USER app
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=3s --start-period=20s --retries=5 \
  CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2).status == 200 else 1)"]
# --proxy-headers: istemci IP'si (giriş kısıtlaması + denetim) ters vekilden gelir. API portu dışarı açılmaz.
CMD ["uvicorn", "app.api.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", \
     "--forwarded-allow-ips", "*", "--no-server-header"]

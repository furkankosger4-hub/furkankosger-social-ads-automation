# Sosyal Medya Reklam & Yönetim Otomasyonu

İnsan onaylı (Human-in-the-Loop), harcama tavanı korumalı, `DRY_RUN` öncelikli bir
sosyal medya içerik + reklam yönetim sistemi.

## Durum

| Aşama | Kapsam | Durum |
|---|---|---|
| 1 | Mimari, veri modeli, `.env.example` | ✅ Onaylandı |
| 2 | İçerik & kreatif motoru, politika denetleyici, onay kuyruğu, REST API | ✅ Onaylandı |
| 3 | Meta/TikTok istemcileri, UTM, kill-switch/scaling, DRY_RUN simülasyonu, M1 strateji | ✅ Onaylandı |
| 4 | Celery zamanlayıcı, organik yayın, yorum/DM sınıflandırıcı, Telegram/Slack onay botu, bildirimler, günlük/haftalık rapor, webhook'lar, yorgunluk rotasyonu | ✅ Onaylandı |
| 5 | Next.js panel, tam Docker yığını, Playwright E2E, preflight, organik metrik senkronu, canlıya geçiş kılavuzu | ✅ Tamamlandı — onay bekliyor |

## Belgeler

- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — bileşen diyagramı, akışlar, HITL matrisi, hard-cap, klasör yapısı, varsayımlar
- [docs/DATA_MODEL.md](docs/DATA_MODEL.md) — ER diyagramı, tablo ve kısıt açıklamaları
- [docs/API_ACCESS.md](docs/API_ACCESS.md) — gereken hesaplar, API izinleri, uygulama incelemeleri
- [docs/CONTENT_ENGINE.md](docs/CONTENT_ENGINE.md) — içerik üretimi, uyumluluk kuralları, onay kuyruğu, REST API
- [docs/MEDIA_BUYER.md](docs/MEDIA_BUYER.md) — medya satın alma ajanı, hard-cap, aksiyon geçidi, kurallar, M1 strateji
- [docs/examples/stage2_samples.md](docs/examples/stage2_samples.md) — Aşama 2 örnek çıktılar
- [docs/examples/stage3_simulation.md](docs/examples/stage3_simulation.md) — Aşama 3 DRY_RUN simülasyonu (10 gün)
- [docs/OPERATIONS.md](docs/OPERATIONS.md) — topluluk yönetimi, organik yayın, onay botu, bildirimler, raporlar, zamanlanmış işler, webhook'lar
- [docs/examples/stage4_operations.md](docs/examples/stage4_operations.md) — Aşama 4 uçtan uca DRY_RUN demosu
- [docs/GO_LIVE.md](docs/GO_LIVE.md) — **canlıya geçiş kılavuzu**: gölge mod, hesap harcama limiti, preflight, izleme, acil durum, yedekleme
- [docs/screenshots/](docs/screenshots/) — panel ekran görüntüleri

## Hızlı başlangıç

Gereksinimler: Python 3.12+, Node.js 22+, Docker.

```bash
cp .env.example .env                     # DRY_RUN=true varsayılan
cp config/brand.example.yaml config/brand.yaml
make install                             # backend bağımlılıkları
make db-up                               # PostgreSQL 16 + Redis 7
make migrate                             # şema + audit trigger + varsayılan kurallar
make check                               # model ↔ migration farkı yok mu?
make test                                # 274 backend testi
```

### Tam yığın (Docker)

```bash
make hash-password                       # çıktıyı .env → DASHBOARD_ADMIN_PASSWORD_HASH; DASHBOARD_ADMIN_EMAIL ve SECRET_KEY'i de doldurun
make up                                  # postgres, redis, migrate, api, worker, beat, dashboard → http://127.0.0.1:3000
docker compose run --rm api python -m app.cli seed-demo   # isteğe bağlı: boş DB'ye DRY_RUN demo verisi
make preflight                           # canlıya geçiş kontrolü (FAIL varsa çıkış kodu 1)
# Üretim (TLS, Caddy): DOMAIN=panel.ornek.com docker compose --profile proxy up -d --build  → docs/GO_LIVE.md
```

### Panel geliştirme ve E2E

```bash
make dashboard-install                    # + bir kez: cd dashboard && npx playwright install chromium
cd backend && uvicorn app.api.main:app --reload &      # API :8000
cd dashboard && npm run dev                            # http://localhost:3000 (/api/* → :8000)
make e2e                                 # ayrı <db>_e2e veritabanı: migrate + seed-demo + API + panel üretim derlemesi + Playwright
```

### İçerik motorunu denemek

```bash
cd backend
python -m app.cli demo-creatives          # tüm formatları üretir, örnek kararlar verir,
                                          # docs/examples/stage2_samples.md yazar (DB değişikliği geri alınır)
API_ADMIN_TOKEN=... uvicorn app.api.main:app --reload
curl -X POST localhost:8000/creatives/generate -H "Authorization: Bearer $API_ADMIN_TOKEN" \
     -H "Content-Type: application/json" \
     -d '{"format":"ad_copy","brief":{"theme":"Kış kampanyası","platforms":["instagram"]}}'
```

### Medya satın alma ajanını denemek (DRY_RUN)

```bash
cd backend
python -m app.cli simulate --days 10      # kreatif → onay → PAUSED kurulum → yayına alma onayı →
                                          # 10 gün metrik + kural motoru; docs/examples/stage3_simulation.md
python -m app.cli weekly-strategy         # M1 haftalık strateji raporu (config/competitors.yaml varsa rakip notları)
```

### Operasyonları denemek (Aşama 4, DRY_RUN)

```bash
cd backend
python -m app.cli ops-demo                # yorum/DM yönlendirme, onay botu, organik yayın, yorgunluk rotasyonu,
                                          # günlük rapor; docs/examples/stage4_operations.md
celery -A app.scheduling.celery_app worker -Q default,realtime -l info
celery -A app.scheduling.celery_app beat -l info     # tek örnek
```

Gerçek API çağrısı yapılmaz: kimlik bilgisi yoksa simülatör, varsa "gölge mod" (okuma gerçek, yazma simüle).

Anthropic anahtarı yoksa (`LLM_MODE=auto`) deterministik mock LLM kullanılır. Gerçek Claude için
`ant auth login` ile oturum açın ya da `.env`'e `ANTHROPIC_API_KEY` yazın.

## Güvenlik ilkeleri (özet)

- `DRY_RUN=true` varsayılan; canlı mod için ayrıca `LIVE_MODE_CONFIRMATION` cümlesi gerekir, yoksa uygulama başlamaz.
- Günlük/aylık harcama tavanı hiçbir kural veya onayla aşılamaz.
- Tüm sırlar yalnızca ortam değişkenlerinden okunur ve loglarda maskelenir.
- `audit_logs` veritabanı seviyesinde değiştirilemez (UPDATE/DELETE/TRUNCATE engelli).
- Kampanyalar her zaman `PAUSED` oluşturulur; yayına alma insan onayı gerektirir.
- Her organik gönderi, hassas/şikâyet yanıtı ve yorgunluk varyasyonu insan onayından geçer; onay düğmeleri yalnızca
  listelenen kullanıcı kimliklerinde çalışır, webhook'lar imza/gizli anahtar ile doğrulanır (yoksa 503).

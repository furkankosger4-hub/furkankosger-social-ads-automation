# Sistem Mimarisi — Sosyal Medya Reklam & Yönetim Otomasyonu

> Aşama 1 çıktısı. Bu belge sistemin hedef mimarisini, modül sınırlarını, veri
> akışlarını ve güvenlik katmanlarını tanımlar. Kod tarafında bu aşamada **yapılandırma,
> veri modeli, migration ve testler** hazırdır; diğer modüller sonraki aşamalarda bu
> sözleşmelere uyarak eklenecektir.

## 1. Teknoloji seçimi

Konfigürasyonda çalışma ortamı belirtilmediği için ilk seçenek esas alındı:

| Katman | Seçim | Gerekçe |
|---|---|---|
| API / ajanlar | **Python 3.12+, FastAPI** | Meta/TikTok/Google resmi SDK'ları ve LLM araçları Python'da en olgun |
| Arka plan işleri | **Celery + Redis** (beat ile zamanlama) | Saatlik/günlük optimizasyon, yayın kuyruğu, retry; Redis ayrıca rate-limit sayaçları ve dağıtık kilit |
| Veritabanı | **PostgreSQL 16** | JSONB (karar gerekçeleri, hedefleme), GENERATED kolonlar (ROAS/CPA), trigger ile değiştirilemez audit log |
| ORM / migration | SQLAlchemy 2.0 + Alembic | Tipli modeller, otomatik şema farkı kontrolü (`alembic check`) |
| Dashboard | **Next.js (App Router) + TypeScript** | Aşama 5; FastAPI'yi tüketir |
| LLM | Anthropic Claude (`claude-opus-5-5`), yapılandırılmış çıktı | Model ve effort `.env` üzerinden değiştirilebilir |
| Medya üretimi | fal.ai (Flux), HeyGen, ElevenLabs | Hepsi opsiyonel; anahtar yoksa yalnızca prompt/brief üretilir |
| Depolama | S3 uyumlu (Cloudflare R2 / AWS S3) | Instagram/TikTok yayın API'leri medyayı herkese açık URL'den çeker |
| Bildirim / onay | Telegram Bot API, Slack (Block Kit), SMTP | Onayla / Düzenle / Reddet butonları |

## 2. Bileşen diyagramı

```mermaid
flowchart LR
    subgraph Ext["Harici Servisler"]
        META["Meta Graph &<br/>Marketing API + CAPI"]
        TT["TikTok Marketing &<br/>Content Posting API"]
        GADS["Google Ads API<br/>(opsiyonel)"]
        LI["LinkedIn / X API<br/>(opsiyonel)"]
        LLM["Claude API"]
        GEN["fal.ai / HeyGen /<br/>ElevenLabs"]
        S3[("R2 / S3<br/>medya")]
        TG["Telegram Bot"]
        SL["Slack App"]
        MAIL["SMTP"]
    end

    subgraph Core["Çekirdek (FastAPI + Celery)"]
        direction TB
        API["FastAPI<br/>REST + Webhook alıcıları"]
        subgraph Agents["Ajanlar / Modüller"]
            M1["M1 Strateji &<br/>Rakip İstihbarat"]
            M2["M2 İçerik & Kreatif<br/>+ Marka/Politika Denetimi"]
            M3["M3 Planlama, Yayın &<br/>Topluluk (Yorum/DM)"]
            M4["M4 Media Buyer<br/>Optimizasyon Motoru"]
            M5["M5 Analitik &<br/>Raporlama"]
        end
        subgraph Safety["M6 Güvenlik Katmanı"]
            GATE["Action Gateway<br/>(tek çıkış kapısı)"]
            CAP["Hard-Cap<br/>Harcama Koruması"]
            HITL["Onay Kuyruğu<br/>Yöneticisi"]
            DRY["DRY_RUN<br/>Mock İstemciler"]
        end
        CLIENTS["Platform İstemcileri<br/>retry + backoff + rate-limit"]
        BEAT["Celery Beat<br/>(Europe/Istanbul)"]
    end

    DB[("PostgreSQL")]
    REDIS[("Redis<br/>kuyruk, kilit,<br/>rate-limit")]
    DASH["Next.js Dashboard"]

    BEAT --> M1 & M3 & M4 & M5
    M1 --> M2
    M4 -- "yorgunluk → yeni varyasyon" --> M2
    M2 --> GATE
    M3 --> GATE
    M4 --> GATE
    GATE --> CAP --> HITL
    HITL -- "otomatik izinli" --> CLIENTS
    HITL -- "kritik aksiyon" --> TG & SL
    TG & SL -- "Onayla/Düzenle/Reddet" --> API --> HITL
    CLIENTS -- "DRY_RUN=true" --> DRY
    CLIENTS --> META & TT & GADS & LI
    M1 & M2 & M3 --> LLM
    M2 --> GEN --> S3
    META & TT -- "webhook: yorum/DM" --> API --> M3
    M5 --> TG & SL & MAIL
    Core <--> DB
    Core <--> REDIS
    DASH <--> API
```

### Temel tasarım kuralı: **Tek çıkış kapısı (Action Gateway)**

Hiçbir ajan platform API'sini doğrudan çağırmaz. Her yan etkili işlem (kampanya
oluşturma, bütçe değiştirme, duraklatma, gönderi paylaşma, yanıt gönderme) bir
`ActionIntent` nesnesi olarak Gateway'e verilir. Gateway sırasıyla:

1. **Şema doğrulaması** – aksiyon tipi ve parametreleri geçerli mi?
2. **Hard-Cap kontrolü** – sonuç günlük/aylık tavanı aşıyor mu? Aşıyorsa `BLOCKED` (onay ile bile aşılamaz).
3. **Risk sınıflandırması** – aksiyon onay gerektiriyor mu? (bkz. §5)
4. **Idempotency** – aynı `idempotency_key` ile tekrarlanan istek tekrar yürütülmez.
5. **Yürütme** – `DRY_RUN=true` ise mock istemci, değilse gerçek istemci.
6. **Denetim kaydı** – her durumda `audit_logs`'a yapılandırılmış JSON karar kaydı.

Bu sayede güvenlik kuralları tek bir yerde uygulanır ve test edilir; yeni bir ajan
eklemek güvenlik katmanını atlatamaz.

## 3. Modüller ve veri sahipliği

| Modül | Tetikleyici | Okur | Yazar | Aşama |
|---|---|---|---|---|
| M1 Strateji & Rakip İstihbarat | Haftalık (Pzt 07:00) | metrics_daily, creatives, Ad Library | strategy_reports | 3 ¹ |
| M2 İçerik & Kreatif | M1 çıktısı, yorgunluk kuralı, manuel | strategy_reports, brand.yaml | creatives, approval_queue | 2 |
| M3 Planlama & Yayın | Her 5 dk (yayın kuyruğu) | content_calendar, metrics_daily (saat analizi) | content_calendar, audit_logs | 4 |
| M3 Topluluk (Yorum/DM) | Webhook (anlık) + 15 dk polling yedeği | social_interactions | social_interactions, approval_queue | 4 |
| M4 Media Buyer | Saatlik (kill-switch), günlük 06:00 (scaling/fatigue) | metrics_daily, optimization_rules | campaigns/ad_sets/ads, approval_queue, audit_logs | 3 |
| M4 Metrik senkronizasyonu | Saatlik | Platform Insights API | metrics_daily (upsert) | 3 |
| M5 Raporlama | Günlük 09:00, haftalık Pzt 09:00 | tüm tablolar | strategy_reports (rapor arşivi) | 5 |
| M6 Güvenlik | Her aksiyonda | settings, metrics_daily, campaigns | approval_queue, audit_logs | 2–3 |

¹ M1, Aşama 3'e taşındı: haftalık analiz, Aşama 3'te gelen metrik senkronizasyonuna (`metrics_daily`) dayanıyor. Aşama 2'de M2 brief'leri elle veya API ile veriliyor.

## 4. Ana akışlar

### 4.1 Kampanya oluşturma → yayına alma

```mermaid
sequenceDiagram
    autonumber
    participant M2 as M2 Kreatif
    participant M4 as M4 Media Buyer
    participant GW as Action Gateway
    participant CAP as Hard-Cap
    participant Q as approval_queue
    participant TG as Telegram/Slack
    participant API as Meta/TikTok API
    participant AL as audit_logs

    M2->>M4: Uyumluluk denetiminden geçmiş varyasyonlar (A/B/C)
    M4->>GW: create_campaign (status=PAUSED)
    GW->>CAP: Planlanan günlük bütçe + aktif bütçeler ≤ günlük tavan?
    CAP-->>GW: OK
    GW->>API: Kampanya/AdSet/Ad oluştur (PAUSED)
    GW->>AL: create_campaign / success|simulated
    M4->>GW: launch_campaign (PAUSED → ACTIVE)
    GW->>Q: Kritik aksiyon → onay talebi (risk=high)
    Q->>TG: Özet + [Onayla] [Düzenle] [Reddet]
    TG-->>Q: Onayla (yetkili chat ID doğrulandı)
    Q->>GW: Onaylanan payload ile yürüt
    GW->>CAP: Tekrar kontrol (onay beklerken harcama değişmiş olabilir)
    GW->>API: status=ACTIVE
    GW->>AL: launch_campaign / success + approval_id
```

### 4.2 Optimizasyon döngüsü (saatlik / günlük)

```mermaid
flowchart TD
    A["Celery Beat"] --> B["Insights senkronizasyonu<br/>(metrics_daily upsert)"]
    B --> C["Aktif kuralları öncelik sırasıyla yükle"]
    C --> D{"Her aktif varlık için<br/>koşullar sağlandı mı?"}
    D -- Hayır --> Z["audit: skipped (gerekçeli)"]
    D -- Evet --> E{"Cooldown dolu mu?"}
    E -- Hayır --> Z
    E -- Evet --> F{"Aksiyon tipi"}
    F -- pause --> G["Gateway: duraklat<br/>(otomatik, harcamayı azaltır)"]
    F -- "increase_budget ≤ %20" --> H{"Hard-cap'e sığıyor mu?"}
    H -- Evet --> I["Gateway: bütçe artır"]
    H -- Hayır --> J["audit: blocked + bildirim"]
    F -- "increase_budget > %20" --> K["Onay kuyruğu"]
    F -- generate_creative_variations --> L["M2: yeni varyasyon üret<br/>→ yayın için onay kuyruğu"]
```

Kural çakışma çözümü: Bir varlık için aynı döngüde **kill-switch her zaman önce**
değerlendirilir (öncelik 10/20); duraklatılan varlık için ölçeklendirme kuralı çalışmaz.

### 4.3 Yorum / DM

```mermaid
flowchart LR
    W["Webhook / polling"] --> N["social_interactions (new)"]
    N --> C["LLM niyet sınıflandırıcı<br/>+ anahtar kelime ön-filtresi"]
    C -->|satın alma niyeti, güven ≥ 0.85| R["Şablon + ürün/randevu linki (UTM'li)<br/>→ otomatik yanıt"]
    C -->|soru / destek| S["SSS tabanlı taslak yanıt<br/>→ düşük riskte otomatik, değilse onay"]
    C -->|şikâyet / hassas / eskalasyon kelimesi| H["Anında insan ekibe bildirim<br/>+ taslak yanıt onay kuyruğunda"]
    C -->|spam| X["Gizle (yalnızca yorum) + audit"]
```

## 5. İnsan onayı (HITL) matrisi

| Aksiyon | Otomatik | Onay gerekli | Asla (hard-cap) |
|---|---|---|---|
| Kampanya/reklam seti/reklam oluşturma (PAUSED) | ✅ | | Planlanan bütçe tavanı aşarsa |
| PAUSED → ACTIVE (yayına alma) | | ✅ | Tavanı aşarsa |
| Reklamı / reklam setini duraklatma (kill-switch) | ✅ | | — |
| Bütçe artışı ≤ %20 (24 saatte bir) | ✅ | | Tavanı aşarsa |
| Bütçe artışı > %20 | | ✅ | Tavanı aşarsa |
| Yeni kreatifi reklamda yayınlama | | ✅ | — |
| Organik gönderi paylaşma | | ✅ (onaylanınca zamanlanır) | — |
| Satın alma niyetli yoruma standart yanıt | ✅ | | — |
| Şikâyet / hassas konu yanıtı | | ✅ | — |
| Spam yorumu gizleme | ✅ | | — |

Onay talepleri `APPROVAL_DEFAULT_TTL_HOURS` sonunda `expired` olur ve **yürütülmez**
(sessizlik onay sayılmaz).

## 6. Hard-Cap harcama koruması

`Gateway`, bütçe etkili her aksiyondan önce şunu hesaplar:

```
öngörülen_günlük = Σ(aktif kampanya/reklam seti günlük bütçeleri, değişiklik uygulanmış hâliyle)
                   + Σ(ömür boyu bütçeli varlıkların günlük ortalaması)
bugün_harcanan   = metrics_daily (entity_level=account, bugün, Europe/Istanbul)
ay_harcanan      = metrics_daily (account, ayın 1'inden bugüne)

İZİN  ⇔  öngörülen_günlük ≤ DAILY_SPEND_HARD_CAP
       ∧ ay_harcanan + öngörülen_günlük × kalan_gün ≤ MONTHLY_BUDGET_CAP
```

Ek savunma katmanları (Aşama 3'te uygulanacak):

- **Platform tarafı tavan:** Meta'da hesap harcama limiti (`spend_cap`) ve TikTok'ta hesap bütçesi, `MONTHLY_BUDGET_CAP` değerine ayarlanır — yazılım hatasına karşı ikinci kilit.
- **Gün içi koruma:** Saatlik senkronizasyonda `bugün_harcanan ≥ DAILY_SPEND_HARD_CAP × 0.95` ise tüm aktif reklam setleri otomatik duraklatılır ve kritik bildirim gönderilir.
- **Onay bile aşamaz:** Hard-cap ihlali `BLOCKED` olarak kaydedilir; onay butonu sunulmaz. Tavanı yükseltmenin tek yolu `.env`'i değiştirip servisi yeniden başlatmaktır (bu da audit'e düşer).

## 7. Dayanıklılık

- **Retry:** Tüm harici çağrılar ortak bir HTTP katmanından geçer: üstel geri çekilme + jitter (`HTTP_BACKOFF_BASE_SECONDS × 2^n`, üst sınır `HTTP_BACKOFF_MAX_SECONDS`), yalnızca 429/5xx/ağ hatalarında; 4xx politika/izin hataları retry edilmez.
- **Rate-limit:** Meta `X-Business-Use-Case-Usage` / `X-App-Usage` başlıkları okunur, %75 üzerinde yavaşlar; TikTok QPS limitleri için Redis token-bucket.
- **Idempotency:** `approval_queue.idempotency_key`, `content_calendar.idempotency_key` benzersizdir; yayın görevleri tekrar çalışsa da çift gönderi oluşmaz.
- **Dağıtık kilit:** Optimizasyon döngüsü Redis kilidiyle tek örnekte çalışır (çift bütçe artışı engellenir).
- **DRY_RUN:** Varsayılan `true`. Mock istemciler gerçekçi yanıt üretir; tüm akış (onay dahil) para harcamadan çalışır, audit kayıtları `outcome=simulated, dry_run=true` olarak işaretlenir. Canlıya geçiş için `DRY_RUN=false` **ve** `LIVE_MODE_CONFIRMATION=I_UNDERSTAND_REAL_MONEY_WILL_BE_SPENT` gerekir; aksi hâlde uygulama başlamaz.

## 8. Güvenlik

- Gizli değerler yalnızca ortam değişkenlerinden okunur (`pydantic.SecretStr`, loglarda/repr'de maskelenir — testle doğrulandı).
- `audit_logs` veritabanı seviyesinde **append-only**: UPDATE/DELETE/TRUNCATE trigger ile reddedilir, `id` elle verilemez (`GENERATED ALWAYS`).
- Telegram onay butonları yalnızca `TELEGRAM_APPROVER_USER_IDS` listesindeki kullanıcılardan kabul edilir; Slack istekleri `SLACK_SIGNING_SECRET` ile doğrulanır; Meta webhook'ları `X-Hub-Signature-256` ile doğrulanır.
- Audit kayıtlarında API istek gövdeleri token'lar maskelenerek saklanır.
- Panel: tek yönetici hesabı (`DASHBOARD_ADMIN_EMAIL` + bcrypt hash), HMAC imzalı `HttpOnly`/`SameSite=Strict` oturum
  çerezi (üretimde `Secure`, 8 saat), durum değiştiren isteklerde `X-CSRF-Token`, IP başına giriş kısıtlaması
  (süreç içi), panel API'yi aynı köken `/api/*` üzerinden çağırır (CORS yok). Kararlar `dashboard:<e-posta>` olarak audit'e yazılır.
- Yorum/DM metinleri kişisel veri içerir (KVKK): `COMMUNITY_RETENTION_DAYS` (varsayılan 180) sonrasında metin ve yazar kimlikleri günlük işle anonimleştirilir; değiştirilemez `audit_logs`'a kullanıcı metni/kullanıcı adı hiç yazılmaz (bkz. OPERATIONS.md §2).

## 9. Klasör yapısı

✅ = Aşama 1'de oluşturuldu, ⏳ = ilgili aşamada eklenecek.

```
social-ads-automation/
├── .env.example                      ✅ tüm ortam değişkenleri (Settings ile birebir, testli)
├── .gitignore                        ✅
├── .dockerignore                     ✅ A5 sırlar/yerel durum imaja girmez
├── docker-compose.yml                ✅ A5 tam yığın: postgres, redis, migrate, api, worker, beat, dashboard, caddy (profil)
├── docker/Caddyfile                  ✅ A5 TLS ters vekil: /webhooks/* → api, diğerleri → panel
├── Makefile                          ✅ install / db-up / migrate / test / lint / e2e / up / preflight / hash-password
├── README.md                         ✅
├── config/
│   ├── brand.example.yaml            ✅ marka rehberi, yasaklı kelimeler, ton
│   ├── brand.demo.yaml               ✅ kurgusal demo markası (örnek çıktılar için)
│   ├── competitors.example.yaml      ✅ A3 rakip listesi ve manuel gözlemler (M1)
│   └── brand.yaml                    (kullanıcı oluşturur, gizli değil)
├── docs/
│   ├── ARCHITECTURE.md               ✅ bu belge
│   ├── DATA_MODEL.md                 ✅ ER diyagramı ve tablo açıklamaları
│   ├── API_ACCESS.md                 ✅ gereken hesaplar, izinler, uygulama incelemeleri
│   ├── CONTENT_ENGINE.md             ✅ A2 içerik motoru, uyumluluk, onay API'si
│   ├── MEDIA_BUYER.md                ✅ A3 medya satın alma ajanı
│   ├── OPERATIONS.md                 ✅ A4 topluluk, organik yayın, bot, bildirim, rapor, işler, webhook'lar
│   ├── GO_LIVE.md                    ✅ A5 canlıya geçiş, preflight, izleme, acil durum, yedekleme
│   ├── screenshots/                  ✅ A5 panel ekran görüntüleri (DRY_RUN demo verisi)
│   └── examples/                     ✅ stage2_samples.md, stage3_simulation.md, stage4_operations.md
├── backend/
│   ├── Dockerfile                    ✅ A5 çok aşamalı, root olmayan kullanıcı; api/worker/beat/migrate aynı imaj
│   ├── pyproject.toml                ✅
│   ├── alembic.ini                   ✅
│   ├── migrations/versions/0001_…    ✅ başlangıç şeması + audit trigger + varsayılan kurallar
│   ├── app/
│   │   ├── cli.py                    ✅ demo-creatives, expire-approvals, simulate, weekly-strategy, ops-demo,
│   │   │                                A5: seed-demo, preflight, hash-password
│   │   ├── preflight.py              ✅ A5 canlıya geçiş kontrolleri (FAIL → çıkış kodu 1)
│   │   ├── runtime.py                ✅ A4 tüm servisleri ve onay işleyicilerini tek yerde kurar (API/işler/webhook)
│   │   ├── ops_demo.py               ✅ A4 uçtan uca DRY_RUN demosu
│   │   ├── core/
│   │   │   ├── config.py             ✅ Settings, canlı mod kilidi, eksik kimlik raporu
│   │   │   ├── brand.py              ✅ marka rehberi şeması
│   │   │   └── http.py               ✅ A3 retry (full-jitter backoff, Retry-After), rate-limit, hata sınıfları
│   │   ├── db/                       ✅ base, enums, models (11 tablo), default_rules, session
│   │   ├── safety/
│   │   │   ├── audit.py              ✅ A2 yapılandırılmış audit + sır maskeleme
│   │   │   ├── approvals.py          ✅ A2 onay kuyruğu servisi
│   │   │   ├── hard_cap.py           ✅ A3 günlük/aylık tavan, acil durdurma eşikleri
│   │   │   └── gateway.py            ✅ A3 tek çıkış: doğrulama → hard-cap → onay → yürütme → audit; A4 varyasyon rotasyonu
│   │   ├── llm/
│   │   │   ├── client.py             ✅ A2 Claude istemcisi (structured output, fallback)
│   │   │   └── mock.py               ✅ A2 DRY_RUN mock
│   │   ├── agents/
│   │   │   ├── creative/             ✅ A2 schemas, prompts, compliance, generator, texts
│   │   │   ├── strategy/             ✅ A3 M1 haftalık strateji + rakip kaynakları
│   │   │   ├── media_buyer/          ✅ A3 M4 campaign_builder, metrics_sync, rules, optimizer, simulation
│   │   │   └── community/            ✅ A4 M3 niyet sınıflandırıcı (LLM + kural/PII/spam), yönlendirme, yanıt onayı
│   │   ├── integrations/
│   │   │   ├── storage.py            ✅ A2 R2/S3 + yerel
│   │   │   ├── ads/                  ✅ A3 istemci sözleşmesi, simülatör, gölge mod, fabrika
│   │   │   ├── meta/                 ✅ A3 Marketing API, CAPI, Ad Library (⚠️ sandbox'ta doğrulanmalı)
│   │   │   ├── tiktok/               ✅ A3 Marketing API (⚠️ sandbox'ta doğrulanmalı)
│   │   │   ├── meta/social.py        ✅ A4 FB/IG yayın, yorum yanıtı/gizleme, DM (⚠️ sandbox'ta doğrulanmalı)
│   │   │   ├── social/               ✅ A4 yayın sözleşmesi, simülatör, gölge mod, fabrika
│   │   │   ├── google_ads/           ⏳ opsiyonel (yalnızca anahtar şeması var)
│   │   │   └── media_gen/            ⏳ fal.ai, HeyGen, ElevenLabs çağrıları
│   │   ├── notifications/            ✅ A4 telegram, slack, whatsapp, email, servis (duyuru/kapama/uyarı), onay botu
│   │   ├── scheduling/               ✅ A4 best_time, calendar (onay→yayın), jobs, celery_app (beat), tasks;
│   │   │                                A5 organic_metrics (organik gönderi insights senkronu)
│   │   ├── reporting/                ✅ A4 günlük/haftalık rapor (Türkçe metin + yapılandırılmış veri)
│   │   ├── utils/utm.py              ✅ A3 UTM + platform makroları, alan adı doğrulama
│   │   └── api/                      ✅ FastAPI: /approvals, /creatives, /campaigns, /optimizer, /rules, /hard-cap, /webhooks/*;
│   │                                    A5 auth.py (imzalı oturum çerezi + CSRF, bcrypt), /auth/*, /dashboard/*
│   └── tests/                        ✅ 274 test (… + panel kimlik doğrulama/CSRF, panel uç noktaları, preflight, organik metrik)
└── dashboard/                        ✅ A5 Next.js 16 (App Router) + TypeScript, bağımlılıksız CSS
    ├── Dockerfile                    ✅ standalone üretim imajı (root olmayan)
    ├── app/                          ✅ login, genel bakış, onaylar, kampanyalar, takvim, topluluk, denetim, güvenlik
    ├── components/ lib/              ✅ Shell (oturum/DRY_RUN bandı), UI, API istemcisi (CSRF), biçimlendirme
    └── e2e/                          ✅ Playwright: gerçek API (DRY_RUN, ayrı DB, seed-demo) + üretim derlemesi
```

## 10. Varsayımlar (onayınızı bekleyen)

1. **Yığın:** FastAPI + Celery/Redis + PostgreSQL + Next.js (n8n + Supabase değil).
2. **Tek marka / tek reklam hesabı** (platform başına). Çoklu marka gerekiyorsa tüm tablolara `brand_id` eklenmeli — şimdi eklemek ucuz, sonra pahalı.
3. **Para birimi TRY**, tutarlar `NUMERIC(14,2)` ana birimde saklanır; Meta/TikTok'a gönderirken platformun beklediği birime (Meta: kuruş/minor unit) çevrilir.
4. **Gün sınırı Europe/Istanbul**'a göredir. Reklam hesabının saat dilimi de Istanbul olarak ayarlanmalıdır; farklıysa günlük harcama hesapları kayar.
5. **Kill-switch ROAS eşiği** belirtilmediği için hedef ROAS (3.5) kullanıldı; gürültüyü önlemek için son 3 günde en az 1× hedef CPA harcama şartı eklendi. Daha düşük bir "zarar eşiği" (ör. başabaş ROAS) istiyorsanız tek satırla değiştirilebilir.
6. **Scaling** için ek güvenlik şartı: son 3 günde ≥ 3 dönüşüm (tek dönüşümle ölçeklendirmeyi önler). Kural, 24 saat cooldown ile günde en fazla bir kez artırır.
7. **Rakip istihbaratı:** Meta Ad Library API, Türkiye'deki ticari reklamlar için içerik döndürmez (yalnızca siyasi/sosyal konulu reklamlar ve AB'de gösterilen reklamlar). M1 bu nedenle (a) kendi hesap verisi, (b) Ad Library API'nin döndürdüğü kadarı ve (c) kullanıcının manuel eklediği rakip referansları ile çalışacak şekilde tasarlanacak; Ad Library'nin web arayüzünü kazımak Meta kullanım koşullarına aykırı olduğundan yapılmayacak.

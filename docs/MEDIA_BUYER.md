# Aşama 3 — Medya Satın Alma Ajanı (M4) ve Strateji (M1)

## 1. Akış

```mermaid
flowchart LR
  C[Onaylı kreatifler<br/>A/B/C] --> B[CampaignBuilder<br/>doğrulama + UTM]
  B --> G1[ActionGateway.push_paused<br/>platformda PAUSED]
  G1 --> L[request_launch<br/>hard-cap #1]
  L --> Q[(approval_queue<br/>LAUNCH_CAMPAIGN)]
  Q -->|insan onayı| X[activate<br/>hard-cap #2]
  X --> P[(Platform: ACTIVE)]
  P --> S[MetricsSync<br/>metrics_daily upsert]
  S --> O[Optimizer<br/>kural motoru]
  O -->|pause / ≤%20 bütçe| G2[ActionGateway]
  O -->|>%20 bütçe| Q
  O -->|yorgunluk| CG[CreativeGenerator<br/>yeni varyasyonlar → onay]
  S --> M1[WeeklyStrategyAgent<br/>strategy_reports]
```

Her yazma işlemi `app/safety/gateway.py` üzerinden geçer; platform istemcilerini doğrudan çağıran
başka kod yoktur. Her adım `audit_logs`'a yapılandırılmış JSON olarak yazılır (gerekçe, girdiler,
eşikler, `dry_run`, `correlation_id`, `rule_id`, `approval_id`).

## 2. Hard-cap (app/safety/hard_cap.py)

| Denetim | Davranış |
|---|---|
| Öngörülen günlük bütçe (değişiklik sonrası) > `DAILY_SPEND_HARD_CAP` | **Engel** — onayla bile aşılamaz |
| Bu ay harcanan + bugün kalan öngörülen > `MONTHLY_BUDGET_CAP` | **Engel** |
| Kampanya para birimi ≠ `CURRENCY` | **Engel** (karşılaştırılamaz) |
| Bu tempoyla ay sonunda aylık tavan aşılır | Uyarı (onay özetinde gösterilir) |
| Bugünkü harcama ≥ günlük tavanın `%INTRADAY_PAUSE_THRESHOLD_PCT` (95) | **Acil durdurma**: tüm aktif kampanyalar duraklatılır |
| Aylık harcama ≥ aylık tavanın `%MONTHLY_PAUSE_THRESHOLD_PCT` (98) | **Acil durdurma** |

Öngörülen günlük bütçe = aktif CBO kampanya bütçeleri + CBO olmayan kampanyalardaki aktif reklam
seti bütçeleri + ömür boyu bütçelerin günlük ortalaması (süre bilinmiyorsa tamamı). Harcama
`metrics_daily` hesap satırlarından okunur (gün sınırı Europe/Istanbul).

Yayına alma ve bütçe artışı onaylarında hard-cap **iki kez** denetlenir: talep anında ve onay
yürütülürken (arada başka kampanyalar açılmış olabilir). Yürütme anındaki engel, onayı
`execution_failed` yapar ve hata audit'e yazılır; platformda hiçbir şey değişmez.

> Platform gerçekleşen harcamayı bütçenin biraz üzerine çıkarabilir (Meta günlük bütçenin %75'e
> kadar fazlasını tek günde harcayabilir, haftalık ortalamayı korur). Bu yüzden gün içi %95 acil
> durdurma eşiği vardır; ek güvence için Meta'da `set_account_spend_cap` ile hesap harcama limiti
> (platform tarafı ikinci kilit) kurulması önerilir ([GO_LIVE.md §3](GO_LIVE.md); `preflight` limit yoksa uyarır).

## 3. Yönlendirme matrisi (ActionGateway)

| Aksiyon | Hard-cap | İnsan onayı |
|---|---|---|
| Kampanyayı PAUSED kur | toplam set bütçesi ≤ günlük tavan | Hayır (harcama yaratmaz) |
| Yayına alma (PAUSED → ACTIVE) | ✅ ×2 | **Her zaman** — "Düzenle" ile set bütçeleri değiştirilebilir |
| Bütçe artışı ≤ %20 ve son 24 saatte değişiklik yok | ✅ | Hayır |
| Bütçe artışı > %20, 24 saatte ikinci artış veya manuel | ✅ ×2 | Evet — "Düzenle" ile yeni tutar |
| Bütçe azaltma, duraklatma | — | Hayır (zarar kesme her zaman serbest) |
| Kural `requires_approval=true` ise duraklatma | — | Evet (PAUSE_ENTITY) |

## 4. Kural motoru (app/agents/media_buyer/rules.py, optimizer.py)

Varsayılan kurallar (`optimization_rules`, eşikler `.env` KPI'larına `ref` ile bağlı):

| Kural | Seviye | Sıklık | Koşul | Aksiyon |
|---|---|---|---|---|
| `kill_switch_no_conversion` | ad set | saatlik | ömür boyu harcama > 2 × hedef CPA ve 0 dönüşüm | duraklat |
| `kill_switch_low_roas_3d` | ad set | günlük | son 3 tam günün **her birinde** ROAS < hedef ve 3 günde harcama ≥ 1 × CPA | duraklat |
| `scale_winners_20pct` | ad set | günlük | son 3 gün ROAS > hedef, frekans < 2.8, ≥ 3 dönüşüm | bütçe +%20 |
| `ad_fatigue_refresh` | reklam | günlük | 7 günlük CTR trendi ≤ −%25 ve dünkü frekans > 3.2 | 3 yeni varyasyon → onay |

- **Yetersiz veri → aksiyon yok.** Pencerede satır yoksa, bir gün eksikse veya oran hesaplanamıyorsa koşul sağlanmaz.
- `last_n_days`, `each_of_last_n_days`, `trend` bugünü hariç tutar (tamamlanmış günler); `lifetime` ve `today` dahil eder.
- Frekans, günlük frekansların gösterim ağırlıklı ortalamasıdır (platformun pencere frekansının yaklaşığı).
- Öncelik sırası: zarar kesme (10, 20) → ölçekleme (50) → yorgunluk (60). Bir çalışmada duraklatılan varlığa sonraki kurallar uygulanmaz; varlık başına en fazla bir bütçe değişikliği.
- Bekleme süresi: aynı kural aynı varlıkta `cooldown_hours` içinde tekrar tetiklenmez (audit kayıtlarından okunur).
- Eşzamanlılık: PostgreSQL advisory lock; ikinci çalışma "skipped" olarak audit'lenir.
- Yorgunluk aynı reklam setinde bir kez ele alınır: setteki herhangi bir kreatif için onay/yayın bekleyen varyasyon varsa yenisi üretilmez.
- Kural DSL'i `validate_rule` ile doğrulanır (bilinmeyen metrik/pencere/ayar referansı, sayısal olmayan ayar, %0–100 dışı bütçe adımı reddedilir).

## 5. UTM

`utm_source` platform, `utm_medium=paid_social`, `utm_campaign=<kampanya-slug>-<kısa id>`,
`utm_term=<reklam seti>`, `utm_content=<varyasyon>-<açı>-<kreatif kısa id>`. Hedef URL https ve marka
alan adında olmalıdır; mevcut farklı bir UTM değeri sessizce ezilmez. Platform makroları
(`{{ad.id}}`, `__CID__` …) reklamın `url_tags` alanına eklenir.

## 6. Pixel / CAPI doğrulama (app/integrations/meta/capi.py)

Gönderim öncesi: `event_time` (gelecekte değil, ≤ 7 gün), `event_id` (Pixel ile tekilleştirme),
`event_source_url`, en az bir eşleştirme anahtarı, PII'nin SHA-256 hash'li olması (e-posta küçük
harf/trim, telefon E.164 / TR 90), Purchase için `value > 0` ve 3 harfli para birimi. Geçersiz olaylar
gönderilmez; DRY_RUN'da hiçbir olay gönderilmez; canlıda `events_received` sayısı karşılaştırılır.

## 7. M1 — Haftalık strateji (app/agents/strategy/weekly.py)

Girdi: son 7 tam günün hesap KPI'ları (önceki hafta ve hedeflerle), açıya göre kırılım, en iyi/en kötü
kreatifler (en az 1 × hedef CPA harcamış olanlar), kural aksiyonları; rakipler için
`config/competitors.yaml` manuel notları + Meta Ad Library (varsa). LLM yalnızca bu verileri kullanır;
bilinmeyen teklif kimlikleri atılır ve "veri boşlukları" rapora yazılır. Çıktıdaki `next_week_briefs`
`WeeklyStrategyAgent.briefs()` ile doğrudan `CreativeGenerator`'a verilebilir (Aşama 4: haftalık rapor işi her pazartesi üretir).

**Sınır:** Ad Library API, Türkiye'de gösterilen ticari reklamları genelde döndürmez (yalnızca AB/AEA
ve siyasi reklamlar). Rakip içgörüsü bu yüzden ağırlıkla manuel notlara dayanır.

## 8. DRY_RUN modları

| Kimlik bilgisi | DRY_RUN | Reklam istemcisi |
|---|---|---|
| yok | true | `SimulatedAdPlatform` — bellek içi, performans profilli simülatör |
| var | true | `DryRunAdPlatform` — **gölge mod**: okumalar gerçek API, yazmalar kaydedilir ama gönderilmez |
| var | false | gerçek istemci (yalnızca `LIVE_MODE_CONFIRMATION` ile) |
| yok | false | başlatma hatası |

## 9. REST uç noktaları (Bearer `API_ADMIN_TOKEN`)

| Uç nokta | Açıklama |
|---|---|
| `POST /campaigns` | Plan → PAUSED kurulum → yayına alma onay talebi (422: plan hataları listesi) |
| `GET /campaigns/{id}` | Kampanya, setler, reklamlar, UTM'li URL'ler |
| `POST /entities/{id}/pause` | Manuel duraklatma (onaysız) |
| `POST /optimizer/run?frequency=hourly\|daily\|all` | Kural motorunu çalıştırır (Aşama 4: Celery saatlik/günlük çalıştırır) |
| `GET /rules` | Kurallar, son değerlendirme/tetiklenme zamanları |
| `GET /hard-cap` | Öngörülen günlük bütçe, bugün/ay harcaması, tavanlar, acil durum nedenleri |
| `POST /approvals/{id}/decision` | Yayına alma / bütçe / duraklatma onayları da buradan yürütülür |

## 10. Bilinen sınırlar

- Meta/TikTok uç nokta ve alan adları resmi dokümana erişilemeden yazıldı → gölge mod + sandbox doğrulaması şart (bkz. API_ACCESS.md).
- ✅ (Aşama 4) Onaylanan yorgunluk varyasyonu, ebeveynin aktif reklam setlerine eklenir ve ebeveyn duraklatılır
  (OPERATIONS.md §4). **Tasarım değişikliği:** Aşama 3'te iki onay planlanmıştı (kreatif onayı + ayrı yayına alma
  onayı). Bütçe değişmediği için tek onaya indirildi; varyasyon onay mesajı bunu açıkça yazar. İki onay
  istenirse rotasyon kancası `request_launch` benzeri ayrı bir talebe çevrilebilir.
- ✅ (Aşama 4) Metrik senkronu ve optimizer Celery ile zamanlanır; uyarılar Telegram/Slack/WhatsApp/e-posta'ya gider.
- Bütçe artışı tavanı aşacaksa artış engellenir; "tavana kadar kısmi artış" bilinçli olarak yapılmaz (öngörülebilirlik).
- Platformun gecikmeli/düzeltilen atıf verisi için her senkron son 7 günü yeniden yazar; kural kararları o anki veriye dayanır.
- TikTok simülasyonu CLI'da yok (TikTok reklamı video varlığı gerektirir; medya üretimi Aşama 4).

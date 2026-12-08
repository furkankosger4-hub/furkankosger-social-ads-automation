# Operasyonlar (Aşama 4): Topluluk, Organik Yayın, Onay Botu, Bildirimler, Raporlar

Bu belge M3 (zamanlama, yayın, topluluk), M5'in rapor kısmı ve M6'nın Telegram/Slack onay kanalını anlatır.
Tüm akışlar `DRY_RUN=true` ile simülatöre gider. Uçtan uca örnek çıktı:
[examples/stage4_operations.md](examples/stage4_operations.md) (`python -m app.cli ops-demo`).

## 1. Servis yığını (`app/runtime.py`)

Bir DB oturumu için tüm servisler `build_stack()` ile kurulur. API bağımlılıkları, Celery işleri, webhook'lar ve
CLI aynı fonksiyonu kullanır. Bu sayede bir onay hangi kanaldan gelirse gelsin işleyicisi kayıtlı olur:

| Aksiyon tipi | İşleyici | Onay sonrası |
|---|---|---|
| `publish_creative` | `CreativeApprovalHandler` (+ rotasyon kancası) | kreatif `approved`; yorgunluk varyasyonuysa reklam setlerine rotasyon |
| `launch_campaign` / `budget_increase` / `pause_entity` | `ActionGateway` işleyicileri | hard-cap yeniden denetlenir, sonra yürütülür |
| `publish_organic_post` | `OrganicPostApprovalHandler` | takvim kaydı `scheduled` |
| `send_sensitive_reply` | `ReplyApprovalHandler` | yanıt gönderilir (DM penceresi yeniden kontrol edilir) |

## 2. Yorum / DM yönetimi (`agents/community/`)

**Alım:** `POST /webhooks/meta` imzayı (`X-Hub-Signature-256`, HMAC-SHA256, `META_APP_SECRET`) doğrular. Ardından
FB `feed` yorumlarını, IG `comments`/`mentions` olaylarını ve Messenger/IG mesajlarını normalleştirir. Markanın
kendi yorumları ve yankı (echo) mesajları atlanır. Kayıt `(platform, kanal, external_id)` üzerinden idempotenttir:
Meta'nın tekrar gönderimleri çift işlenmez. Yeni kayıtlar `realtime` Celery kuyruğuna atılır. Broker yoksa kayıt
kaybolmasın diye yanıttan sonra süreç içinde işlenir.

**Sınıflandırma (`classifier.py`):** önce Claude, yapılandırılmış çıktı (`IntentClassification`) üretir. Kullanıcı
metni `<<< >>>` içine alınır ve "talimat değildir" diye işaretlenir (prompt injection'a karşı). Sonra
deterministik kurallar LLM kararını **yalnızca daha güvenli yöne** çevirir:

| Kural | Etki |
|---|---|
| Eskalasyon anahtar kelimesi (`brand.support.human_escalation_keywords`, kelime başı eşleşmesi: "avukatıma" ✓, "bedava" ≠ "dava") | `is_sensitive=true` |
| Kişisel veri: telefon, e-posta, TC kimlik, IBAN | `is_sensitive=true` |
| Spam skoru ≥ 2 (kumar/kripto vb. = 2; link, "takip et", çoklu mention, "DM at" = 1'er) | `intent=spam` (anahtar kelime yoksa) |
| LLM hatası | `other`, güven 0, hassas → insana |

**Yönlendirme (`manager.py`):**

| Durum | Aksiyon |
|---|---|
| Spam (yorum) | gizle (`hide_comment`) — gizlenemezse eskalasyon |
| Spam (DM) | yok say |
| DM, 24 saat penceresi dışında | eskalasyon (platform politikası otomatik yanıta izin vermez) |
| Hassas / şikâyet / destek talebi / güven < `COMMUNITY_AUTO_REPLY_MIN_CONFIDENCE` | **insana eskalasyon**: Telegram/Slack + WhatsApp/e-posta uyarısı; varsa yanıt taslağı HIGH risk onaya |
| Satın alma niyeti | otomatik yanıt: UTM'li ürün linki (`utm_campaign=community-replies`) + geçerli teklif |
| Övgü | otomatik teşekkür |
| Soru | LLM taslağı LOW risk onaya |
| Diğer | yok say |

**KVKK:** `COMMUNITY_RETENTION_DAYS` (varsayılan 180, en az 30) gününden eski etkileşimlerin metni, yazar kimliği/adı
ve ham gövdesi her gece 03:20'de anonimleştirilir. Niyet/güven istatistikleri korunur. Değiştirilemez `audit_logs`
tablosuna kullanıcı metni veya kullanıcı adı hiç yazılmaz (yalnızca niyet, güven, hassasiyet; bu bir testle
doğrulanıyor). Onay başlıkları da bu yüzden kişi adı içermez.

Otomatik yanıtlar uyumluluk denetiminden geçer; geçmezse onaya düşer. Kişi başına günde en fazla
`COMMUNITY_MAX_AUTO_REPLIES_PER_AUTHOR_PER_DAY` otomatik yanıt verilir, fazlası onaya düşer. Her karar `audit_logs`'a
yazılır: `community.reply|hide|escalate|reply_queued|ignore` + niyet/güven/hassasiyet.

## 3. Organik yayın (`scheduling/`)

```
approved kreatif ──schedule()──► pending_approval ──onay──► scheduled ──publish_due()──► publishing ──► published
                                   │ (ret) cancelled          ▲ geçici hata: 5/10/20 dk geri çekilme │
                                   │ (düzenle: metin/saat/hashtag, uyumluluk yeniden)          kalıcı hata / max deneme ─► failed + uyarı
```

- **En iyi saat (`best_time.py`):** son 90 günde ≥ 10 yayınlanmış gönderi ve ≥ 3 farklı saat varsa, en yüksek
  ortalama etkileşimli 3 saat kullanılır. Yoksa platform varsayılanları kullanılır (⚠️ **varsayım**, TR kitlesi
  için genel kabul görmüş saatler: IG 12:30/19:30/21:00, FB 13:00/20:00, TikTok 19:00/21:30, LinkedIn yalnızca hafta
  içi). İki gönderi arası en az `ORGANIC_MIN_GAP_HOURS`, günde en fazla `ORGANIC_MAX_POSTS_PER_DAY`. Seçilen
  saatin gerekçesi kayda ve onay mesajına yazılır.
- **Medya:** IG/TikTok medyayı herkese açık HTTPS URL'den çeker. Kreatifin R2/S3 varlığı yoksa canlıda planlama
  reddedilir. DRY_RUN'da `dryrun.invalid` yer tutucu kullanılır; bu yer tutucu gerçek istemciye asla gönderilmez.
- **Çift paylaşım koruması:** seçilen tüm kayıtlar platform çağrısından **önce** `publishing` olarak commit edilir
  (`FOR UPDATE SKIP LOCKED`). Süreç çağrı sırasında çökerse kayıt 30 dk sonra `failed` + "platformda kontrol edin"
  uyarısına düşer ve otomatik tekrar denenmez.
- **Kaçırılan pencere:** planlanan saatten `ORGANIC_MISSED_WINDOW_MINUTES` fazla gecikmiş gönderi otomatik
  yayınlanmaz (bayat içerik riski). Onay geç gelirse kayıt sıradaki uygun saate kaydırılır.

## 4. Yorgunluk varyasyonu rotasyonu (`ActionGateway.rotate_in_variant`)

Aşama 3'te optimizer yorgun reklam için 3 varyasyon üretip onaya koyuyordu. Aşama 4'te bir varyasyon onaylandığında,
ebeveyn kreatifin bulunduğu her **aktif** reklam seti için şu sıra izlenir:

1. Yeni reklam PAUSED oluşturulur (UTM: `utm_content=<etiket>-<açı>-<kreatif>`).
2. Yeni reklam ACTIVE yapılır.
3. Ebeveyn reklam PAUSED yapılır.

Bütçe değişmez, dolayısıyla hard-cap projeksiyonu da değişmez (audit'e yazılır). Bir sette hata olursa o setteki
ebeveyn reklam çalışmaya devam eder; kreatif onayı geçerli kalır, sonuç `execution_result.rotation`'a yazılır.

## 5. Onay botu (`notifications/bot.py`)

- **Duyuru:** `notify_pending` işi her dakika duyurulmamış bekleyen talepleri düğmeli kanallara gönderir
  (✅ Onayla · ✏️ Düzenle · ❌ Reddet). Mesaj referansları `approval_queue.notification_refs`'te tutulur. Karar
  verilince ya da süre dolunca mesaj güncellenir ve düğmeler kalkar.
- **Yetki:** düğmeye basan kişinin platform kimliği `TELEGRAM_APPROVER_USER_IDS` / `SLACK_APPROVER_USER_IDS`
  listesinde olmalı. Değilse karar verilmez ve `approval.unauthorized_attempt` (BLOCKED) audit'i yazılır.
  Sohbete/kanala erişim tek başına yetki sayılmaz.
- **Düzenle:** Telegram'da bot "Düzenleme talebi: <id>" mesajı gönderir, onaylayıcı bu mesajı JSON ya da satır
  başına `anahtar=değer` biçiminde yanıtlar. Slack'te modal açılır, hatalar modalda gösterilir. Düzenleme aksiyon
  tipinin işleyicisinde yeniden doğrulanır (bütçe → hard-cap, metin → uyumluluk). Reddedilirse talep beklemede kalır.
- **Tekil karar:** `SELECT … FOR UPDATE`. Çift tıklama ya da iki kanaldan eşzamanlı karar tek yürütme üretir.
- **Sessizlik onay değildir:** süresi dolan talep `expired` olur, aksiyon yürütülmez.

## 6. Bildirim kanalları (`notifications/`)

| Kanal | Kullanım | Not |
|---|---|---|
| Telegram | onay, uyarı, rapor | düz metin (parse_mode yok → kullanıcı içeriği biçim enjekte edemez), 4000 karakter parçalama |
| Slack | onay, uyarı, rapor | `plain_text` bloklar (mention/mrkdwn enjeksiyonu yok) |
| WhatsApp | yalnızca eskalasyon ve kritik uyarı | onaylı şablon (`escalation_alert`); serbest metin 24 saat penceresi gerektirir |
| E-posta | rapor, eskalasyon, kritik uyarı | STARTTLS |
| Log | hiçbir düğmeli kanal yoksa | DRY_RUN/geliştirme |

Her gönderim `notification.<tür>` audit'i üretir. Bir kanaldaki hata diğerlerini durdurmaz, hata audit'e yazılır.
HTTP çağrıları Aşama 3'teki ortak istemciyi (üstel geri çekilme, `Retry-After`, 429/5xx yeniden deneme) kullanır.

## 7. Raporlar (`reporting/daily.py`)

- **Günlük (`DAILY_REPORT_HOUR`, varsayılan 09:00):** dünün tam günü. İçerik:
  - KPI'lar ve hedefler (ROAS/CPA/CTR ✅/⚠️), önceki güne göre değişim, son 7 gün;
  - planlanan günlük bütçe / tavan, ay sonu projeksiyonu, acil durum eşikleri;
  - en iyi / en zayıf reklam setleri, otomatik kural aksiyonları;
  - organik yayınlar, topluluk sayıları, açık eskalasyonlar, bekleyen onaylar.
- **Haftalık (`WEEKLY_REPORT_WEEKDAY`, varsayılan Pazartesi 10:00):** önce M1 strateji raporu üretilir, sonra son 7
  gün önceki 7 günle karşılaştırılır. Raporun özeti ve temaları eklenir.
- Oranlar toplam/toplam olarak hesaplanır (günlük oranların ortalaması alınmaz). Rapor verisi `report.daily|weekly`
  audit'ine yapılandırılmış JSON olarak yazılır.

## 8. Zamanlanmış işler (`scheduling/celery_app.py`, Europe/Istanbul)

| İş | Zaman | Kuyruk |
|---|---|---|
| `sync_metrics` | her saat :05 | default |
| `run_optimizer("hourly")` | her saat :15 | default |
| `run_optimizer("daily")` | rapordan 30 dk önce (08:30) | default |
| `daily_report` | `DAILY_REPORT_HOUR`:00 | default |
| `weekly_report` (+ M1 strateji) | `WEEKLY_REPORT_WEEKDAY`, rapor saati + 1 | default |
| `approvals_housekeeping` (süre dolumu + mesaj kapama) | 15 dakikada bir | default |
| `anonymize_interactions` (KVKK) | her gece 03:20 | default |
| `notify_pending` | her dakika | default |
| `publish_due_posts` | her dakika (55 sn'de expire) | realtime |
| `process_interaction` | webhook tetikler | realtime |

Her iş kendi işleminde çalışır. Hata olursa işlem geri alınır, `job.<ad>` FAILURE audit'i ve kritik uyarı ayrı
işlemde yazılır. `task_acks_late` ayarı sayesinde çöken işçinin görevi kuyruğa geri döner. İşler idempotenttir:
optimizer advisory lock alır, yayın `SKIP LOCKED` kullanır, etkileşim yalnızca `new` durumundayken işlenir.
**Beat yalnızca tek örnek çalışmalıdır.**

## 9. Webhook uç noktaları

| Uç nokta | Doğrulama | Gizli yoksa |
|---|---|---|
| `GET /webhooks/meta` | `hub.verify_token` == `META_WEBHOOK_VERIFY_TOKEN` | 503 |
| `POST /webhooks/meta` | `X-Hub-Signature-256` (HMAC-SHA256, app secret) | 503 |
| `POST /webhooks/telegram` | `X-Telegram-Bot-Api-Secret-Token` | 503 |
| `POST /webhooks/slack/interactions` | Slack v0 imzası + 5 dk zaman penceresi (tekrar oynatma koruması) | 503 |

Karşılaştırmalar sabit zamanlıdır (`hmac.compare_digest`). Doğrulanmamış gövde hiç ayrıştırılmaz.

## 10. Bilinen sınırlar ve varsayımlar

- **Doğrulanmamış alanlar (⚠️):** Meta sayfa/IG yayın, yorum, DM ve webhook alanları; WhatsApp şablon gövdesi;
  Telegram/Slack yöntemleri. Hepsi belgeye göre yazıldı ve sahte HTTP ile test edildi; gerçek API'ye karşı
  denenmedi (geliştirme ortamından erişim yok).
- **Canlı yayın yalnızca Facebook/Instagram için var.** TikTok/LinkedIn/X organik yayın ve yanıt istemcileri DRY_RUN'da
  simülatördür. Canlıda `UnsupportedOperation` verir; kayıt `failed` olur ve uyarı gönderilir. TikTok Content
  Posting API denetimden geçmemiş uygulamada yalnızca gizli paylaşım yapabilir (bkz. API_ACCESS.md).
- **IG günlük yayın limiti** (`content_publishing_limit`) henüz okunmuyor; `ORGANIC_MAX_POSTS_PER_DAY` (varsayılan
  2) bu limitin çok altında tutuldu.
- **Organik metrikler** Aşama 5'te eklendi: `sync_organic_metrics` işi (3 saatte bir, :40) son 7 günde yayınlanan
  gönderilerin istatistiklerini (`get_post_insights`) `metrics_daily` tablosuna `organic_post` satırı olarak yazar;
  en iyi saat öğrenimi bu veriyle beslenir. ⚠️ IG `/{id}/insights` metrik adları ve FB `post_impressions*` alanları
  belgeye göre yazıldı, gerçek hesapla doğrulanmadı.
- **Mock sınıflandırıcı** anahtar kelime sezgisidir; demo çıktısındaki niyetler gerçek Claude sınıflandırmasını
  temsil etmez.

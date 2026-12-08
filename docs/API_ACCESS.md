# Gereken Hesaplar, İzinler ve Uygulama İncelemeleri

Canlıya geçmeden önce sağlanması gereken her şey. Sistem `DRY_RUN=true` ile bunlar
olmadan da uçtan uca çalışır. Uygulama incelemeleri (app review) **günler-haftalar**
sürebildiğinden bu listeye şimdiden başlamanız önerilir.

> Not: Platform izin adları ve inceleme süreçleri sık değişir. Başvuru öncesi ilgili
> platformun güncel geliştirici dokümantasyonunu kontrol edin.
>
> ⚠️ **Aşama 3 doğrulama durumu:** Meta Marketing/CAPI/Ad Library ve TikTok Marketing API
> istemcileri yazılırken `developers.facebook.com` ve `business-api.tiktok.com` geliştirme
> ortamından erişilemedi. Uç nokta ve alan adları bilgiye dayanır ve yalnızca sahte HTTP
> yanıtlarıyla test edilmiştir. Canlıya geçmeden önce: (1) kimlik bilgilerini girip `DRY_RUN=true`
> ile **gölge mod**da okuma çağrılarını (hesap bilgisi, insights) doğrulayın, (2) sandbox/test
> reklam hesabında tek bir PAUSED kampanya oluşturun. Platforma özgü eşlemeler
> `app/integrations/meta/marketing.py` ve `app/integrations/tiktok/marketing.py` başındaki
> sabitlerde toplanmıştır.

## 1. Meta (Facebook + Instagram + Reklamlar)

**Hesaplar**
- Meta Business Manager (Business Portfolio), doğrulanmış işletme (Business Verification) önerilir.
- Reklam hesabı (`act_…`), saat dilimi **Europe/Istanbul**, para birimi **TRY**.
- Facebook Sayfası + ona bağlı **Instagram Business/Creator** hesabı.
- Meta Pixel + Conversions API (CAPI) erişim token'ı (Events Manager).
- Meta for Developers'da **Business** tipi uygulama.
- Business Manager'da **Sistem Kullanıcısı** (admin) — süresiz token için; sayfa, IG hesabı, reklam hesabı ve pixel'e bu kullanıcıya varlık ataması yapılmalı.

**İzinler (Advanced Access + App Review gerekebilir)**

| İzin | Ne için |
|---|---|
| `ads_management`, `ads_read` | Kampanya/ad set/ad oluşturma, bütçe, durum, Insights |
| `business_management` | Varlık erişimi, sistem kullanıcısı |
| `pages_show_list`, `pages_read_engagement`, `pages_manage_posts` | Facebook sayfası gönderileri |
| `pages_manage_engagement` | Sayfa yorumlarını yanıtlama / gizleme |
| `pages_messaging` | Messenger DM yanıtları |
| `instagram_basic`, `instagram_content_publish` | IG gönderi/Reels yayınlama |
| `instagram_manage_comments` | IG yorumlarını okuma/yanıtlama/gizleme |
| `instagram_manage_messages` | IG DM'leri |
| `instagram_manage_insights`, `read_insights` | Organik erişim/etkileşim |

**Kısıtlar ve uyarılar**
- **Mesajlaşma 24 saat penceresi:** DM'lere otomatik yanıt yalnızca kullanıcının son mesajından sonraki 24 saat içinde gönderilebilir; sistem bu pencere dışındaki yanıtları insan ekibe yönlendirecek.
- **IG yayın limiti:** Instagram Graph API ile 24 saatte sınırlı sayıda gönderi yayınlanabilir (güncel limit API'den `content_publishing_limit` ile okunacak).
- **Medya URL'si:** IG ve TikTok medyayı herkese açık HTTPS URL'den çeker → R2/S3 public bucket veya imzalı URL gerekir.
- **Ad Library API:** Türkiye'de gösterilen ticari reklamlar için içerik döndürmez (bkz. ARCHITECTURE.md §10/7).
- Webhook'lar için herkese açık HTTPS uç noktası (canlıda domain + TLS) gerekir.

**Aşama 4 — topluluk ve organik yayın için ek kurulum**
- **Webhook aboneliği:** Uygulama panelinde *Webhooks* → `Page` nesnesi için `feed` ve `messages`,
  `Instagram` nesnesi için `comments`, `mentions`, `messages` alanlarına abone olun. Callback URL:
  `https://<alan-adınız>/webhooks/meta`, doğrulama token'ı: `META_WEBHOOK_VERIFY_TOKEN`. Gövde imzası
  `X-Hub-Signature-256` ile `META_APP_SECRET` kullanılarak doğrulanır; imzasız istek işlenmez.
- Sayfanın uygulamaya abone edilmesi gerekir (`POST /{page-id}/subscribed_apps`, `subscribed_fields=feed,messages`).
- **Sayfa token'ı:** `META_PAGE_ACCESS_TOKEN` (sistem kullanıcısından üretilen süresiz sayfa token'ı) — yoksa
  `META_SYSTEM_USER_TOKEN` denenir; bazı sayfa uç noktaları (yorum gizleme, Messenger) sayfa token'ı ister.
- ⚠️ `app/integrations/meta/social.py` ve `app/api/routers/webhooks.py` alan adları (container `status_code`,
  `media_publish`, `is_hidden`/`hide`, `messaging_type=RESPONSE`, webhook `changes[].value` biçimleri) belgeye
  dayanır, gerçek API'ye karşı **doğrulanmadı** — gölge modda ve test sayfasında denenmeli.

## 2. TikTok

İki **ayrı** geliştirici ürünü vardır:

**a) TikTok API for Business (Marketing API)** — reklamlar
- TikTok Ads Manager reklam hesabı (Advertiser ID), TikTok for Business Developers uygulaması.
- Kapsamlar: Ad Account Management, Ads Management, Reporting, Audience Management (gerekirse), Pixel/Events.
- Uzun ömürlü advertiser access token (OAuth ile alınır).
- Reklam kimliği: `TIKTOK_IDENTITY_ID` + `TIKTOK_IDENTITY_TYPE` (Ads Manager'da oluşturulan özel kimlik
  veya yetkilendirilmiş TikTok hesabı). Dönüşüm optimizasyonu için `TIKTOK_PIXEL_CODE`.
- TikTok reklamları **video** gerektirir ve reklam metni en fazla 100 karakterdir; kampanya kurucu
  video varlığı olmayan veya uzun metinli kreatifleri baştan reddeder.

**b) TikTok for Developers — Content Posting API** — organik paylaşım
- `video.publish` (doğrudan paylaşım) / `video.upload` (taslak) kapsamları.
- **Önemli:** Denetimden (audit) geçmemiş uygulamalar yalnızca **gizli (SELF_ONLY)** gönderi paylaşabilir. Herkese açık otomatik paylaşım için TikTok'un uygulama denetimini geçmek gerekir.
- TikTok yorum/DM API erişimi genel kullanıma sınırlıdır; TikTok yorum yönetimi bu nedenle "okuma + insan ekibe bildirim" seviyesinde planlanacaktır (erişim izniniz varsa genişletilir).

## 3. Google Ads (opsiyonel)
- Google Ads hesabı + MCC (yönetici hesap) önerilir.
- **Developer token** (Basic/Standard Access başvurusu; test token yalnızca test hesaplarında çalışır).
- Google Cloud projesi, OAuth client, refresh token.

## 4. LinkedIn / X (opsiyonel)
- **LinkedIn:** Şirket sayfası paylaşımı için *Community Management API* erişimi (LinkedIn onayı gerekir), `w_organization_social`, `r_organization_social` kapsamları.
- **X:** Paylaşım için ücretli API katmanı gerekebilir; maliyet/limitleri kontrol edin.

## 5. Diğer servisler

| Servis | Gerekli | Not |
|---|---|---|
| Anthropic API anahtarı | Evet (canlı) | Metin üretimi, sınıflandırma, strateji |
| fal.ai / HeyGen / ElevenLabs | Hayır | Yoksa yalnızca prompt/brief üretilir |
| Cloudflare R2 veya AWS S3 | Medya yayını için evet | Public okuma veya imzalı URL |
| Telegram Bot (@BotFather) | Telegram veya Slack'ten biri | `TELEGRAM_APPROVER_CHAT_IDS` (mesajın gideceği sohbetler) **ve** `TELEGRAM_APPROVER_USER_IDS` (düğmeye basmaya yetkili kişiler); webhook: `setWebhook` ile `https://<alan-adı>/webhooks/telegram`, `secret_token=TELEGRAM_WEBHOOK_SECRET`, `allowed_updates=["callback_query","message"]` |
| Slack App | Telegram veya Slack'ten biri | Kapsamlar: `chat:write`; Interactivity Request URL: `https://<alan-adı>/webhooks/slack/interactions`; `SLACK_SIGNING_SECRET`, `SLACK_APPROVAL_CHANNEL_ID`, `SLACK_APPROVER_USER_IDS` (U… kimlikleri); bot kanala davet edilmeli |
| WhatsApp Cloud API | Hayır (eskalasyon için önerilir) | Meta Business'ta WhatsApp numarası (`WHATSAPP_PHONE_NUMBER_ID`), kalıcı token, **onaylı şablon** `escalation_alert` (tek gövde parametresi `{{1}}`, dil `tr`); alıcılar şablon dışı mesaj için 24 saat penceresinde olmalı — bu yüzden yalnızca şablon kullanılır |
| SMTP | Hayır | E-posta raporları ve kritik uyarılar için (STARTTLS, port 587) |
| Redis | Evet (canlı) | Celery broker/sonuç; `REDIS_URL` |
| Domain + TLS | Canlıda evet | Webhook'lar ve dashboard |

## 6. Konfigürasyonda doldurulması gerekenler

Prompt'taki şu yer tutucular henüz doldurulmadı; sistem bunlar olmadan (örnek değerlerle)
geliştirilip test edilebilir, ancak Aşama 2'de üretilen metinlerin kalitesi doğrudan
bunlara bağlıdır:

- Marka adı, sektör/iş modeli, değer önerisi → `config/brand.yaml`
- Hedef kitle (demografi, konum, ilgi alanı, acı noktaları) → `config/brand.yaml`
- Marka tonu → `config/brand.yaml`
- Hedef sosyal ve reklam platformları → `.env` (`ENABLED_*_PLATFORMS`)
- Bütçe tavanları ve KPI hedefleri → `.env` (şu an örnek değerler: 50.000 TL/ay, 2.500 TL/gün, ROAS 3.5, CPA 180 TL, CTR %1.8)

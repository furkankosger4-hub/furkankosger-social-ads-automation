# İçerik & Kreatif Motoru ve Onay Kuyruğu (Aşama 2)

## Akış

```mermaid
flowchart TD
    B["CreativeBrief<br/>(tema, teklif, platformlar)"] --> P["Prompt<br/>sabit sistem prompt'u = marka rehberi<br/>(önbelleğe alınır) + talep"]
    P --> L["Claude · yapılandırılmış çıktı<br/>(Pydantic şeması)"]
    L --> C{"Uyumluluk denetimi"}
    C -- "error var" --> R["İhlallerle 1 kez otomatik düzeltme"] --> C2{"Tekrar denetim"}
    C2 -- "hâlâ error" --> X["creatives: draft + failed<br/>audit: BLOCKED<br/>(onaya gitmez)"]
    C -- "temiz / uyarı" --> S
    C2 -- "temiz / uyarı" --> S["creatives: pending_approval"]
    S --> Q["approval_queue: PUBLISH_CREATIVE<br/>risk: medium (temiz) / high (uyarılı)"]
    Q --> D{"İnsan kararı<br/>dashboard · Telegram · Slack"}
    D -- Onayla --> A["creative: approved<br/>talep: executed"]
    D -- "Düzenle" --> E{"Düzenleme denetimi"}
    E -- geçti --> A
    E -- "error" --> Q
    D -- Reddet --> J["creative: rejected"]
```

## Formatlar

| Format | Metod | Çıktı | Not |
|---|---|---|---|
| Reklam metni | `generate_ad_copy` | 3 varyasyon (A/B/C): **Acı Noktası, Sosyal Kanıt, Aciliyet/Teklif**; her biri hook + başlık + ana metin + açıklama + CTA + gerekçe | Açılardan biri eksikse 1 kez yeniden istenir, yine eksikse hata |
| Reels/TikTok/Shorts senaryosu | `generate_reel_script` | Zaman aralıklı sahneler (görsel, seslendirme, ekran yazısı), caption, hashtag, müzik, HeyGen/ElevenLabs/Flux prompt'ları | 9:16 |
| Carousel | `generate_carousel` | 4–8 slayt (başlık, gövde, görsel brief'i), caption, Flux prompt'ları | 4:5 |
| Statik görsel | `generate_static_image_brief` | Konsept, görsel üstü başlık, kompozisyon, renk notları, Flux/Midjourney prompt'u | 1:1 / 4:5 |
| Metin gönderisi | `generate_text_post` | Gövde, hashtag, CTA | Platforma göre uzunluk |

Görsel/video/ses **prompt'ları** üretilir ve `creatives.media_prompts`'ta saklanır. Üretilen dosyalar
`attach_asset()` ile S3/R2'ye (DRY_RUN'da yerel `var/storage/`) yüklenip `creatives.assets`'e eklenir.
Flux/HeyGen/ElevenLabs API'lerini **çağırıp dosya üretme** bu aşamada yoktur (bkz. "Bilinen sınırlar").

## Uyumluluk denetleyicisi

Kurallar deterministiktir; Türkçe büyük/küçük harf (İ/ı) ve ekler dikkate alınır
(`garanti` → *garantili, GARANTİSİ*). 5 karakterden kısa yasaklı terimler yalnızca tam kelime +
çoğul/hâl ekleriyle eşleşir (`kel` ≠ *kelime*).

| Kod | Önem | Kontrol |
|---|---|---|
| `BANNED_WORD`, `BANNED_PATTERN` | error | Marka rehberindeki yasaklı kelime/regex (hashtag'ler dahil) |
| `PERSONAL_ATTRIBUTE` | error | Okuyucuya kişisel özellik sorusu (*Kilolu musun?, Borçlu musunuz?*) — Meta/TikTok politikası |
| `PROHIBITED_CLAIM` | error | Kesin sonuç, "X günde Y kilo", garantili kazanç, mucize |
| `CLAIM_NEEDS_EVIDENCE` | warning | "en iyi / 1 numara", önce/sonra, risksiz, "son 3 adet" |
| `URL_SHORTENER` / `EXTERNAL_LINK` | error / warning | bit.ly vb. / marka alan adı dışı link |
| `HEADLINE_TOO_LONG`, `PRIMARY_TEXT_TOO_LONG` | error | Marka rehberi sınırları |
| `TIKTOK_AD_TEXT_TOO_LONG`, `CAPTION_TOO_LONG`, `PLATFORM_HASHTAG_LIMIT` | error | Platform sınırları (TikTok reklam metni 100, X 280, IG 30 hashtag…) |
| `MISSING_FIELD`, `MISSING_DISCLAIMER` | error | Zorunlu alan / yasal ibare |
| `EXCESSIVE_CAPS`, `EXCESSIVE_PUNCTUATION`, `EMOJI_NOT_ALLOWED`, `INVALID_HASHTAG`, `TOO_MANY_HASHTAGS`, `FORMALITY_MISMATCH` | warning | Stil ve marka tonu |
| `RESTRICTED_CATEGORY` | warning | Marka kısıtlı kategorideyse her içerik insan incelemesine |
| `TONE_OFF_BRAND`, `LLM_POLICY_CONCERN`, `TONE_REVIEW_UNAVAILABLE` | warning | Claude ile ton puanı (eşik `COMPLIANCE_MIN_TONE_SCORE`) ve kuralların kaçırdığı politika riskleri |
| `HEADLINE_MAY_TRUNCATE`, `PRIMARY_TEXT_FOLDED` | info | Meta akışında kesilme |

**Tasarım ilkesi:** LLM incelemesi hiçbir zaman bir metni *geçirmez*, yalnızca uyarı ekleyebilir. LLM
erişilemezse sonuç sessizce "geçti" olmaz, `needs_review` olur. Kural hatası olan metinde LLM
çağrılmaz (maliyet).

Veritabanı da aynı kuralı uygular: `compliance_status = passed` olmayan kreatif `approved`/`live`
olamaz. `needs_review` bir kreatifi insan onaylarsa `compliance_report.human_override` kaydı düşülür.

## Onay kuyruğu

`ApprovalService` kanal bağımsızdır — dashboard, Telegram ve Slack aynı `decide()` metodunu çağırır.

| Kural | Uygulama |
|---|---|
| Tek karar | Satır kilidi (`SELECT … FOR UPDATE`) + durum kontrolü; ikinci karar `409` |
| Süre aşımı | `APPROVAL_DEFAULT_TTL_HOURS` (24 sa) sonunda `expired`; **yürütülmez**. `python -m app.cli expire-approvals` (Aşama 4'te Celery beat) |
| Düzenle | Yalnızca `hook, headline, primary_text, description, cta, content`; düzenlenen metin yeniden denetlenir, error varsa `422` ve talep **beklemede kalır** |
| Idempotency | `idempotency_key` aynıysa yeni talep açılmaz |
| Yürütme hatası | İşleyici savepoint içinde çalışır; hata olursa değişiklikler geri alınır, talep `execution_failed` |
| İşleyicisi olmayan aksiyon | `approved` olarak bekler (ör. `launch_campaign` yürütücüsü Aşama 3'te) |
| Denetim | `approval.requested`, `approval.approve/edit/reject`, `approval.execute.*`, `approval.expired` |

## REST API

`uvicorn app.api.main:app` — `/health` dışındaki tüm uç noktalar `Authorization: Bearer $API_ADMIN_TOKEN`
ister; token ayarlı değilse API `503` döner (kapalı başlar).

| Metod | Yol | Açıklama |
|---|---|---|
| `POST` | `/creatives/generate` | `{"format": "ad_copy", "brief": {...}}` → kreatifler + onay talepleri |
| `GET` | `/creatives/{id}` | Kreatif, uyumluluk raporu, medya prompt'ları |
| `GET` | `/approvals?status=pending` | Onay kuyruğu |
| `GET` | `/approvals/{id}` | Tek talep |
| `POST` | `/approvals/{id}/decision` | `{"decision": "approve"\|"edit"\|"reject", "reviewer": "ad", "note": "...", "edited_payload": {"changes": {...}}}` |

Hata kodları: `401` kimlik, `404` yok, `409` zaten karara bağlanmış, `410` süresi dolmuş,
`422` düzenleme denetimden geçmedi (ihlaller yanıtta), `502` LLM üretemedi.

## LLM kullanımı

- Model `LLM_MODEL=claude-opus-5-5`, `LLM_EFFORT=high`; yapılandırılmış çıktı (`messages.parse` + Pydantic).
- Sunucu tarafı reddetme yedeği açık (`fallbacks="default"`): model bir talebi politika gereği reddederse
  API aynı isteği yedek modelde çalıştırır. Hepsi reddederse `LLMRefusalError`.
- Retry/backoff SDK'da (`HTTP_MAX_RETRIES`), 429/5xx/bağlantı hatalarında; 401/400'de tekrar denenmez.
- Sistem prompt'u marka rehberinden üretilir ve istekler arasında sabittir → prompt önbelleği.
- `LLM_MODE=auto`: anahtar yoksa deterministik mock (DRY_RUN geliştirme ve testler). Canlı modda mock yasak.

## Bilinen sınırlar

- **Örnek çıktılar mock LLM ile üretildi** (`docs/examples/stage2_samples.md`); ortamda Anthropic anahtarı
  yoktu. Gerçek Claude istemcisi, sahte HTTP katmanıyla istek biçimi ve hata yolları açısından test edildi,
  ancak gerçek bir API çağrısıyla doğrulanmadı.
- Kişisel özellik ve iddia kalıpları **sınırlı anahtar kelime listeleridir**; kapsamlı değildir
  (ör. "Uykusuz musun?" kurallara takılmaz, yalnızca LLM incelemesi uyarı verebilir). Nihai güvence
  insan onayıdır.
- Platform metin sınırları yazım tarihindeki bilinen değerlerdir; Aşama 3–4'te güncel dokümanla doğrulanacak.
- Flux/HeyGen/ElevenLabs'e gerçek üretim çağrısı yapılmıyor; prompt + depolama hazır.

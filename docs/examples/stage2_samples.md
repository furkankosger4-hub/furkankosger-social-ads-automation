# Aşama 2 — Örnek Çıktılar

Marka: **Kavrulmuş** (kurgusal demo markası, `brand.demo.yaml`) · DRY_RUN=True

> ⚠️ Bu çıktılar **deterministik mock LLM** ile üretildi (ortamda Anthropic API anahtarı yok). Akışı, veri yapısını ve denetimleri gösterir; metin kalitesi gerçek Claude çıktısını temsil etmez.

## 1. Uyumluluk denetleyicisi — örnek vakalar

| Durum | Metin | Sonuç | Bulgular |
|---|---|---|---|
| Temiz metin | Bu hafta kavrulan çekirdekler iki günde kapında. | **passed** | — |
| Yasaklı kelime + Türkçe ek | Tazelik garantili, %100 arabica! | **failed** | `error` BANNED_WORD («garantili»)<br>`error` BANNED_WORD («%100») |
| Kişisel özellik sorusu (Meta politikası) | Stresli misin? Kahven hazır. | **failed** | `error` PERSONAL_ATTRIBUTE («Stresli misin») |
| Listede olmayan kişisel özellik (LLM incelemesine kalır) | Uykusuz musun? Kahven hazır. | **passed** | — |
| Kanıt gerektiren üstünlük iddiası | Türkiye'nin en iyi kahvesi burada. | **needs_review** | `warning` CLAIM_NEEDS_EVIDENCE («Türkiye'nin en») |
| Kısaltılmış link | Hemen incele: https://bit.ly/kahve | **failed** | `error` URL_SHORTENER («https://bit.ly/kahve») |
| Büyük harf ve ünlem | HEMEN ŞİMDİ ABONE OL!! | **needs_review** | `warning` EXCESSIVE_CAPS<br>`warning` EXCESSIVE_PUNCTUATION («!!») |

## 2. Üretilen kreatifler

### Reklam metni A/B/C (3 psikolojik açı)

_Model: `mock-llm` · varyasyon grubu `2fa501bd-d299-4393-95f9-03da46405b78`_

#### A · `ad_copy` · açı: `pain_point`

- **Hook:** Marketteki kahvenin bayat ve aromasız olması canını mı sıkıyor?
- **Başlık:** Bu derde pratik bir çözüm
- **Metin:** Marketteki kahvenin bayat ve aromasız olması günlük hayatını zorlaştırmasın. Haftada bir kavrulan nitelikli kahve çekirdekleri, abonelikle iki günde kapında. Nasıl çalıştığını incele, sana uygun olanı seç.
- **Açıklama:** Detaylar sayfada
- **CTA:** LEARN_MORE
- **Uyumluluk:** `passed` · ton puanı 8/10
  - `info` `PRIMARY_TEXT_FOLDED` — Meta akışında ilk ~125 karakterden sonrası 'devamını gör' altında kalır.
- **Kreatif durumu:** `approved` · onay talebi `executed` (risk `medium`)

#### B · `ad_copy` · açı: `social_proof`

- **Hook:** Müşterilerimiz ne diyor?
- **Başlık:** Kahveseverler anlatıyor
- **Metin:** Kavrulmuş kullanıcılarının yorumlarına göz at. Haftada bir kavrulan nitelikli kahve çekirdekleri, abonelikle iki günde kapında. Deneyimleri okuyup kendin karar ver.
- **Açıklama:** Gerçek kullanıcı yorumları
- **CTA:** SHOP_NOW
- **Uyumluluk:** `passed` · ton puanı 8/10
  - `info` `PRIMARY_TEXT_FOLDED` — Meta akışında ilk ~125 karakterden sonrası 'devamını gör' altında kalır.
- **Kreatif durumu:** `approved` · onay talebi `executed` (risk `medium`)

#### C · `ad_copy` · açı: `urgency_offer`

- **Hook:** Bu fırsat hafta sonu bitiyor
- **Başlık:** Sınırlı süreli avantaj
- **Metin:** İlk abonelik ayında %20 indirim. Haftada bir kavrulan nitelikli kahve çekirdekleri, abonelikle iki günde kapında. Kampanya süresince geçerli.
- **Açıklama:** Kampanya koşulları sayfada
- **CTA:** GET_OFFER
- **Uyumluluk:** `passed` · ton puanı 8/10
  - `info` `PRIMARY_TEXT_FOLDED` — Meta akışında ilk ~125 karakterden sonrası 'devamını gör' altında kalır.
- **Kreatif durumu:** `rejected` · onay talebi `rejected` (risk `medium`)

### Reels / TikTok senaryosu

_Model: `mock-llm` · varyasyon grubu `73116e17-8282-4161-8402-2adf12aff7fe`_

#### A · `reel_script` · açı: `other`

- **Hook:** Marketteki kahvenin bayat ve aromasız olması? 3 saniyede çözümü gör.
- **Başlık:** Kış sabahları için taze kahve aboneliği — 20 sn dikey video
- **Metin:** Kış sabahları için taze kahve aboneliği: Haftada bir kavrulan nitelikli kahve çekirdekleri, abonelikle iki günde kapında.
- **CTA:** SHOP_NOW

| Zaman | Görsel | Seslendirme | Ekrandaki yazı |
|---|---|---|---|
| 0-3s | Yakın plan: sorunu yaşayan kişi, hafif hayal kırıklığı | Marketteki kahvenin bayat ve aromasız olması tanıdık geldi mi? | Tanıdık mı? |
| 3-10s | Ürünün kullanımı, hızlı kesmeler | Haftada bir kavrulan nitelikli kahve çekirdekleri, abonelikle iki günde kapında. | Pratik çözüm |
| 10-17s | Mutlu kullanıcı, sonuç anı | Farkı ilk günden hisset. | Fark et |
| 17-20s | Logo + ürün sayfası ekranı | Detaylar profildeki linkte. | İlk abonelik ayında %20 indirim |
- **Hashtag:** #kavrulmuş #yenisezon #keşfet
- **Medya prompt'u (heygen, sunucu avatar videosu, 9:16, 20 sn):** `Friendly Turkish presenter, natural light, vertical framing`
- **Medya prompt'u (elevenlabs, Türkçe seslendirme, 20 sn):** `Samimi, enerjik, orta tempolu Türkçe kadın sesi`
- **Uyumluluk:** `passed` · ton puanı 8/10
- **Kreatif durumu:** `pending_approval` · onay talebi `pending` (risk `medium`)

### Carousel

_Model: `mock-llm` · varyasyon grubu `fbb728a7-1b64-4ea2-94c2-a215fa609d1f`_

#### A · `carousel` · açı: `educational`

- **Hook:** Marketteki kahvenin bayat ve aromasız olması?
- **Başlık:** Marketteki kahvenin bayat ve aromasız olması?
- **Metin:** Kış sabahları için taze kahve aboneliği rehberi — kaydet, sonra lazım olur.
- **CTA:** LEARN_MORE

1. **Marketteki kahvenin bayat ve aromasız olması?** — Yalnız değilsin. _(görsel: Sade arka plan, büyük tipografi)_
2. **Neden olur?** — En yaygın 3 sebep ve kolay önlemler. _(görsel: İkonlu 3'lü liste)_
3. **Çözüm** — Haftada bir kavrulan nitelikli kahve çekirdekleri, abonelikle iki günde kapında. _(görsel: Ürün fotoğrafı, temiz kompozisyon)_
4. **Kendin dene** — İlk abonelik ayında %20 indirim _(görsel: Teklif kartı, marka renkleri)_
- **Hashtag:** #kavrulmuş #yenisezon #keşfet
- **Medya prompt'u (flux, kapak slaytı, 4:5):** `Minimal flat lay product photo, soft daylight, 4:5 social post`
- **Uyumluluk:** `passed` · ton puanı 8/10
- **Kreatif durumu:** `pending_approval` · onay talebi `pending` (risk `medium`)

### Statik görsel brief'i

_Model: `mock-llm` · varyasyon grubu `fb2bea59-0ac8-41d6-8c70-eb5f600c6a67`_

#### A · `static_image` · açı: `other`

- **Başlık:** Fark et
- **Metin:** Haftada bir kavrulan nitelikli kahve çekirdekleri, abonelikle iki günde kapında.
- **CTA:** SHOP_NOW
- **Hashtag:** #kavrulmuş #yenisezon #keşfet
- **Medya prompt'u (flux, ana görsel, 1:1):** `Clean studio product shot, natural light, centered, 1:1`
- **Uyumluluk:** `passed` · ton puanı 8/10
- **Kreatif durumu:** `pending_approval` · onay talebi `pending` (risk `medium`)

### LinkedIn metin gönderisi

_Model: `mock-llm` · varyasyon grubu `8cbd7047-8adf-42e1-995b-3780bc0d641c`_

#### A · `text_post` · açı: `other`

- **Metin:** Kış sabahları için taze kahve aboneliği üzerine kısa bir not: Haftada bir kavrulan nitelikli kahve çekirdekleri, abonelikle iki günde kapında.
- **CTA:** LEARN_MORE
- **Hashtag:** #kavrulmuş #yenisezon
- **Uyumluluk:** `passed` · ton puanı 8/10
- **Kreatif durumu:** `pending_approval` · onay talebi `pending` (risk `medium`)

## 3. Onay kararları (örnek)

| Talep | Karar | Kanal | Sonuç |
|---|---|---|---|
| Reklam metni A · Acı Noktası | dashboard:demo | dashboard | `executed` {"decision": "approve", "creative_id": "d14d4627-82e0-49f1-a361-fbb7cd5e23ce", "creative_status": "approved", "edited": false, "human_override": false} |
| Reklam metni B · Sosyal Kanıt | telegram:demo | telegram | `executed` {"decision": "edit", "creative_id": "ad8df1b2-6a51-443e-8e54-f28b7a0bb678", "creative_status": "approved", "edited": true, "human_override": false} |
| Reklam metni C · Aciliyet/Teklif | slack:demo | slack | `rejected` {} |

Reels senaryosunda yasaklı ifadeli düzenleme denemesi **reddedildi: Düzenlenen metin uyumluluk denetiminden geçmedi. — {"code": "BANNED_WORD", "severity": "error", "field": "hook", "message": "Yasaklı ifade: 'mucize'", "match": "Mucize"}**; talep beklemede kaldı.

Bekleyen onay sayısı: **4**

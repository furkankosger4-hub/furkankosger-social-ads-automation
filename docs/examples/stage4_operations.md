# Aşama 4 — Operasyon demosu (Kavrulmuş, DRY_RUN)

_Simüle saat: 06.12.2026 09:00 · LLM: `mock-llm` · tüm platform çağrıları simülatöre gider; DB değişiklikleri geri alındı._


## 1) Yorgunluk varyasyonu → insan onayı → reklam setine rotasyon

Onaylanan: `Reklam metni A · Acı Noktası`

```json
{
  "decision": "approve",
  "creative_id": "9ee6679f-d6e1-4637-883e-92b22be5461d",
  "creative_status": "approved",
  "edited": false,
  "human_override": false,
  "rotation": {
    "outcome": "simulated",
    "reason": "2 reklam setine eklendi",
    "rotated": [
      {
        "ad_set": "Kahve Tutkunları",
        "new_ad_id": "424442d5-6bbc-4261-ab98-8420d2f75d87",
        "parent_ad_id": "932cde8f-d2cb-492a-88c5-b15055277005",
        "parent_pause": "simulated"
      },
      {
        "ad_set": "Yeniden Hedefleme",
        "new_ad_id": "733fd5a0-51cd-4c3d-b136-39bc535154db",
        "parent_ad_id": "ccfee8bb-71bd-43d5-802d-3b586e4f100f",
        "parent_pause": "simulated"
      }
    ],
    "errors": []
  }
}
```

## 2) Yorum / DM sınıflandırma ve yönlendirme

| Kanal | Mesaj | Niyet (güven) | Hassas | Aksiyon | Gönderilen / taslak yanıt |
|---|---|---|---|---|---|
| instagram/comment | Bu kahve makinesinin fiyatı ne kadar, nereden alabilirim? | purchase_intent (0.9) | hayır | **reply** — Otomatik yanıt (purchase_intent) | Merhaba! İlgin için teşekkürler. İlk abonelik ayında %20 indirim (kod: ILKAY20). Detaylar ve sipariş için: https://kavrulmus.example/abonelik?utm_source=instagram&utm_medium=social&utm_campaign=community-replies&utm_content=comment-purchase-intent |
| facebook/comment | Rezalet! Siparişim kırık geldi, iade istiyorum yoksa avukata gideceğim. | complaint (0.9) | evet | **escalate** — anahtar kelime: iade | Yaşadığın sorun için üzgünüz. Detayları DM'den yazarsan ekibimiz hemen ilgilenecek. |
| instagram/dm | Hafta sonu da açık mısınız? | question (0.85) | hayır | **queue_reply** — Soru: taslak yanıt onay bekliyor | Güzel soru! Haftada bir kavrulan nitelikli kahve çekirdekleri, abonelikle iki günde kapında. |
| instagram/comment | Bedava takipçi kazan!! https://spam.example takip et | spam (0.9) | hayır | **hide** — Spam yorumu gizlendi | — |
| instagram/comment | Çok güzel olmuş, bayıldım 😍 | praise (0.9) | hayır | **reply** — Otomatik yanıt (praise) | Güzel sözlerin için çok teşekkürler! 💛 |
| instagram/dm | Numaram 0532 123 45 67, siparişimi kontrol eder misiniz? | support_request (0.9) | evet | **escalate** — kişisel veri: telefon | Hemen kontrol edelim; sipariş numaranı DM'den paylaşır mısın? |

## 3) Organik takvim → onay → zamanlanmış yayın

| Platform | Planlanan saat | Neden | Onaylayan | Sonuç |
|---|---|---|---|---|
| instagram | 06.12 12:30 | instagram için 06.12 12:30 — varsayılan saatler (yeterli geçmiş veri yok) | telegram:demo_onaylayici | `published` https://instagram.example/p/sim_post_instagram_3 |
| facebook | 06.12 13:00 | facebook için 06.12 13:00 — varsayılan saatler (yeterli geçmiş veri yok) | telegram:demo_onaylayici | `published` https://facebook.example/p/sim_post_facebook_1 |

Yayın özeti: yayınlanan 2, yeniden denenecek 0, başarısız 0. (DRY_RUN'da medya yer tutucudur; canlıda R2/S3 varlığı zorunlu.)

## 4) Onay botu (Telegram/Slack)

Kanallara duyurulan bekleyen talep: **5**

Örnek mesaj — düğmeler: ✅ Onayla · ✏️ Düzenle · ❌ Reddet

```
[DRY_RUN] Onay gerekiyor: Reklam metni B · Sosyal Kanıt

Format: Reklam metni · Platform: instagram, facebook
Hook: Müşterilerimiz ne diyor?
Başlık: Kullanıcılarımız anlatıyor
Metin: Kavrulmuş kullanıcılarının yorumlarına göz at. Haftada bir kavrulan nitelikli kahve çekirdekleri, abonelikle iki günde kapında. Deneyimleri okuyup kendin karar ver.
CTA: SHOP_NOW
Uyumluluk: ✅ geçti

⚠️ YORGUNLUK VARYASYONU: Onaylarsanız bu metin, ebeveyn kreatifin bulunduğu AKTİF reklam setlerine yeni reklam olarak eklenip yayına alınır ve yorgun reklam duraklatılır. Bütçe değişmez.

Risk: 🟡 medium · Tür: publish_creative
Son karar zamanı: 07.12.2026 08:00 (sessizlik onay sayılmaz)
Talep: 7b0d4d7a-de26-484d-90a8-af2fcf067159
```

Düzenle-onayla (Slack, `Yanıt onayı: instagram dm (question)`): Kaydedildi: executed

Yetkisiz kullanıcı düğmeye bastığında: _Bu işlem için yetkiniz yok._ (audit: `approval.unauthorized_attempt`)

## 5) Günlük rapor — 05.12.2026 — kanallara giden metin

_Günlük rapor dünün tam gününü kapsar; yukarıdaki bugünkü topluluk/organik olaylar yarınki rapora girer._

```
📊 REKLAM (dün, önceki güne göre)
Harcama: 1.805,76 TRY (+10%)
Dönüşüm: 24.7 (+6%) · Ciro: 7.410,00 TRY
ROAS: 4.1 (hedef 3.5) ✅
CPA: 73,11 TRY (hedef 180,00 TRY) ✅
CTR: %2.09 (hedef %1.8) ✅
Son 7 gün ROAS: 4.18 · CPA: 71,77 TRY

💰 BÜTÇE
Planlanan günlük: 2.108,16 TRY / tavan 2.500,00 TRY
Bu ay: 7.380,36 TRY / tavan 50.000,00 TRY · ay sonu projeksiyon 38.131,86 TRY

🏆 EN İYİ REKLAM SETLERİ
• Kahve Tutkunları: ROAS 4.4 · CPA 68,21 TRY · 984,96 TRY
• Yeniden Hedefleme: ROAS 3.75 · CPA 80,00 TRY · 820,80 TRY

🤖 OTOMATİK KURAL AKSİYONLARI
• scale_winners_20pct: 1

📱 ORGANİK
Yayınlanan: yok · Başarısız: 0 · Sırada: 0

💬 TOPLULUK
Toplam 0
Açık eskalasyon: 2 ⚠️

✋ ONAY BEKLEYEN: 4
• [medium] Reklam metni B · Sosyal Kanıt
• [medium] Reklam metni C · Aciliyet/Teklif
• [high] Yanıt onayı: facebook comment (complaint)
• [high] Yanıt onayı: instagram dm (support_request)

Aktif kural: 4
```

## Audit özeti (Aşama 4 aksiyonları)

| Aksiyon | Kayıt |
|---|---|
| `ad.pause` | 2 |
| `ad.rotate_in` | 2 |
| `approval.approve` | 7 |
| `approval.edit` | 1 |
| `approval.execute.launch_campaign` | 1 |
| `approval.execute.publish_creative` | 4 |
| `approval.execute.publish_organic_post` | 2 |
| `approval.execute.send_sensitive_reply` | 1 |
| `approval.requested` | 12 |
| `approval.unauthorized_attempt` | 1 |
| `community.escalate` | 2 |
| `community.hide` | 1 |
| `community.reply` | 3 |
| `community.reply_queued` | 3 |
| `notification.approval_sent` | 5 |
| `notification.escalation` | 2 |
| `notification.report` | 1 |
| `post.publish` | 2 |
| `report.daily` | 1 |

# Aşama 3 — DRY_RUN Medya Satın Alma Simülasyonu

Marka: **Kavrulmuş** (kurgusal) · Platform: `meta` (SimulatedAdPlatform) · DRY_RUN=True · LLM: `mock-llm` · Başlangıç: 2026-12-01 · 10 gün

> Hiçbir gerçek API çağrısı yapılmadı. Platform metrikleri simülatörün performans profillerinden (kazanan / kaybeden / yorgun) üretildi; kural motoru, hard-cap, onay kuyruğu ve audit gerçek kodla çalıştı.

## Ayarlar

- Hedef ROAS ≥ 3.5 · Hedef CPA ≤ 180 TRY
- Günlük tavan 2500 · Aylık tavan 50000 TRY · Otomatik artış ≤ %20/gün
- Zarar kes: harcama > 2× CPA ve 0 dönüşüm · ROAS 3 gün üst üste < hedef
- Ölçekle: ROAS > hedef ve frekans < 2.8 · Yorgunluk: CTR 7 günde −%25+ ve frekans > 3.2

## Kurulum

- 3 kreatif varyasyonu (A/B/C) üretildi, uyumluluk denetiminden geçti ve onaylandı (`dashboard:simulasyon`).
- Kampanya **Kış Abonelik Testi** platformda PAUSED kuruldu: {'campaign': ['sim_c_1'], 'ad_set': ['sim_as_2', 'sim_as_9', 'sim_as_16'], 'ad': ['sim_ad_3', 'sim_ad_5', 'sim_ad_7', 'sim_ad_10', 'sim_ad_12', 'sim_ad_14', 'sim_ad_17', 'sim_ad_19', 'sim_ad_21']}
- Yayına alma: `queued_for_approval` → onaylandı → kampanya `active`

Örnek UTM'li hedef URL:

`https://kavrulmus.example/abonelik?utm_source=facebook&utm_medium=paid_social&utm_campaign=kis-abonelik-testi-8dfa56c5&utm_term=kahve-tutkunlari&utm_content=a-pain-point-def5e55e`

## Günlük seyir

| Gün | Hesap harcaması | Reklam seti | Harcama | ROAS | CTR % | Frekans | Sonraki sabah durum / bütçe |
|---|---|---|---|---|---|---|---|
| 2026-12-01 | 1425.00 | Geniş Kitle | 475.00 | 0.00 | 0.80 | 1.30 | `paused` / 500.00 |
|  |  | Kahve Tutkunları | 475.00 | 4.40 | 2.20 | 1.40 | `active` / 600.00 |
|  |  | Yeniden Hedefleme | 475.00 | 5.73 | 3.00 | 2.40 | `active` / 600.00 |
| 2026-12-02 | 1140.00 | Geniş Kitle | — | — | — | — | `paused` / 500.00 |
|  |  | Kahve Tutkunları | 570.00 | 4.40 | 2.20 | 1.45 | `active` / 720.00 |
|  |  | Yeniden Hedefleme | 570.00 | 5.14 | 2.69 | 2.75 | `active` / 720.00 |
| 2026-12-03 | 1368.00 | Geniş Kitle | — | — | — | — | `paused` / 500.00 |
|  |  | Kahve Tutkunları | 684.00 | 4.39 | 2.19 | 1.50 | `active` / 864.00 |
|  |  | Yeniden Hedefleme | 684.00 | 4.64 | 2.43 | 3.10 | `active` / 864.00 |
| 2026-12-04 | 1641.60 | Geniş Kitle | — | — | — | — | `paused` / 500.00 |
|  |  | Kahve Tutkunları | 820.80 | 4.39 | 2.19 | 1.55 | `active` / 1036.80 |
|  |  | Yeniden Hedefleme | 820.80 | 4.17 | 2.18 | 3.45 | `active` / 864.00 |
| 2026-12-05 | 1805.76 | Geniş Kitle | — | — | — | — | `paused` / 500.00 |
|  |  | Kahve Tutkunları | 984.96 | 4.40 | 2.20 | 1.60 | `active` / 1244.16 |
|  |  | Yeniden Hedefleme | 820.80 | 3.75 | 1.96 | 3.80 | `active` / 864.00 |
| 2026-12-06 | 2002.75 | Geniş Kitle | — | — | — | — | `paused` / 500.00 |
|  |  | Kahve Tutkunları | 1181.95 | 4.40 | 2.20 | 1.65 | `active` / 1492.99 |
|  |  | Yeniden Hedefleme | 820.80 | 3.38 | 1.77 | 4.15 | `active` / 864.00 |
| 2026-12-07 | 2239.14 | Geniş Kitle | — | — | — | — | `paused` / 500.00 |
|  |  | Kahve Tutkunları | 1418.34 | 4.40 | 2.20 | 1.70 | `active` / 1492.99 |
|  |  | Yeniden Hedefleme | 820.80 | 3.03 | 1.59 | 4.50 | `active` / 864.00 |
| 2026-12-08 | 2239.14 | Geniş Kitle | — | — | — | — | `paused` / 500.00 |
|  |  | Kahve Tutkunları | 1418.34 | 4.40 | 2.20 | 1.75 | `active` / 1791.58 |
|  |  | Yeniden Hedefleme | 820.80 | 2.74 | 1.43 | 4.85 | `paused` / 864.00 |
| 2026-12-09 | 1702.00 | Geniş Kitle | — | — | — | — | `paused` / 500.00 |
|  |  | Kahve Tutkunları | 1702.00 | 4.40 | 2.20 | 1.80 | `active` / 2149.89 |
|  |  | Yeniden Hedefleme | — | — | — | — | `paused` / 864.00 |
| 2026-12-10 | 2042.40 | Geniş Kitle | — | — | — | — | `paused` / 500.00 |
|  |  | Kahve Tutkunları | 2042.40 | 4.39 | 2.20 | 1.85 | `active` / 2149.89 |
|  |  | Yeniden Hedefleme | — | — | — | — | `paused` / 864.00 |

## Ajan kararları (sabah optimizer çalışmaları)

| Veri günü (ertesi sabah değerlendirildi) | Kural | Varlık | Sonuç | Gerekçe |
|---|---|---|---|---|
| 2026-12-01 | `kill_switch_no_conversion` | Geniş Kitle | **simulated** | [kill_switch_no_conversion] Zarar Kes: Reklam setinin toplam harcaması hedef CPA'nın 2 katını aştı ve hiç dönüşüm yok -> reklam setini duraklat. |
| 2026-12-01 | `scale_winners_20pct` | Kahve Tutkunları | **simulated** | [scale_winners_20pct] Ölçeklendir: Son 3 günde ROAS hedefin üzerinde ve frekans 2.8'in altında -> günlük bütçeyi en fazla %20 artır. Hard-cap'i aşacak artışlar engellenir; %20 üzeri artışlar onay kuyruğuna düşer. |
| 2026-12-01 | `scale_winners_20pct` | Yeniden Hedefleme | **simulated** | [scale_winners_20pct] Ölçeklendir: Son 3 günde ROAS hedefin üzerinde ve frekans 2.8'in altında -> günlük bütçeyi en fazla %20 artır. Hard-cap'i aşacak artışlar engellenir; %20 üzeri artışlar onay kuyruğuna düşer. |
| 2026-12-02 | `scale_winners_20pct` | Kahve Tutkunları | **simulated** | [scale_winners_20pct] Ölçeklendir: Son 3 günde ROAS hedefin üzerinde ve frekans 2.8'in altında -> günlük bütçeyi en fazla %20 artır. Hard-cap'i aşacak artışlar engellenir; %20 üzeri artışlar onay kuyruğuna düşer. |
| 2026-12-02 | `scale_winners_20pct` | Yeniden Hedefleme | **simulated** | [scale_winners_20pct] Ölçeklendir: Son 3 günde ROAS hedefin üzerinde ve frekans 2.8'in altında -> günlük bütçeyi en fazla %20 artır. Hard-cap'i aşacak artışlar engellenir; %20 üzeri artışlar onay kuyruğuna düşer. |
| 2026-12-03 | `scale_winners_20pct` | Kahve Tutkunları | **simulated** | [scale_winners_20pct] Ölçeklendir: Son 3 günde ROAS hedefin üzerinde ve frekans 2.8'in altında -> günlük bütçeyi en fazla %20 artır. Hard-cap'i aşacak artışlar engellenir; %20 üzeri artışlar onay kuyruğuna düşer. |
| 2026-12-03 | `scale_winners_20pct` | Yeniden Hedefleme | **simulated** | [scale_winners_20pct] Ölçeklendir: Son 3 günde ROAS hedefin üzerinde ve frekans 2.8'in altında -> günlük bütçeyi en fazla %20 artır. Hard-cap'i aşacak artışlar engellenir; %20 üzeri artışlar onay kuyruğuna düşer. |
| 2026-12-04 | `scale_winners_20pct` | Kahve Tutkunları | **simulated** | [scale_winners_20pct] Ölçeklendir: Son 3 günde ROAS hedefin üzerinde ve frekans 2.8'in altında -> günlük bütçeyi en fazla %20 artır. Hard-cap'i aşacak artışlar engellenir; %20 üzeri artışlar onay kuyruğuna düşer. |
| 2026-12-05 | `scale_winners_20pct` | Kahve Tutkunları | **simulated** | [scale_winners_20pct] Ölçeklendir: Son 3 günde ROAS hedefin üzerinde ve frekans 2.8'in altında -> günlük bütçeyi en fazla %20 artır. Hard-cap'i aşacak artışlar engellenir; %20 üzeri artışlar onay kuyruğuna düşer. |
| 2026-12-05 | `ad_fatigue_refresh` | Yeniden Hedefleme · A-pain_point | **queued_for_approval** | 3 yeni varyasyon üretildi; 3 tanesi onay kuyruğunda (yayına alma ayrıca onay gerektirir). |
| 2026-12-05 | `ad_fatigue_refresh` | Yeniden Hedefleme · B-social_proof | **skipped** | Bu reklam seti için zaten 3 yeni varyasyon onay/yayın bekliyor. |
| 2026-12-05 | `ad_fatigue_refresh` | Yeniden Hedefleme · C-urgency_offer | **skipped** | Bu reklam seti için zaten 3 yeni varyasyon onay/yayın bekliyor. |
| 2026-12-06 | `scale_winners_20pct` | Kahve Tutkunları | **simulated** | [scale_winners_20pct] Ölçeklendir: Son 3 günde ROAS hedefin üzerinde ve frekans 2.8'in altında -> günlük bütçeyi en fazla %20 artır. Hard-cap'i aşacak artışlar engellenir; %20 üzeri artışlar onay kuyruğuna düşer. |
| 2026-12-07 | `scale_winners_20pct` | Kahve Tutkunları | **blocked** | Öngörülen günlük bütçe 2655.58 > günlük tavan 2500 |
| 2026-12-08 | `kill_switch_low_roas_3d` | Yeniden Hedefleme | **simulated** | [kill_switch_low_roas_3d] Zarar Kes: ROAS son 3 günün her birinde hedef ROAS'ın altında kaldı -> reklam setini duraklat. Gürültüye karşı son 3 günde en az 1x hedef CPA kadar harcama şartı aranır. |
| 2026-12-08 | `scale_winners_20pct` | Kahve Tutkunları | **simulated** | [scale_winners_20pct] Ölçeklendir: Son 3 günde ROAS hedefin üzerinde ve frekans 2.8'in altında -> günlük bütçeyi en fazla %20 artır. Hard-cap'i aşacak artışlar engellenir; %20 üzeri artışlar onay kuyruğuna düşer. |
| 2026-12-09 | `scale_winners_20pct` | Kahve Tutkunları | **simulated** | [scale_winners_20pct] Ölçeklendir: Son 3 günde ROAS hedefin üzerinde ve frekans 2.8'in altında -> günlük bütçeyi en fazla %20 artır. Hard-cap'i aşacak artışlar engellenir; %20 üzeri artışlar onay kuyruğuna düşer. |
| 2026-12-10 | `scale_winners_20pct` | Kahve Tutkunları | **blocked** | Öngörülen günlük bütçe 2579.86 > günlük tavan 2500 |

## Bekleyen onaylar (insan kararı gerekiyor)

- **Reklam metni A · Acı Noktası** · `publish_creative` · risk `medium`
- **Reklam metni B · Sosyal Kanıt** · `publish_creative` · risk `medium`
- **Reklam metni C · Aciliyet/Teklif** · `publish_creative` · risk `medium`

## Örnek audit kaydı (`rule.triggered`)

```json
{
  "action": "rule.triggered",
  "outcome": "simulated",
  "dry_run": true,
  "entity_type": "ad_set",
  "decision": {
    "at": "2026-12-02T05:00:00.000000Z",
    "rule": "kill_switch_no_conversion",
    "action": {
      "type": "pause"
    },
    "inputs": {
      "matched": true,
      "conditions": [
        {
          "op": ">",
          "metric": "spend",
          "window": {
            "days": null,
            "type": "lifetime"
          },
          "matched": true,
          "observed": "475.0000",
          "threshold": "360.0000"
        },
        {
          "op": "==",
          "metric": "conversions",
          "window": {
            "days": null,
            "type": "lifetime"
          },
          "matched": true,
          "observed": "0.0000",
          "threshold": "0.0000"
        }
      ]
    },
    "reason": "Kural 'kill_switch_no_conversion' koşulları sağlandı → pause: [kill_switch_no_conversion] Zarar Kes: Reklam setinin toplam harcaması hedef CPA'nın 2 katını aştı ve hiç dönüşüm yok -> reklam setini duraklat."
  }
}
```

## M1 — Haftalık strateji raporu (simülasyon verisiyle)

_Dönem 2026-12-04 – 2026-12-10 · model `mock-llm`_

Dönem harcaması 13672.79 TRY, ROAS 4.1017, CPA 73.14. En yüksek ROAS'lı açı: pain_point. Bu rapor deterministik mock LLM ile üretildi; öneriler şablondur.

| Açı | Harcama | ROAS | CTR % | CPA |
|---|---|---|---|---|
| social_proof | 4557.59 | 4.1017 | 2.0595 | 73.1555 |
| urgency_offer | 4557.59 | 3.0763 | 1.5482 | 97.5303 |
| pain_point | 4557.59 | 5.1272 | 2.5786 | 58.4981 |

Hook önerileri:

- `pain_point` Marketteki kahvenin bayat ve aromasız olması canını mı sıkıyor? — _ROAS 5.1272, harcama 4557.59_
- `social_proof` Müşterilerimiz ne diyor? — _ROAS 4.1017, harcama 4557.59_
- `urgency_offer` Bu fırsat hafta sonu bitiyor — _ROAS 3.0763, harcama 4557.59_
- `pain_point` “Marketteki kahvenin bayat ve aromasız olması” sorununa pratik çözüm — _hipotez (veri yok)_
- `pain_point` “Her ay kahve bitince sipariş vermeyi unutmak” sorununa pratik çözüm — _hipotez (veri yok)_

Gelecek hafta brief'leri:

- Marketteki kahvenin bayat ve aromasız olması için pratik çözüm · odak `pain_point` · teklif `ilkay20`

Veri boşlukları:

- Rakip listesi yok (competitors.yaml); rakip içgörüsü üretilmedi.

## Audit özeti

| Aksiyon | Kayıt |
|---|---|
| `ad_set.budget_increase` | 13 |
| `ad_set.pause` | 2 |
| `approval.approve` | 4 |
| `approval.execute.launch_campaign` | 1 |
| `approval.execute.publish_creative` | 3 |
| `approval.requested` | 7 |
| `campaign.activate` | 1 |
| `campaign.push_paused` | 1 |
| `creative.generated` | 6 |
| `metrics.sync` | 10 |
| `optimizer.run` | 10 |
| `rule.triggered` | 18 |
| `strategy.weekly_report` | 1 |

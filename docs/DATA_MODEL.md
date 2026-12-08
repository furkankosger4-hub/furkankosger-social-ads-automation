# Veri Modeli

Kaynak: `backend/app/db/models.py`, migration: `backend/migrations/versions/0001_initial_schema.py`.
İstenen 7 ana tabloya ek olarak modüllerin çalışabilmesi için 4 destek tablosu vardır.

## ER diyagramı

```mermaid
erDiagram
    strategy_reports ||--o{ campaigns : "ilham verir"
    strategy_reports ||--o{ creatives : "ilham verir"
    campaigns ||--o{ ad_sets : içerir
    ad_sets ||--o{ ads : içerir
    creatives ||--o{ ads : "kullanılır"
    campaigns ||--o{ creatives : "sahip"
    creatives ||--o{ creatives : "varyasyon (parent)"
    creatives ||--o{ content_calendar : "organik gönderi"
    approval_queue ||--o{ content_calendar : onaylar
    approval_queue ||--o{ social_interactions : onaylar
    approval_queue ||--o{ audit_logs : "ilişkili karar"
    optimization_rules ||--o{ audit_logs : "tetikleyen kural"
    content_calendar ||--o{ social_interactions : "yorum alır"
    campaigns ||--o{ metrics_daily : ""
    ad_sets ||--o{ metrics_daily : ""
    ads ||--o{ metrics_daily : ""
    content_calendar ||--o{ metrics_daily : "organik"

    campaigns {
        uuid id PK
        string platform "meta|tiktok|google"
        string external_id "UQ(platform)"
        string objective
        string status "draft..deleted"
        numeric daily_budget "≥0, lifetime ile birlikte olamaz"
        jsonb utm_params
    }
    ad_sets {
        uuid id PK
        uuid campaign_id FK
        numeric daily_budget
        jsonb targeting
        timestamptz last_budget_change_at "cooldown"
    }
    ads {
        uuid id PK
        uuid ad_set_id FK
        uuid creative_id FK
        string destination_url
        jsonb utm_params
        string review_status
    }
    creatives {
        uuid id PK
        string creative_type
        string angle "pain_point|social_proof|urgency_offer.."
        uuid variant_group "UQ(variant_label)"
        text headline_primary_text_cta
        jsonb content "sahne/slayt"
        jsonb media_prompts
        jsonb assets
        string compliance_status
        string status
    }
    content_calendar {
        uuid id PK
        string platform
        string post_format
        timestamptz scheduled_at
        string status
        string external_post_id
        string idempotency_key UK
    }
    optimization_rules {
        uuid id PK
        string name UK
        string rule_type
        jsonb conditions "DSL"
        jsonb action "type zorunlu"
        bool requires_approval
        int cooldown_hours
    }
    approval_queue {
        uuid id PK
        string action_type
        string status
        string risk_level
        jsonb payload
        jsonb edited_payload
        jsonb rationale
        timestamptz expires_at
        string idempotency_key UK
    }
    audit_logs {
        bigint id PK "GENERATED ALWAYS"
        timestamptz occurred_at
        string actor_type
        string action
        string outcome
        bool dry_run
        jsonb decision "reason zorunlu"
    }
    metrics_daily {
        bigint id PK
        date metric_date
        string entity_level
        string external_id
        numeric spend
        bigint impressions_clicks
        numeric conversions_value
        numeric ctr_cpm_cpc_cpa_roas "GENERATED"
    }
    social_interactions {
        uuid id PK
        string channel "comment|dm|mention"
        string intent
        numeric intent_confidence
        string status
    }
    strategy_reports {
        uuid id PK
        string report_type
        jsonb content_themes_hooks_offers
    }
```

## Tablolar

### `campaigns`, `ad_sets`, `ads`
Platform hiyerarşisinin yerel kopyası. `status` sistemin istediği durumu, `effective_status`
platformun bildirdiği ham durumu tutar (ör. Meta `WITH_ISSUES`, `IN_PROCESS`).

Kısıtlar:
- `daily_budget` ve `lifetime_budget` ≥ 0 ve **ikisi birden dolu olamaz**.
- `draft` / `pending_approval` dışındaki bir durumda `external_id` zorunludur (platforma gönderilmemiş bir varlık "aktif" görünemez).
- `(platform, external_id)` benzersiz — senkronizasyon upsert anahtarı.
- `ad_sets.last_budget_change_at` → ölçeklendirme cooldown'u.

### `creatives`
Tüm üretilen içerik: reklam metni, Reels/TikTok senaryosu, carousel, statik görsel brief'i, metin gönderisi.
- `variant_group` + `variant_label` benzersiz: bir kampanyanın A/B/C varyasyonları aynı grupta.
- `angle`: psikolojik açı (Acı Noktası / Sosyal Kanıt / Aciliyet-Teklif …).
- `content` (JSONB): format bazlı yapı — ör. senaryo `{"scenes":[{"t":"0-3s","visual":"…","voiceover":"…","on_screen_text":"…"}]}`, carousel `{"slides":[…]}`.
- `media_prompts`: Flux/HeyGen/ElevenLabs için hazır prompt'lar; `assets`: depolanan dosyalar.
- **Kısıt:** `compliance_status = 'passed'` olmadan `approved` veya `live` olamaz (veritabanı seviyesinde).
- `parent_creative_id`: kreatif yorgunluğu sonrası türetilen varyasyonun kaynağı.

### `content_calendar`
Organik gönderi kuyruğu. Yayın işçisi `status='scheduled' AND scheduled_at <= now()` satırlarını
`ix_content_calendar_due` indeksiyle çeker.
- `idempotency_key` benzersiz — görev tekrar çalışsa da çift paylaşım yok.
- `published` durumunda `published_at` ve `external_post_id` zorunlu.
- `schedule_reason`: neden bu saatin seçildiği (en yüksek etkileşim saati analizi).

### `optimization_rules`
Kural motorunun veriyle tanımlanan kuralları. Koşul DSL'i `app/db/default_rules.py` içinde
belgelenmiştir; eşikler `ref` ile `.env` KPI ayarlarına bağlanır (hedef CPA değişince kural
yeniden yazılmaz). Migration 4 varsayılan kural ekler:

| Kural | Tür | Sıklık | Koşul | Aksiyon |
|---|---|---|---|---|
| `kill_switch_no_conversion` | kill_switch | saatlik | toplam harcama > 2× hedef CPA **ve** dönüşüm = 0 | reklam setini duraklat |
| `kill_switch_low_roas_3d` | kill_switch | günlük | son 3 günün her birinde ROAS < hedef **ve** 3 günde harcama ≥ 1× CPA | duraklat |
| `scale_winners_20pct` | scaling | günlük | 3 gün ROAS > hedef, frekans < 2.8, ≥ 3 dönüşüm | bütçe +%20 (hard-cap'e tabi) |
| `ad_fatigue_refresh` | ad_fatigue | günlük | CTR 7 günde ≤ −%25 **ve** frekans > 3.2 | 3 yeni kreatif varyasyonu üret |

### `approval_queue`
İnsan onayı bekleyen aksiyonlar. `payload` yürütülecek işlemin tam tanımıdır; "Düzenle"
seçilirse `edited_payload` doldurulur ve o yürütülür.
- `pending`/`expired` dışındaki her durumda `decided_by` + `decided_at` zorunlu.
- `edited` durumunda `edited_payload` zorunlu.
- `notification_refs`: Telegram/Slack mesaj kimlikleri (karar sonrası mesajı güncellemek için).
- `estimated_daily_spend_delta`: onaylayıcıya bütçe etkisini göstermek için.
- Kısmi indeks `ix_approval_queue_pending` — dashboard'un bekleyen onaylar sayacı.

### `audit_logs` — değiştirilemez karar defteri
Her ajan kararı (yürütülen, atlanan, engellenen, simüle edilen) buraya yazılır.
`decision` örneği:

```json
{
  "reason": "Harcama 2× hedef CPA'yı aştı ve dönüşüm yok",
  "rule": "kill_switch_no_conversion",
  "inputs": {"spend_lifetime": 412.50, "conversions_lifetime": 0, "window": "2026-12-01..2026-12-08"},
  "thresholds": {"target_cpa": 180, "multiplier": 2, "limit": 360},
  "action": {"type": "pause", "from_status": "active"}
}
```

- `decision.reason` zorunlu (CHECK).
- UPDATE / DELETE / TRUNCATE trigger ile engellenir; `id` `GENERATED ALWAYS` (elle verilemez).
- `correlation_id` aynı döngüdeki tüm kararları gruplar.

### `metrics_daily`
Platform + varlık + gün başına bir satır. Bugünün satırı saatlik senkronizasyonda
`ON CONFLICT … DO UPDATE` ile güncellenir (testle doğrulandı).
- Ham metrikler saklanır; **CTR, CPM, CPC, CPA, ROAS, etkileşim oranı** PostgreSQL `GENERATED` kolonlarıdır — sıfıra bölmede `NULL` döner, uygulama kodunda hesap hatası riski yoktur.
- `frequency` platformdan alındığı gibi saklanır (günlük impressions/reach oranı kümülatif frekansı yansıtmaz).
- `entity_level='account'` satırları hard-cap hesaplarında kullanılır.

### Destek tabloları
- **`social_interactions`** — yorum/DM gelen kutusu; niyet, güven skoru (0–1), duygu (−1..1), hassasiyet bayrağı, yanıt ve eskalasyon bilgisi. `(platform, channel, external_id)` benzersiz (webhook tekrarına karşı).
- **`strategy_reports`** — M1 haftalık strateji çıktısı (temalar, kancalar, teklif açıları, kitle hipotezleri, rakip içgörüleri, kaynaklar) ve rapor arşivi.

## Tasarım kararları

- **Enum'lar VARCHAR + CHECK** (native PG ENUM değil): yeni değer eklemek `ALTER TYPE` gerektirmez.
- **UUID PK** iş varlıkları için (dış sistemlere sızdırılabilir, tahmin edilemez); **BIGINT identity** yüksek hacimli `audit_logs` ve `metrics_daily` için.
- **Tüm zamanlar `timestamptz`**; gün bazlı alanlar (`metric_date`) Europe/Istanbul gününe göredir.
- Kısıt adları tutarlı adlandırma kuralıyla üretilir (`ck_<tablo>_<ad>`), hata mesajlarından hangi kuralın ihlal edildiği okunabilir.

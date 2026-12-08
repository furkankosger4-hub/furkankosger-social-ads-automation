"""Varsayılan optimizasyon kuralları (şema v1, migration 0001 tarafından eklenir).

Bu dosya migration'ın parçası olarak DONDURULMUŞTUR: kural değişiklikleri yeni bir
migration ile veya dashboard üzerinden yapılmalıdır, bu liste değiştirilmemelidir.

Koşul DSL'i (Aşama 3'te değerlendirici yazılacak):

    {"all": [<koşul>, ...]}  veya  {"any": [<koşul>, ...]}   (iç içe kullanılabilir)

    <koşul> = {
        "metric": "spend" | "conversions" | "roas" | "cpa" | "ctr_pct" | "frequency" | ...,
        "window": {"type": "lifetime"}                         # varlık başlangıcından beri toplam
                | {"type": "today"}                            # bugün (Europe/Istanbul)
                | {"type": "last_n_days", "days": N}           # son N tam gün, toplu
                | {"type": "each_of_last_n_days", "days": N}   # son N günün HER biri ayrı ayrı
                | {"type": "trend", "days": N},                # son N günde ilk yarı -> son yarı % değişim
        "op": ">" | ">=" | "<" | "<=" | "==" | "pct_change_lte" | "pct_change_gte",
        "value": <sayı> | {"ref": "<Settings alanı>", "multiplier": <sayı>}
    }

Sayısal alanlar ayara bağlanabilir: ``days_ref`` (window.days yerine),
``multiplier_ref`` (value.multiplier yerine), ``pct_ref`` (action.pct yerine).

Aksiyon tipleri: pause | increase_budget | decrease_budget | generate_creative_variations | notify

Eşik değerleri ``ref`` ile .env'deki KPI ayarlarına bağlanır; böylece hedef CPA/ROAS
değiştiğinde kuralların yeniden yazılması gerekmez.
"""

from __future__ import annotations

from typing import Any

DEFAULT_RULES: list[dict[str, Any]] = [
    {
        "name": "kill_switch_no_conversion",
        "description": (
            "Zarar Kes: Reklam setinin toplam harcaması hedef CPA'nın 2 katını aştı ve "
            "hiç dönüşüm yok -> reklam setini duraklat."
        ),
        "rule_type": "kill_switch",
        "entity_level": "ad_set",
        "platform": None,
        "conditions": {
            "all": [
                {
                    "metric": "spend",
                    "window": {"type": "lifetime"},
                    "op": ">",
                    "value": {"ref": "target_cpa", "multiplier_ref": "kill_switch_cpa_multiplier"},
                },
                {"metric": "conversions", "window": {"type": "lifetime"}, "op": "==", "value": 0},
            ]
        },
        "action": {"type": "pause"},
        "frequency": "hourly",
        "priority": 10,
        "cooldown_hours": 0,
        "requires_approval": False,
        "is_active": True,
    },
    {
        "name": "kill_switch_low_roas_3d",
        "description": (
            "Zarar Kes: ROAS son 3 günün her birinde hedef ROAS'ın altında kaldı -> "
            "reklam setini duraklat. Gürültüye karşı son 3 günde en az 1x hedef CPA kadar "
            "harcama şartı aranır."
        ),
        "rule_type": "kill_switch",
        "entity_level": "ad_set",
        "platform": None,
        "conditions": {
            "all": [
                {
                    "metric": "roas",
                    "window": {"type": "each_of_last_n_days", "days_ref": "kill_switch_roas_consecutive_days"},
                    "op": "<",
                    "value": {"ref": "target_roas", "multiplier": 1},
                },
                {
                    "metric": "spend",
                    "window": {"type": "last_n_days", "days_ref": "kill_switch_roas_consecutive_days"},
                    "op": ">=",
                    "value": {"ref": "target_cpa", "multiplier": 1},
                },
            ]
        },
        "action": {"type": "pause"},
        "frequency": "daily",
        "priority": 20,
        "cooldown_hours": 24,
        "requires_approval": False,
        "is_active": True,
    },
    {
        "name": "scale_winners_20pct",
        "description": (
            "Ölçeklendir: Son 3 günde ROAS hedefin üzerinde ve frekans 2.8'in altında -> "
            "günlük bütçeyi en fazla %20 artır. Hard-cap'i aşacak artışlar engellenir; "
            "%20 üzeri artışlar onay kuyruğuna düşer."
        ),
        "rule_type": "scaling",
        "entity_level": "ad_set",
        "platform": None,
        "conditions": {
            "all": [
                {
                    "metric": "roas",
                    "window": {"type": "last_n_days", "days": 3},
                    "op": ">",
                    "value": {"ref": "target_roas", "multiplier": 1},
                },
                {
                    "metric": "frequency",
                    "window": {"type": "last_n_days", "days": 3},
                    "op": "<",
                    "value": {"ref": "scaling_max_frequency", "multiplier": 1},
                },
                {
                    "metric": "conversions",
                    "window": {"type": "last_n_days", "days": 3},
                    "op": ">=",
                    "value": 3,
                },
            ]
        },
        "action": {"type": "increase_budget", "pct_ref": "max_auto_budget_increase_pct"},
        "frequency": "daily",
        "priority": 50,
        "cooldown_hours": 24,
        "requires_approval": False,
        "is_active": True,
    },
    {
        "name": "ad_fatigue_refresh",
        "description": (
            "Kreatif Yorgunluğu: CTR son 7 günde %25+ düştü ve frekans 3.2'yi geçti -> "
            "yeni kreatif varyasyonları üret (yayına alma ayrıca onay gerektirir)."
        ),
        "rule_type": "ad_fatigue",
        "entity_level": "ad",
        "platform": None,
        "conditions": {
            "all": [
                {
                    "metric": "ctr_pct",
                    "window": {"type": "trend", "days_ref": "fatigue_lookback_days"},
                    "op": "pct_change_lte",
                    "value": {"ref": "fatigue_ctr_drop_pct", "multiplier": -1},
                },
                {
                    "metric": "frequency",
                    "window": {"type": "last_n_days", "days": 1},
                    "op": ">",
                    "value": {"ref": "fatigue_min_frequency", "multiplier": 1},
                },
            ]
        },
        "action": {"type": "generate_creative_variations", "count": 3},
        "frequency": "daily",
        "priority": 60,
        "cooldown_hours": 72,
        "requires_approval": False,
        "is_active": True,
    },
]

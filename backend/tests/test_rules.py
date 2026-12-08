"""Kural DSL değerlendiricisi (DB gerekmez)."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest

from app.agents.media_buyer.rules import DayRow, RuleDefinitionError, RuleEvaluator, compute, validate_rule
from app.core.config import Settings
from app.db.default_rules import DEFAULT_RULES

TODAY = date(2026, 12, 10)
S = Settings(_env_file=None)
EV = RuleEvaluator(S)


def row(days_ago: int, **kw: Any) -> DayRow:
    base: dict[str, Any] = dict(spend=Decimal("100"), impressions=10000, clicks=200, conversions=Decimal("2"),
                                conversion_value=Decimal("400"), reach=8000, frequency=Decimal("1.25"))
    base.update({k: Decimal(str(v)) if k in ("spend", "conversions", "conversion_value", "frequency") else v
                 for k, v in kw.items()})
    return DayRow(TODAY - timedelta(days=days_ago), **base)


def rule(name: str) -> dict[str, Any]:
    return next(r for r in DEFAULT_RULES if r["name"] == name)


def test_compute_ratios_and_weighted_frequency() -> None:
    rows = [row(1, impressions=1000, frequency=2), row(2, impressions=3000, frequency=4)]
    assert compute("roas", rows) == Decimal("4")
    assert compute("ctr_pct", rows) == Decimal("10")  # 400 tık / 4000 gösterim
    assert compute("frequency", rows) == Decimal("3.5")
    assert compute("cpa", [row(1, conversions=0)]) is None
    assert compute("roas", []) is None


def test_kill_switch_no_conversion() -> None:
    cond = rule("kill_switch_no_conversion")["conditions"]
    assert EV.evaluate(cond, [row(0, spend=361, conversions=0, conversion_value=0)], TODAY).matched
    assert not EV.evaluate(cond, [row(0, spend=359, conversions=0, conversion_value=0)], TODAY).matched
    assert not EV.evaluate(cond, [row(0, spend=900, conversions=1)], TODAY).matched
    ev = EV.evaluate(cond, [row(0, spend=361, conversions=0, conversion_value=0)], TODAY)
    assert ev.conditions[0].threshold == Decimal("360")  # target_cpa × kill_switch_cpa_multiplier


def test_low_roas_requires_every_day_and_minimum_spend() -> None:
    cond = rule("kill_switch_low_roas_3d")["conditions"]
    low = [row(d, conversion_value=200) for d in (1, 2, 3)]  # ROAS 2 < 3.5
    assert EV.evaluate(cond, low, TODAY).matched
    one_good = [row(1, conversion_value=500), row(2, conversion_value=200), row(3, conversion_value=200)]
    assert not EV.evaluate(cond, one_good, TODAY).matched
    missing_day = [row(1, conversion_value=200), row(2, conversion_value=200)]
    res = EV.evaluate(cond, missing_day, TODAY)
    assert not res.matched and "verisi yok" in (res.conditions[0].note or "")
    tiny = [row(d, spend=10, conversion_value=5) for d in (1, 2, 3)]  # gürültü: toplam 30 < 180
    assert not EV.evaluate(cond, tiny, TODAY).matched
    # Bugünün kısmi verisi "son N tam gün" penceresine girmez.
    assert not EV.evaluate(cond, [row(0, conversion_value=1), *low[:2]], TODAY).matched


def test_scaling_conditions() -> None:
    cond = rule("scale_winners_20pct")["conditions"]
    good = [row(d, conversion_value=500) for d in (1, 2, 3)]  # ROAS 5, freq 1.25, 6 dönüşüm
    assert EV.evaluate(cond, good, TODAY).matched
    assert not EV.evaluate(cond, [row(d, conversion_value=500, frequency=3) for d in (1, 2, 3)], TODAY).matched
    assert not EV.evaluate(cond, [row(1, conversion_value=500, conversions=2)], TODAY).matched  # 2 < 3 dönüşüm
    assert EV.resolve_pct(rule("scale_winners_20pct")["action"]) == Decimal("20")


def test_fatigue_trend() -> None:
    cond = rule("ad_fatigue_refresh")["conditions"]
    # 7 günlük pencere: ilk 3 gün CTR %2, son 3 gün %1.4 (−%30), dün frekans 3.5
    rows = [row(d, clicks=200) for d in (7, 6, 5)] + [row(4, clicks=170)] + \
           [row(d, clicks=140, frequency=3.5) for d in (3, 2, 1)]
    res = EV.evaluate(cond, rows, TODAY)
    assert res.matched and res.conditions[0].observed == Decimal("-30")
    assert not EV.evaluate(cond, rows[3:], TODAY).matched  # ilk yarıda veri yok -> yetersiz
    mild = [row(d, clicks=200) for d in (7, 6, 5)] + [row(d, clicks=180, frequency=3.5) for d in (3, 2, 1)]
    assert not EV.evaluate(cond, mild, TODAY).matched  # −%10


def test_any_and_nested() -> None:
    cond = {"any": [{"metric": "spend", "window": {"type": "today"}, "op": ">", "value": 1000},
                    {"all": [{"metric": "roas", "window": {"type": "lifetime"}, "op": ">=", "value": 4}]}]}
    res = EV.evaluate(cond, [row(0)], TODAY)
    assert res.matched and len(res.conditions) == 2


@pytest.mark.parametrize("bad", [
    {"metric": "nope", "window": {"type": "today"}, "op": ">", "value": 1},
    {"metric": "spend", "window": {"type": "weird"}, "op": ">", "value": 1},
    {"metric": "spend", "window": {"type": "today"}, "op": "pct_change_lte", "value": 1},
    {"metric": "spend", "window": {"type": "trend", "days": 4}, "op": ">", "value": 1},
    {"metric": "spend", "window": {"type": "last_n_days", "days": 0}, "op": ">", "value": 1},
    {"metric": "spend", "window": {"type": "today"}, "op": ">", "value": {"ref": "secret_key"}},
    {"metric": "spend", "window": {"type": "today"}, "op": ">", "value": {"ref": "does_not_exist"}},
])
def test_invalid_definitions_rejected(bad: dict[str, Any]) -> None:
    with pytest.raises(RuleDefinitionError):
        validate_rule(S, bad, {"type": "pause"})


def test_default_rules_are_valid_and_bad_action_rejected() -> None:
    for r in DEFAULT_RULES:
        validate_rule(S, r["conditions"], r["action"])
    with pytest.raises(RuleDefinitionError):
        validate_rule(S, rule("scale_winners_20pct")["conditions"], {"type": "delete_account"})
    with pytest.raises(RuleDefinitionError):
        validate_rule(S, rule("scale_winners_20pct")["conditions"], {"type": "increase_budget", "pct": 150})

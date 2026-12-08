"""Optimizasyon kuralı DSL değerlendiricisi (DSL tanımı: app/db/default_rules.py).

Metrik tanımları (pencere içindeki günlük satırlar toplanarak):
    spend, impressions, clicks, conversions, conversion_value  : toplam
    roas = Σdeğer / Σharcama        cpa = Σharcama / Σdönüşüm
    ctr_pct = Σtık ×100 / Σgösterim  cpm = Σharcama ×1000 / Σgösterim   cpc = Σharcama / Σtık
    frequency = günlük frekansların gösterim ağırlıklı ortalaması

    Not: Platformun pencere frekansı (tekil erişime göre) günlük satırlardan kesin olarak
    türetilemez; ağırlıklı ortalama yaklaşık bir değerdir ve tek günlük pencerelerde tamdır.

Yetersiz veri (pencerede satır yok, sıfıra bölme, eksik gün) → koşul SAĞLANMAZ. Böylece veri
yokken hiçbir aksiyon tetiklenmez (ör. sıfır harcamalı yeni bir reklam setinde ROAS < hedef sayılmaz).

Pencereler gün sınırları Europe/Istanbul'a göre: ``last_n_days`` / ``each_of_last_n_days`` /
``trend`` BUGÜNÜ HARİÇ TUTAR (tamamlanmış günler); ``today`` ve ``lifetime`` bugünü dahil eder.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from app.core.config import Settings
from app.db.models import MetricsDaily

ZERO = Decimal("0")
SUM_FIELDS = ("spend", "impressions", "clicks", "conversions", "conversion_value", "reach")
METRICS = {"spend", "impressions", "clicks", "conversions", "conversion_value", "reach", "roas", "cpa",
           "ctr_pct", "cpm", "cpc", "frequency"}
OPS = {">", ">=", "<", "<=", "==", "pct_change_lte", "pct_change_gte"}
WINDOWS = {"lifetime", "today", "last_n_days", "each_of_last_n_days", "trend"}


class RuleDefinitionError(ValueError):
    """Kural DSL'i geçersiz (bilinmeyen metrik, pencere, operatör veya ayar referansı)."""


@dataclass
class DayRow:
    day: date
    spend: Decimal = ZERO
    impressions: int = 0
    clicks: int = 0
    conversions: Decimal = ZERO
    conversion_value: Decimal = ZERO
    reach: int = 0
    frequency: Decimal | None = None

    @classmethod
    def from_model(cls, m: MetricsDaily) -> DayRow:
        return cls(m.metric_date, Decimal(m.spend), int(m.impressions), int(m.clicks), Decimal(m.conversions),
                   Decimal(m.conversion_value), int(m.reach), Decimal(m.frequency) if m.frequency is not None
                   else None)


def compute(metric: str, rows: list[DayRow]) -> Decimal | None:
    if not rows:
        return None
    t = {f: sum((Decimal(getattr(r, f)) for r in rows), ZERO) for f in SUM_FIELDS}
    if metric in t:
        return t[metric]

    def div(a: Decimal, b: Decimal, k: int = 1) -> Decimal | None:
        return (a * k / b) if b else None

    if metric == "roas":
        return div(t["conversion_value"], t["spend"])
    if metric == "cpa":
        return div(t["spend"], t["conversions"])
    if metric == "ctr_pct":
        return div(t["clicks"], t["impressions"], 100)
    if metric == "cpm":
        return div(t["spend"], t["impressions"], 1000)
    if metric == "cpc":
        return div(t["spend"], t["clicks"])
    if metric == "frequency":
        weighted = [(r.frequency, r.impressions) for r in rows if r.frequency is not None and r.impressions]
        total = sum((Decimal(i) for _, i in weighted), ZERO)
        return (sum((f * i for f, i in weighted), ZERO) / total) if total else None
    raise RuleDefinitionError(f"Bilinmeyen metrik: {metric}")


@dataclass
class ConditionResult:
    matched: bool
    metric: str
    op: str
    threshold: Decimal | None
    observed: Any
    window: dict[str, Any]
    note: str | None = None

    def as_dict(self) -> dict[str, Any]:
        def s(v: Any) -> Any:
            if isinstance(v, Decimal):
                return str(v.quantize(Decimal("0.0001")))
            if isinstance(v, list):
                return [s(x) for x in v]
            return v
        return {"matched": self.matched, "metric": self.metric, "op": self.op, "threshold": s(self.threshold),
                "observed": s(self.observed), "window": self.window, **({"note": self.note} if self.note else {})}


@dataclass
class Evaluation:
    matched: bool
    conditions: list[ConditionResult] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {"matched": self.matched, "conditions": [c.as_dict() for c in self.conditions]}


class RuleEvaluator:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    # --- referans çözümleme ------------------------------------------------
    def _setting(self, name: str) -> Decimal:
        if not hasattr(self.settings, name):
            raise RuleDefinitionError(f"Bilinmeyen ayar referansı: {name}")
        value = getattr(self.settings, name)
        if isinstance(value, bool) or not isinstance(value, int | float | Decimal):
            raise RuleDefinitionError(f"Ayar sayısal değil: {name}")
        return Decimal(str(value))

    def resolve_value(self, value: Any) -> Decimal:
        if isinstance(value, int | float | Decimal) and not isinstance(value, bool):
            return Decimal(str(value))
        if isinstance(value, dict) and "ref" in value:
            mult = self._setting(value["multiplier_ref"]) if "multiplier_ref" in value \
                else Decimal(str(value.get("multiplier", 1)))
            return self._setting(value["ref"]) * mult
        raise RuleDefinitionError(f"Geçersiz değer: {value!r}")

    def resolve_days(self, window: dict[str, Any]) -> int:
        days = int(self._setting(window["days_ref"])) if "days_ref" in window else int(window.get("days", 0))
        if days < 1:
            raise RuleDefinitionError(f"Pencere günü >= 1 olmalı: {window}")
        return days

    def resolve_pct(self, action: dict[str, Any]) -> Decimal:
        return self._setting(action["pct_ref"]) if "pct_ref" in action else Decimal(str(action["pct"]))

    # --- değerlendirme -----------------------------------------------------
    def evaluate(self, conditions: dict[str, Any], rows: Iterable[DayRow], today: date) -> Evaluation:
        by_day: dict[date, DayRow] = {}
        for r in rows:
            if r.day <= today:
                by_day[r.day] = r
        results: list[ConditionResult] = []
        matched = self._node(conditions, by_day, today, results)
        return Evaluation(matched, results)

    def _node(self, node: dict[str, Any], by_day: dict[date, DayRow], today: date,
              out: list[ConditionResult]) -> bool:
        if "all" in node:
            # Tüm alt koşullar değerlendirilir (audit'te eksiksiz gerekçe için kısa devre yok).
            return all([self._node(n, by_day, today, out) for n in node["all"]])
        if "any" in node:
            return any([self._node(n, by_day, today, out) for n in node["any"]])
        res = self._condition(node, by_day, today)
        out.append(res)
        return res.matched

    @staticmethod
    def _cmp(op: str, a: Decimal, b: Decimal) -> bool:
        return {">": a > b, ">=": a >= b, "<": a < b, "<=": a <= b, "==": a == b,
                "pct_change_lte": a <= b, "pct_change_gte": a >= b}[op]

    def _condition(self, c: dict[str, Any], by_day: dict[date, DayRow], today: date) -> ConditionResult:
        metric, op, window = c.get("metric"), c.get("op"), dict(c.get("window", {}))
        if metric not in METRICS or op not in OPS or window.get("type") not in WINDOWS:
            raise RuleDefinitionError(f"Geçersiz koşul: {c}")
        wtype = window["type"]
        if op.startswith("pct_change") != (wtype == "trend"):
            raise RuleDefinitionError("pct_change_* yalnızca trend penceresiyle kullanılır")
        threshold = self.resolve_value(c["value"])
        days = self.resolve_days(window) if wtype not in ("lifetime", "today") else 0
        complete = [today - timedelta(days=i) for i in range(days, 0, -1)]  # eskiden yeniye

        def result(observed: Any, matched: bool, note: str | None = None) -> ConditionResult:
            return ConditionResult(matched, metric, op, threshold, observed, {**window, "days": days or None}, note)

        if wtype == "lifetime":
            v = compute(metric, list(by_day.values()))
        elif wtype == "today":
            v = compute(metric, [by_day[today]] if today in by_day else [])
        elif wtype == "last_n_days":
            v = compute(metric, [by_day[d] for d in complete if d in by_day])
        elif wtype == "each_of_last_n_days":
            missing = [d for d in complete if d not in by_day]
            if missing:
                return result(None, False, f"{len(missing)} günün verisi yok")
            values = [compute(metric, [by_day[d]]) for d in complete]
            if any(x is None for x in values):
                return result(values, False, "bazı günlerde metrik hesaplanamadı")
            return result(values, all(self._cmp(op, x, threshold) for x in values if x is not None))
        else:  # trend
            half = days // 2
            if half < 1:
                raise RuleDefinitionError("trend penceresi en az 2 gün olmalı")
            first = compute(metric, [by_day[d] for d in complete[:half] if d in by_day])
            last = compute(metric, [by_day[d] for d in complete[-half:] if d in by_day])
            if first is None or last is None or first == 0:
                return result({"first": first, "last": last}, False, "trend için iki yarıda da veri gerekli")
            change = (last - first) / first * 100
            return result(change, self._cmp(op, change, threshold),
                          f"ilk {half} gün: {first:.4f} → son {half} gün: {last:.4f}")
        if v is None:
            return result(None, False, "yetersiz veri")
        return result(v, self._cmp(op, v, threshold))


def validate_rule(settings: Settings, conditions: dict[str, Any], action: dict[str, Any]) -> None:
    """Kural kaydedilmeden önce DSL'i doğrular (geçersizse RuleDefinitionError)."""
    ev = RuleEvaluator(settings)
    ev.evaluate(conditions, [], date(2000, 1, 2))
    atype = action.get("type")
    if atype not in {"pause", "increase_budget", "decrease_budget", "generate_creative_variations", "notify"}:
        raise RuleDefinitionError(f"Bilinmeyen aksiyon: {atype}")
    if atype in ("increase_budget", "decrease_budget"):
        pct = ev.resolve_pct(action)
        if not (0 < pct <= 100):
            raise RuleDefinitionError("pct 0-100 arasında olmalı")


__all__ = ["DayRow", "Evaluation", "RuleDefinitionError", "RuleEvaluator", "compute", "validate_rule"]

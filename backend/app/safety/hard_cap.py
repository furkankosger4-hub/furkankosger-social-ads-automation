"""Hard-cap harcama koruması.

Bütçe etkili her aksiyondan (yayına alma, bütçe artışı) önce çağrılır. Hesap:

    öngörülen_günlük = Σ aktif kampanya günlük bütçeleri (CBO)
                     + Σ CBO olmayan kampanyalardaki aktif reklam setlerinin günlük bütçeleri
                     + ömür boyu bütçelerin günlük ortalaması
    bugün_harcanan   = metrics_daily (account seviyesi, bugün, Europe/Istanbul)
    ay_harcanan      = metrics_daily (account seviyesi, ayın 1'inden bugüne)

Engelleme (onayla bile aşılamaz):
  1. öngörülen_günlük (değişiklik sonrası) > DAILY_SPEND_HARD_CAP
  2. ay_harcanan + bugün kalan öngörülen harcama > MONTHLY_BUDGET_CAP
  3. Para birimi uyuşmazlığı (karşılaştırma yapılamaz)
Uyarı (engellemez): ayın kalanında bu tempoyla aylık tavan aşılacak. Ay içi ve gün içi acil
duraklatma eşikleri ``emergency_reasons`` ile denetlenir.
"""

from __future__ import annotations

import calendar
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.enums import EntityLevel, EntityStatus
from app.db.models import AdSet, Campaign, MetricsDaily

ZERO = Decimal("0")


@dataclass
class BudgetChange:
    """Varsayımsal değişiklik: bütçe güncellemeleri ve/veya aktive edilecek kampanyalar."""

    budgets: dict[tuple[str, uuid.UUID], Decimal] = field(default_factory=dict)  # ("campaign"|"ad_set", id)
    activate_campaigns: set[uuid.UUID] = field(default_factory=set)


@dataclass
class HardCapDecision:
    allowed: bool
    reason: str
    projected_daily_before: Decimal
    projected_daily_after: Decimal
    spent_today: Decimal
    spent_month: Decimal
    daily_cap: Decimal
    monthly_cap: Decimal
    warnings: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {k: (str(v) if isinstance(v, Decimal) else v) for k, v in self.__dict__.items()}


class HardCapGuard:
    def __init__(self, session: Session, settings: Settings,
                 now: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self.session = session
        self.settings = settings
        self.now = now

    def today(self) -> date:
        return self.now().astimezone(self.settings.tz).date()

    # --- harcama -----------------------------------------------------------
    def _account_spend(self, start: date, end: date) -> Decimal:
        total = self.session.execute(
            select(func.coalesce(func.sum(MetricsDaily.spend), 0)).where(
                MetricsDaily.entity_level == EntityLevel.ACCOUNT,
                MetricsDaily.metric_date >= start, MetricsDaily.metric_date <= end,
                MetricsDaily.currency == self.settings.currency,
            )
        ).scalar_one()
        return Decimal(total)

    def spent_today(self) -> Decimal:
        d = self.today()
        return self._account_spend(d, d)

    def spent_month(self) -> Decimal:
        d = self.today()
        return self._account_spend(d.replace(day=1), d)

    # --- öngörülen bütçe ------------------------------------------------------
    def projected_daily(self, change: BudgetChange | None = None) -> Decimal:
        change = change or BudgetChange()
        campaigns = self.session.execute(
            select(Campaign).where(
                (Campaign.status == EntityStatus.ACTIVE) | (Campaign.id.in_(change.activate_campaigns or [None]))
            )
        ).scalars().all()
        total = ZERO
        for c in campaigns:
            c_budget = change.budgets.get(("campaign", c.id), c.daily_budget)
            if c_budget is not None:
                total += c_budget
                continue
            if c.lifetime_budget is not None:
                total += self._daily_from_lifetime(c.lifetime_budget, c.start_at, c.end_at)
                continue
            activating = c.id in change.activate_campaigns
            for s in self.session.execute(select(AdSet).where(AdSet.campaign_id == c.id)).scalars():
                if s.status != EntityStatus.ACTIVE and not (activating and s.status == EntityStatus.PAUSED):
                    continue
                b = change.budgets.get(("ad_set", s.id), s.daily_budget)
                if b is not None:
                    total += b
                elif s.lifetime_budget is not None:
                    total += self._daily_from_lifetime(s.lifetime_budget, s.start_at, s.end_at)
        return total

    def _daily_from_lifetime(self, lifetime: Decimal, start: datetime | None, end: datetime | None) -> Decimal:
        if not start or not end:
            return lifetime  # süre bilinmiyorsa en kötü durum: tamamı bugün harcanabilir
        days = max((end - start).days, 1)
        return (lifetime / days).quantize(Decimal("0.01"))

    def _currency_mismatch(self, change: BudgetChange) -> list[str]:
        ids = set(change.activate_campaigns) | {i for (lvl, i) in change.budgets if lvl == "campaign"}
        ad_set_ids = [i for (lvl, i) in change.budgets if lvl == "ad_set"]
        if ad_set_ids:
            ids |= set(self.session.execute(select(AdSet.campaign_id).where(AdSet.id.in_(ad_set_ids))).scalars())
        if not ids:
            return []
        return list(self.session.execute(
            select(Campaign.name).where(Campaign.id.in_(ids), Campaign.currency != self.settings.currency)
        ).scalars())

    # --- karar -------------------------------------------------------------
    def check(self, change: BudgetChange) -> HardCapDecision:
        s = self.settings
        before = self.projected_daily()
        after = self.projected_daily(change)
        today_spent, month_spent = self.spent_today(), self.spent_month()
        base = dict(projected_daily_before=before, projected_daily_after=after, spent_today=today_spent,
                    spent_month=month_spent, daily_cap=s.daily_spend_hard_cap, monthly_cap=s.monthly_budget_cap)

        mismatched = self._currency_mismatch(change)
        if mismatched:
            return HardCapDecision(False, f"Para birimi {s.currency} olmayan kampanyalar: {', '.join(mismatched)}",
                                   **base)
        if after > s.daily_spend_hard_cap:
            return HardCapDecision(False, f"Öngörülen günlük bütçe {after} > günlük tavan {s.daily_spend_hard_cap}",
                                   **base)
        remaining_today = max(after - today_spent, ZERO)
        if month_spent + remaining_today > s.monthly_budget_cap:
            return HardCapDecision(False, f"Bu ay harcanan {month_spent} + bugün kalan {remaining_today} > aylık "
                                          f"tavan {s.monthly_budget_cap}", **base)
        warnings: list[str] = []
        d = self.today()
        days_left = calendar.monthrange(d.year, d.month)[1] - d.day
        if month_spent + remaining_today + after * days_left > s.monthly_budget_cap:
            warnings.append(f"Bu tempoyla ({after}/gün) ay sonunda aylık tavan aşılır; ay içi koruma "
                            f"%{s.monthly_pause_threshold_pct}'te tüm reklamları duraklatır.")
        return HardCapDecision(True, "Tavanlar içinde", warnings=warnings, **base)

    def emergency_reasons(self) -> list[str]:
        s = self.settings
        reasons = []
        today_spent, month_spent = self.spent_today(), self.spent_month()
        if today_spent >= s.daily_spend_hard_cap * s.intraday_pause_threshold_pct / 100:
            reasons.append(f"Bugünkü harcama {today_spent}, günlük tavanın %{s.intraday_pause_threshold_pct} "
                           f"eşiğine ({s.daily_spend_hard_cap}) ulaştı")
        if month_spent >= s.monthly_budget_cap * s.monthly_pause_threshold_pct / 100:
            reasons.append(f"Bu ayki harcama {month_spent}, aylık tavanın %{s.monthly_pause_threshold_pct} "
                           f"eşiğine ({s.monthly_budget_cap}) ulaştı")
        return reasons

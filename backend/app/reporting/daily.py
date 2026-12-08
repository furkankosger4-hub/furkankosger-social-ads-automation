"""Günlük (her sabah, dünün tam günü) ve haftalık performans raporları.

Rapor = yapılandırılmış veri (``data``, audit'e yazılır) + Türkçe düz metin (``text``, kanallara gider).
Hesaplanan oranlar metrics_daily ham toplamlarından türetilir (gün ortalaması değil, toplam/toplam).
"""

from __future__ import annotations

import calendar as cal
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import func, literal_column, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.enums import (
    ActorType,
    ApprovalStatus,
    AuditOutcome,
    CalendarStatus,
    EntityLevel,
    InteractionStatus,
    ReportType,
)
from app.db.models import (
    AdSet,
    ApprovalRequest,
    AuditLog,
    ContentCalendar,
    MetricsDaily,
    OptimizationRule,
    SocialInteraction,
    StrategyReport,
)
from app.notifications.service import NotificationService
from app.safety.audit import record_audit
from app.safety.hard_cap import HardCapGuard

AGENT_ID = "reporting_agent"


def _ratio(a: Any, b: Any, k: int = 1) -> float | None:
    return round(float(a) * k / float(b), 2) if b else None


def kpis(spend: Any, imps: Any, clicks: Any, conv: Any, value: Any) -> dict[str, Any]:
    return {"spend": round(float(spend or 0), 2), "impressions": int(imps or 0), "clicks": int(clicks or 0),
            "conversions": round(float(conv or 0), 2), "conversion_value": round(float(value or 0), 2),
            "roas": _ratio(value, spend), "cpa": _ratio(spend, conv), "ctr_pct": _ratio(clicks, imps, 100)}


def _money(v: float | None, cur: str) -> str:
    return "—" if v is None else f"{v:,.2f} {cur}".replace(",", "X").replace(".", ",").replace("X", ".")


def _delta(cur: float | None, prev: float | None) -> str:
    if cur is None or not prev:
        return ""
    return f" ({(cur - prev) / prev * 100:+.0f}%)"


@dataclass
class Report:
    kind: str
    title: str
    text: str
    data: dict[str, Any] = field(default_factory=dict)


class ReportBuilder:
    def __init__(self, session: Session, settings: Settings,
                 now: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self.session = session
        self.settings = settings
        self.now = now

    # --- veri ----------------------------------------------------------------------
    def _sums(self, level: EntityLevel, start: date, end: date, *group: Any) -> Any:
        q = select(*group, func.sum(MetricsDaily.spend), func.sum(MetricsDaily.impressions),
                   func.sum(MetricsDaily.clicks), func.sum(MetricsDaily.conversions),
                   func.sum(MetricsDaily.conversion_value)).where(
            MetricsDaily.entity_level == level, MetricsDaily.metric_date.between(start, end),
            MetricsDaily.currency == self.settings.currency)
        return self.session.execute(q.group_by(*group) if group else q)

    def account(self, start: date, end: date) -> dict[str, Any]:
        return kpis(*self._sums(EntityLevel.ACCOUNT, start, end).one())

    def ad_sets(self, start: date, end: date) -> list[dict[str, Any]]:
        rows = self._sums(EntityLevel.AD_SET, start, end, MetricsDaily.ad_set_id).all()
        names = {a.id: a for a in self.session.execute(select(AdSet).where(
            AdSet.id.in_([r[0] for r in rows if r[0]]))).scalars()}
        out = []
        for ad_set_id, *m in rows:
            a = names.get(ad_set_id)
            out.append({"ad_set_id": str(ad_set_id) if ad_set_id else None,
                        "name": a.name if a else "(eşleşmeyen)", "status": a.status.value if a else None, **kpis(*m)})
        return out

    def organic(self, start: date, end: date) -> dict[str, Any]:
        tz = self.settings.tz
        lo = datetime.combine(start, datetime.min.time(), tz)
        hi = datetime.combine(end + timedelta(days=1), datetime.min.time(), tz)
        published = self.session.execute(select(ContentCalendar.platform, func.count()).where(
            ContentCalendar.status == CalendarStatus.PUBLISHED, ContentCalendar.published_at >= lo,
            ContentCalendar.published_at < hi).group_by(ContentCalendar.platform)).all()
        failed = self.session.execute(select(func.count()).select_from(ContentCalendar).where(
            ContentCalendar.status == CalendarStatus.FAILED, ContentCalendar.updated_at >= lo,
            ContentCalendar.updated_at < hi)).scalar_one()
        upcoming = self.session.execute(select(func.count()).select_from(ContentCalendar).where(
            ContentCalendar.status == CalendarStatus.SCHEDULED)).scalar_one()
        eng = self.session.execute(select(
            func.sum(MetricsDaily.impressions), func.sum(MetricsDaily.likes), func.sum(MetricsDaily.comments),
            func.sum(MetricsDaily.shares), func.sum(MetricsDaily.saves)).where(
            MetricsDaily.entity_level == EntityLevel.ORGANIC_POST,
            MetricsDaily.metric_date.between(start, end))).one()
        imps, *inter = (int(v or 0) for v in eng)
        return {"published": {p.value: n for p, n in published}, "failed": failed, "scheduled_upcoming": upcoming,
                "impressions": imps, "interactions": sum(inter),
                "engagement_rate_pct": _ratio(sum(inter), imps, 100)}

    def community(self, start: date, end: date) -> dict[str, Any]:
        tz = self.settings.tz
        lo = datetime.combine(start, datetime.min.time(), tz)
        hi = datetime.combine(end + timedelta(days=1), datetime.min.time(), tz)
        by_intent = dict((k.value, n) for k, n in self.session.execute(
            select(SocialInteraction.intent, func.count()).where(
                SocialInteraction.received_at >= lo, SocialInteraction.received_at < hi)
            .group_by(SocialInteraction.intent)).all())
        by_status = dict((k.value, n) for k, n in self.session.execute(
            select(SocialInteraction.status, func.count()).where(
                SocialInteraction.received_at >= lo, SocialInteraction.received_at < hi)
            .group_by(SocialInteraction.status)).all())
        open_esc = self.session.execute(select(func.count()).select_from(SocialInteraction).where(
            SocialInteraction.status == InteractionStatus.ESCALATED)).scalar_one()
        return {"total": sum(by_intent.values()), "by_intent": by_intent, "by_status": by_status,
                "open_escalations": open_esc}

    def pending_approvals(self) -> list[dict[str, Any]]:
        rows = self.session.execute(select(ApprovalRequest).where(ApprovalRequest.status == ApprovalStatus.PENDING)
                                    .order_by(ApprovalRequest.created_at)).scalars().all()
        return [{"id": str(r.id), "title": r.title, "risk": r.risk_level.value,
                 "expires_at": r.expires_at.isoformat()} for r in rows]

    def rule_actions(self, start: date, end: date) -> dict[str, int]:
        name = literal_column("audit_logs.decision ->> 'rule'")
        return dict(self.session.execute(select(name, func.count()).where(
            AuditLog.action == "rule.triggered", AuditLog.decision["at"].astext >= f"{start.isoformat()}T00",
            AuditLog.decision["at"].astext < f"{(end + timedelta(days=1)).isoformat()}T00").group_by(name)).all())

    def budget(self) -> dict[str, Any]:
        g = HardCapGuard(self.session, self.settings, self.now)
        today = g.today()
        days_in_month = cal.monthrange(today.year, today.month)[1]
        spent_month = g.spent_month()
        month_pace = spent_month / today.day * days_in_month if today.day else Decimal(0)
        return {"projected_daily": float(g.projected_daily()), "daily_cap": float(self.settings.daily_spend_hard_cap),
                "spent_month": float(spent_month), "monthly_cap": float(self.settings.monthly_budget_cap),
                "month_pace_projection": round(float(month_pace), 2), "emergency": g.emergency_reasons()}

    # --- günlük ---------------------------------------------------------------------
    def daily(self, day: date | None = None) -> Report:
        s, cur = self.settings, self.settings.currency
        day = day or (self.now().astimezone(s.tz).date() - timedelta(days=1))
        acc = self.account(day, day)
        prev = self.account(day - timedelta(days=1), day - timedelta(days=1))
        week = self.account(day - timedelta(days=6), day)
        sets = [a for a in self.ad_sets(day, day) if a["spend"] > 0]
        ranked = sorted([a for a in sets if a["roas"] is not None], key=lambda a: a["roas"], reverse=True)
        data = {"day": day.isoformat(), "currency": cur, "account": acc, "previous_day": prev, "last_7_days": week,
                "targets": {"roas": float(s.target_roas), "cpa": float(s.target_cpa),
                            "ctr_pct": float(s.target_ctr_pct)},
                "top_ad_sets": ranked[:3], "bottom_ad_sets": ranked[::-1][:3] if len(ranked) > 3 else [],
                "budget": self.budget(), "organic": self.organic(day, day), "community": self.community(day, day),
                "pending_approvals": self.pending_approvals(), "rule_actions": self.rule_actions(day, day),
                "active_rules": self.session.execute(select(func.count()).select_from(OptimizationRule).where(
                    OptimizationRule.is_active.is_(True))).scalar_one()}
        return Report("daily", f"Günlük rapor — {day:%d.%m.%Y}", self._render_daily(data), data)

    def _kpi_lines(self, acc: dict[str, Any], prev: dict[str, Any] | None, cur: str) -> list[str]:
        s = self.settings
        p = prev or {}

        def mark(ok: bool | None) -> str:
            return "" if ok is None else (" ✅" if ok else " ⚠️")
        return [
            f"Harcama: {_money(acc['spend'], cur)}{_delta(acc['spend'], p.get('spend'))}",
            f"Dönüşüm: {acc['conversions']:g}{_delta(acc['conversions'], p.get('conversions'))} · "
            f"Ciro: {_money(acc['conversion_value'], cur)}",
            f"ROAS: {acc['roas'] if acc['roas'] is not None else '—'} (hedef {s.target_roas})"
            + mark(None if acc["roas"] is None else acc["roas"] >= float(s.target_roas)),
            f"CPA: {_money(acc['cpa'], cur)} (hedef {_money(float(s.target_cpa), cur)})"
            + mark(None if acc["cpa"] is None else acc["cpa"] <= float(s.target_cpa)),
            f"CTR: %{acc['ctr_pct'] if acc['ctr_pct'] is not None else '—'} (hedef %{s.target_ctr_pct})"
            + mark(None if acc["ctr_pct"] is None else acc["ctr_pct"] >= float(s.target_ctr_pct)),
        ]

    def _render_daily(self, d: dict[str, Any]) -> str:
        cur = d["currency"]
        b, o, c = d["budget"], d["organic"], d["community"]
        lines = ["📊 REKLAM (dün, önceki güne göre)", *self._kpi_lines(d["account"], d["previous_day"], cur),
                 f"Son 7 gün ROAS: {d['last_7_days']['roas'] or '—'} · CPA: {_money(d['last_7_days']['cpa'], cur)}",
                 "", "💰 BÜTÇE",
                 f"Planlanan günlük: {_money(b['projected_daily'], cur)} / tavan {_money(b['daily_cap'], cur)}",
                 f"Bu ay: {_money(b['spent_month'], cur)} / tavan {_money(b['monthly_cap'], cur)} · "
                 f"ay sonu projeksiyon {_money(b['month_pace_projection'], cur)}"
                 + (" ⚠️" if b["month_pace_projection"] > b["monthly_cap"] else "")]
        if b["emergency"]:
            lines.append("🚨 Acil durum: " + "; ".join(b["emergency"]))
        if d["top_ad_sets"]:
            lines += ["", "🏆 EN İYİ REKLAM SETLERİ"] + [
                f"• {a['name']}: ROAS {a['roas']} · CPA {_money(a['cpa'], cur)} · {_money(a['spend'], cur)}"
                for a in d["top_ad_sets"]]
        if d["bottom_ad_sets"]:
            lines += ["", "🔻 EN ZAYIF"] + [f"• {a['name']}: ROAS {a['roas']} · {_money(a['spend'], cur)}"
                                           for a in d["bottom_ad_sets"]]
        if d["rule_actions"]:
            lines += ["", "🤖 OTOMATİK KURAL AKSİYONLARI"] + [f"• {k}: {n}" for k, n in d["rule_actions"].items()]
        pub = ", ".join(f"{k} {n}" for k, n in o["published"].items()) or "yok"
        lines += ["", "📱 ORGANİK", f"Yayınlanan: {pub} · Başarısız: {o['failed']} · Sırada: {o['scheduled_upcoming']}"]
        if o["impressions"]:
            lines.append(f"Gösterim {o['impressions']} · etkileşim {o['interactions']} "
                         f"(%{o['engagement_rate_pct']})")
        lines += ["", "💬 TOPLULUK", f"Toplam {c['total']} · "
                  + ", ".join(f"{k} {n}" for k, n in sorted(c["by_intent"].items())) if c["total"]
                  else "Toplam 0", f"Açık eskalasyon: {c['open_escalations']}" + (" ⚠️" if c["open_escalations"]
                                                                                   else "")]
        pa = d["pending_approvals"]
        lines += ["", f"✋ ONAY BEKLEYEN: {len(pa)}"] + [f"• [{p['risk']}] {p['title']}" for p in pa[:10]]
        if len(pa) > 10:
            lines.append(f"… ve {len(pa) - 10} tane daha")
        lines.append(f"\nAktif kural: {d['active_rules']}")
        if self.settings.dashboard_base_url:
            lines.append(f"Panel: {self.settings.dashboard_base_url.rstrip('/')}/approvals")
        return "\n".join(lines)

    # --- haftalık -------------------------------------------------------------------
    def weekly(self, end: date | None = None) -> Report:
        s, cur = self.settings, self.settings.currency
        end = end or (self.now().astimezone(s.tz).date() - timedelta(days=1))
        start = end - timedelta(days=6)
        acc, prev = self.account(start, end), self.account(start - timedelta(days=7), start - timedelta(days=1))
        sets = sorted([a for a in self.ad_sets(start, end) if a["roas"] is not None and a["spend"] > 0],
                      key=lambda a: a["roas"], reverse=True)
        strategy = self.session.execute(select(StrategyReport).where(
            StrategyReport.report_type == ReportType.WEEKLY_STRATEGY).order_by(
            StrategyReport.created_at.desc()).limit(1)).scalar_one_or_none()
        data = {"period": {"start": start.isoformat(), "end": end.isoformat()}, "currency": cur, "account": acc,
                "previous_week": prev, "ad_sets": sets[:10], "organic": self.organic(start, end),
                "community": self.community(start, end), "rule_actions": self.rule_actions(start, end),
                "budget": self.budget(),
                "strategy": None if strategy is None else {"id": str(strategy.id), "title": strategy.title,
                                                           "summary": strategy.summary,
                                                           "themes": [t.get("title") or t.get("name")
                                                                      for t in strategy.content_themes][:5]}}
        lines = [f"📈 HAFTALIK ({start:%d.%m}–{end:%d.%m}, önceki haftaya göre)", *self._kpi_lines(acc, prev, cur)]
        if sets:
            lines += ["", "REKLAM SETLERİ (ROAS sırası)"] + [
                f"• {a['name']}: ROAS {a['roas']} · CPA {_money(a['cpa'], cur)} · {_money(a['spend'], cur)}"
                for a in sets[:5]]
        if data["rule_actions"]:
            lines += ["", "Otomatik aksiyonlar: " + ", ".join(f"{k} {n}" for k, n in data["rule_actions"].items())]
        o, c = data["organic"], data["community"]
        lines += ["", f"Organik yayın: {sum(o['published'].values())} · başarısız {o['failed']}",
                  f"Topluluk: {c['total']} etkileşim · açık eskalasyon {c['open_escalations']}"]
        if strategy is not None:
            lines += ["", f"🧭 STRATEJİ: {strategy.title}", strategy.summary]
        else:
            lines += ["", "🧭 Bu hafta strateji raporu üretilmedi."]
        return Report("weekly", f"Haftalık rapor — {start:%d.%m}–{end:%d.%m.%Y}", "\n".join(lines), data)


def deliver(session: Session, settings: Settings, notifications: NotificationService, report: Report) -> dict[str, Any]:
    result = notifications.report(report.title, report.text)
    record_audit(session, actor_type=ActorType.SYSTEM, actor_id=AGENT_ID, action=f"report.{report.kind}",
                 outcome=AuditOutcome.SUCCESS, dry_run=settings.dry_run, reason=report.title,
                 inputs={"title": report.title}, response={"data": report.data, "delivery": result})
    return result


__all__ = ["Report", "ReportBuilder", "deliver", "kpis"]

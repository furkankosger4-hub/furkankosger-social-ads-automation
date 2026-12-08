"""Panel için okuma uç noktaları + acil durdurma. Tümü kimlik doğrulaması gerektirir."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.api.deps import db_dep, require_admin, settings_dep, stack_dep
from app.core.config import Settings
from app.db.enums import (
    ActorType,
    ApprovalStatus,
    CalendarStatus,
    EntityLevel,
    InteractionStatus,
)
from app.db.models import (
    AdSet,
    ApprovalRequest,
    AuditLog,
    Campaign,
    ContentCalendar,
    MetricsDaily,
    SocialInteraction,
)
from app.reporting.daily import kpis
from app.runtime import Stack
from app.safety.gateway import Actor

router = APIRouter(prefix="/dashboard", tags=["dashboard"], dependencies=[Depends(require_admin)])


@router.get("/overview")
def overview(stack: Annotated[Stack, Depends(stack_dep)]) -> dict[str, Any]:
    s, session = stack.settings, stack.session
    daily = stack.reports.daily()
    counts = {
        "pending_approvals": session.execute(select(func.count()).select_from(ApprovalRequest).where(
            ApprovalRequest.status == ApprovalStatus.PENDING)).scalar_one(),
        "open_escalations": session.execute(select(func.count()).select_from(SocialInteraction).where(
            SocialInteraction.status == InteractionStatus.ESCALATED)).scalar_one(),
        "scheduled_posts": session.execute(select(func.count()).select_from(ContentCalendar).where(
            ContentCalendar.status == CalendarStatus.SCHEDULED)).scalar_one(),
        "failed_posts_7d": session.execute(select(func.count()).select_from(ContentCalendar).where(
            ContentCalendar.status == CalendarStatus.FAILED,
            ContentCalendar.updated_at >= stack.gateway.now() - timedelta(days=7))).scalar_one(),
    }
    g = stack.gateway.guard
    return {"dry_run": s.dry_run, "currency": s.currency, "report": daily.data, "report_text": daily.text,
            "today": {"spent": g.spent_today(), "projected_daily": g.projected_daily(),
                      "daily_cap": s.daily_spend_hard_cap, "spent_month": g.spent_month(),
                      "monthly_cap": s.monthly_budget_cap, "emergency": g.emergency_reasons()},
            "counts": counts, "missing_credentials": s.missing_credentials() if not s.dry_run else {}}


@router.get("/campaigns")
def campaigns(session: Annotated[Session, Depends(db_dep)], settings: Annotated[Settings, Depends(settings_dep)],
              days: Annotated[int, Query(ge=1, le=90)] = 7) -> list[dict[str, Any]]:
    end = datetime.now(settings.tz).date()
    start = end - timedelta(days=days - 1)
    rows = session.execute(select(
        MetricsDaily.ad_set_id, func.sum(MetricsDaily.spend), func.sum(MetricsDaily.impressions),
        func.sum(MetricsDaily.clicks), func.sum(MetricsDaily.conversions), func.sum(MetricsDaily.conversion_value))
        .where(MetricsDaily.entity_level == EntityLevel.AD_SET, MetricsDaily.metric_date.between(start, end))
        .group_by(MetricsDaily.ad_set_id)).all()
    by_set = {r[0]: kpis(*r[1:]) for r in rows}
    out = []
    for c in session.execute(select(Campaign).options(selectinload(Campaign.ad_sets).selectinload(AdSet.ads))
                             .order_by(Campaign.created_at.desc()).limit(200)).scalars():
        out.append({"id": c.id, "name": c.name, "platform": c.platform.value, "status": c.status.value,
                    "objective": c.objective.value, "created_at": c.created_at,
                    "ad_sets": [{"id": a.id, "name": a.name, "status": a.status.value,
                                 "daily_budget": a.daily_budget, "last_budget_change_at": a.last_budget_change_at,
                                 "kpis": by_set.get(a.id) or kpis(0, 0, 0, 0, 0),
                                 "ads": [{"id": ad.id, "name": ad.name, "status": ad.status.value}
                                         for ad in a.ads]}
                                for a in sorted(c.ad_sets, key=lambda a: a.name)]})
    return out


@router.get("/calendar")
def calendar(session: Annotated[Session, Depends(db_dep)],
             start: date | None = None, end: date | None = None,
             cal_status: Annotated[CalendarStatus | None, Query(alias="status")] = None) -> list[dict[str, Any]]:
    q = select(ContentCalendar).order_by(ContentCalendar.scheduled_at.desc()).limit(300)
    if start:
        q = q.where(ContentCalendar.scheduled_at >= datetime.combine(start, datetime.min.time()))
    if end:
        q = q.where(ContentCalendar.scheduled_at < datetime.combine(end + timedelta(days=1), datetime.min.time()))
    if cal_status:
        q = q.where(ContentCalendar.status == cal_status)
    return [{"id": e.id, "platform": e.platform.value, "format": e.post_format.value, "caption": e.caption,
             "hashtags": e.hashtags, "scheduled_at": e.scheduled_at, "schedule_reason": e.schedule_reason,
             "status": e.status.value, "published_at": e.published_at, "permalink": e.permalink,
             "attempts": e.attempt_count, "last_error": e.last_error, "approval_id": e.approval_id}
            for e in session.execute(q).scalars()]


@router.get("/interactions")
def interactions(session: Annotated[Session, Depends(db_dep)],
                 it_status: Annotated[InteractionStatus | None, Query(alias="status")] = None,
                 limit: Annotated[int, Query(ge=1, le=500)] = 100) -> list[dict[str, Any]]:
    q = select(SocialInteraction).order_by(SocialInteraction.received_at.desc()).limit(limit)
    if it_status:
        q = q.where(SocialInteraction.status == it_status)
    return [{"id": i.id, "platform": i.platform.value, "channel": i.channel.value, "author": i.author_handle,
             "text": i.text, "received_at": i.received_at, "intent": i.intent.value,
             "confidence": i.intent_confidence, "sensitive": i.is_sensitive, "status": i.status.value,
             "reply_text": i.reply_text, "replied_at": i.replied_at, "approval_id": i.approval_id,
             "escalated_to": i.escalated_to,
             "summary": ((i.raw or {}).get("classification") or {}).get("summary")}
            for i in session.execute(q).scalars()]


@router.get("/audit")
def audit(session: Annotated[Session, Depends(db_dep)], action: str | None = None, entity_id: str | None = None,
          outcome: str | None = None, before_id: int | None = None,
          limit: Annotated[int, Query(ge=1, le=500)] = 100) -> dict[str, Any]:
    q = select(AuditLog).order_by(AuditLog.id.desc()).limit(limit)
    if action:
        q = q.where(AuditLog.action.like(f"{action.replace('%', '')}%"))
    if entity_id:
        q = q.where(AuditLog.entity_id == entity_id)
    if outcome:
        q = q.where(AuditLog.outcome == outcome)
    if before_id:
        q = q.where(AuditLog.id < before_id)
    rows = session.execute(q).scalars().all()
    return {"items": [{"id": a.id, "at": a.occurred_at, "actor_type": a.actor_type.value, "actor": a.actor_id,
                       "action": a.action, "entity_type": a.entity_type, "entity_id": a.entity_id,
                       "platform": a.platform, "outcome": a.outcome.value, "dry_run": a.dry_run,
                       "decision": a.decision, "error": a.error, "approval_id": a.approval_id} for a in rows],
            "next_before_id": rows[-1].id if len(rows) == limit else None}


class EmergencyIn(BaseModel):
    confirm: Literal["DURDUR"] = Field(description="Yanlışlıkla tetiklenmeye karşı 'DURDUR' yazılmalı")
    reason: str = Field(min_length=5, max_length=500)


@router.post("/emergency-stop")
def emergency_stop(body: EmergencyIn, stack: Annotated[Stack, Depends(stack_dep)],
                   actor: Annotated[str, Depends(require_admin)]) -> dict[str, Any]:
    """Tüm aktif kampanyaları duraklatır (onay gerektirmez: zarar kesme her zaman serbest)."""
    results = stack.gateway.emergency_stop([f"Manuel acil durdurma: {body.reason}"],
                                           Actor(ActorType.HUMAN, actor, correlation_id=uuid.uuid4()))
    failed = [r.reason for r in results if r.outcome == "failed"]
    paused = sum(r.outcome in ("executed", "simulated") for r in results)
    stack.notifications.alert("ACİL DURDURMA tetiklendi", f"{actor}: {body.reason}\nDuraklatılan: "
                              f"{paused} · Hata: {len(failed)}", severity="critical")
    if failed:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, {"message": "Bazı kampanyalar duraklatılamadı",
                                                          "errors": failed})
    return {"paused": paused, "results": [r.outcome for r in results]}

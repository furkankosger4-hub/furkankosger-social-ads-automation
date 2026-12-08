"""Aşama 3 uç noktaları: kampanya kurma, manuel duraklatma, optimizer, kurallar, hard-cap durumu."""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.creative.generator import CreativeGenerator
from app.agents.media_buyer.campaign_builder import AdSetPlan, CampaignBuilder, CampaignPlan, CampaignPlanError
from app.agents.media_buyer.optimizer import Optimizer
from app.api.deps import brand_dep, db_dep, gateway_dep, generator_dep, require_admin, settings_dep
from app.core.brand import BrandConfig
from app.core.config import Settings
from app.db.enums import ActorType, EvaluationFrequency
from app.db.models import AdSet, Campaign, OptimizationRule
from app.safety.gateway import ActionGateway, Actor

router = APIRouter(tags=["media_buyer"], dependencies=[Depends(require_admin)])


class AdSetIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    daily_budget: Decimal = Field(gt=0)
    targeting: dict[str, Any] = Field(default_factory=dict)
    audience_hypothesis: str | None = None


class CampaignIn(BaseModel):
    platform: Literal["meta", "tiktok"]
    name: str = Field(min_length=1, max_length=200)
    objective: Literal["sales", "leads", "traffic", "engagement", "awareness"] = "sales"
    ad_sets: list[AdSetIn] = Field(min_length=1, max_length=20)
    creative_ids: list[uuid.UUID] = Field(min_length=1, max_length=10)
    landing_url: str | None = None
    hypothesis: str | None = None
    request_launch: bool = True


def _campaign_out(c: Campaign) -> dict[str, Any]:
    return {"id": c.id, "name": c.name, "platform": c.platform.value, "status": c.status.value,
            "external_id": c.external_id, "utm": c.utm_params,
            "ad_sets": [{"id": s.id, "name": s.name, "status": s.status.value, "daily_budget": s.daily_budget,
                         "ads": [{"id": a.id, "name": a.name, "status": a.status.value,
                                  "destination_url": a.destination_url} for a in s.ads]} for s in c.ad_sets]}


@router.post("/campaigns", status_code=status.HTTP_201_CREATED)
def create_campaign(body: CampaignIn, session: Annotated[Session, Depends(db_dep)],
                    settings: Annotated[Settings, Depends(settings_dep)],
                    brand: Annotated[BrandConfig, Depends(brand_dep)],
                    gateway: Annotated[ActionGateway, Depends(gateway_dep)]) -> dict[str, Any]:
    plan = CampaignPlan(platform=body.platform, name=body.name, objective=body.objective,
                        ad_sets=[AdSetPlan(s.name, s.daily_budget, s.targeting, s.audience_hypothesis)
                                 for s in body.ad_sets],
                        creative_ids=body.creative_ids, landing_url=body.landing_url, hypothesis=body.hypothesis)
    try:
        res = CampaignBuilder(session, settings, brand, gateway).build(plan, request_launch=body.request_launch)
    except CampaignPlanError as exc:
        raise HTTPException(422, {"message": "Kampanya planı geçersiz", "problems": exc.problems}) from exc
    if not res.push.ok:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, f"Platforma PAUSED kurulum başarısız: {res.push.reason}")
    return {**_campaign_out(res.campaign), "push": res.push.outcome,
            "launch": res.launch and {"outcome": res.launch.outcome, "reason": res.launch.reason,
                                      "approval_id": res.launch.approval and res.launch.approval.id}}


@router.get("/campaigns/{campaign_id}")
def get_campaign(campaign_id: uuid.UUID, session: Annotated[Session, Depends(db_dep)]) -> dict[str, Any]:
    c = session.get(Campaign, campaign_id)
    if c is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Kampanya bulunamadı")
    return _campaign_out(c)


class PauseIn(BaseModel):
    level: Literal["campaign", "ad_set"]
    reason: str = Field(min_length=3, max_length=500)


@router.post("/entities/{entity_id}/pause")
def pause_entity(entity_id: uuid.UUID, body: PauseIn, session: Annotated[Session, Depends(db_dep)],
                 gateway: Annotated[ActionGateway, Depends(gateway_dep)],
                 actor: Annotated[str, Depends(require_admin)]) -> dict[str, Any]:
    """Manuel duraklatma onay gerektirmez (zarar kesme her zaman serbest)."""
    entity = session.get(Campaign if body.level == "campaign" else AdSet, entity_id)
    if entity is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Varlık bulunamadı")
    res = gateway.pause(entity, Actor(ActorType.HUMAN, actor), body.reason)
    if res.outcome == "failed":
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, res.reason)
    return {"outcome": res.outcome, "reason": res.reason}


@router.post("/optimizer/run")
def run_optimizer(session: Annotated[Session, Depends(db_dep)], settings: Annotated[Settings, Depends(settings_dep)],
                  gateway: Annotated[ActionGateway, Depends(gateway_dep)],
                  generator: Annotated[CreativeGenerator, Depends(generator_dep)],
                  frequency: Literal["hourly", "daily", "all"] = "all") -> dict[str, Any]:
    freqs = {EvaluationFrequency(frequency)} if frequency != "all" else None
    s = Optimizer(session, settings, gateway, generator).run(freqs)
    return {"run_id": s.run_id, "skipped_reason": s.skipped_reason, "emergency": s.emergency,
            "evaluated": s.evaluated, "cooldown_skips": s.cooldown_skips,
            "triggers": [{"rule": t.rule, "entity_type": t.entity_type, "entity_id": t.entity_id,
                          "entity_name": t.entity_name, "action": t.action, "outcome": t.outcome,
                          "reason": t.reason} for t in s.triggers]}


@router.get("/rules")
def list_rules(session: Annotated[Session, Depends(db_dep)]) -> list[dict[str, Any]]:
    rules = session.execute(select(OptimizationRule).order_by(OptimizationRule.priority)).scalars()
    return [{"id": r.id, "name": r.name, "description": r.description, "type": r.rule_type.value,
             "level": r.entity_level.value, "frequency": r.frequency.value, "priority": r.priority,
             "cooldown_hours": r.cooldown_hours, "requires_approval": r.requires_approval, "is_active": r.is_active,
             "conditions": r.conditions, "action": r.action, "last_evaluated_at": r.last_evaluated_at,
             "last_triggered_at": r.last_triggered_at} for r in rules]


@router.get("/hard-cap")
def hard_cap_status(gateway: Annotated[ActionGateway, Depends(gateway_dep)],
                    settings: Annotated[Settings, Depends(settings_dep)]) -> dict[str, Any]:
    g = gateway.guard
    return {"currency": settings.currency, "dry_run": settings.dry_run,
            "daily_cap": settings.daily_spend_hard_cap, "monthly_cap": settings.monthly_budget_cap,
            "projected_daily": g.projected_daily(), "spent_today": g.spent_today(), "spent_month": g.spent_month(),
            "emergency": g.emergency_reasons()}

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.agents.creative.schemas import CreativeBrief, Platform


class ApprovalOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    action_type: str
    status: str
    risk_level: str
    title: str
    summary: str
    target_type: str
    target_id: uuid.UUID | None
    payload: dict[str, Any]
    edited_payload: dict[str, Any] | None
    rationale: dict[str, Any]
    estimated_daily_spend_delta: Decimal | None
    requested_by: str
    expires_at: datetime
    decided_by: str | None
    decided_at: datetime | None
    decision_channel: str | None
    decision_note: str | None
    execution_result: dict[str, Any] | None
    dry_run: bool
    created_at: datetime


class DecisionIn(BaseModel):
    decision: Literal["approve", "edit", "reject"]
    reviewer: str | None = Field(default=None, min_length=1, max_length=100,
                                 description="API token ile karar verilirken zorunlu; panel oturumunda yok sayılır "
                                             "(kimlik oturumdan alınır)")
    note: str | None = Field(default=None, max_length=2000)
    edited_payload: dict[str, Any] | None = None


class CreativeOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    creative_type: str
    angle: str
    target_platforms: list[str]
    variant_group: uuid.UUID
    variant_label: str
    hook: str | None
    headline: str | None
    primary_text: str | None
    description: str | None
    cta: str | None
    content: dict[str, Any]
    media_prompts: list[Any]
    assets: list[Any]
    compliance_status: str
    compliance_report: dict[str, Any]
    status: str
    generated_by: str
    created_at: datetime


class GenerateIn(BaseModel):
    format: Literal["ad_copy", "reel_script", "carousel", "static_image", "text_post"]
    brief: CreativeBrief
    platform: Platform | None = Field(default=None, description="text_post için zorunlu")


class GenerateOut(BaseModel):
    variant_group: uuid.UUID
    model: str
    creatives: list[CreativeOut]
    approval_ids: list[uuid.UUID]
    blocked_ids: list[uuid.UUID]

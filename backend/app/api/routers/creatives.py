from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.agents.creative.generator import CreativeGenerator, GenerationError, GenerationResult
from app.api.deps import db_dep, generator_dep, require_admin
from app.api.schemas import CreativeOut, GenerateIn, GenerateOut
from app.db.models import Creative
from app.llm.client import LLMError

router = APIRouter(prefix="/creatives", tags=["creatives"], dependencies=[Depends(require_admin)])


@router.post("/generate", response_model=GenerateOut, status_code=status.HTTP_201_CREATED)
def generate(body: GenerateIn, generator: Annotated[CreativeGenerator, Depends(generator_dep)]) -> GenerateOut:
    try:
        result: GenerationResult
        if body.format == "ad_copy":
            result = generator.generate_ad_copy(body.brief)
        elif body.format == "reel_script":
            result = generator.generate_reel_script(body.brief)
        elif body.format == "carousel":
            result = generator.generate_carousel(body.brief)
        elif body.format == "static_image":
            result = generator.generate_static_image_brief(body.brief)
        else:
            if body.platform is None:
                raise HTTPException(422, "text_post için platform zorunlu")
            result = generator.generate_text_post(body.brief, body.platform)
    except (GenerationError, LLMError) as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, f"İçerik üretilemedi: {exc}") from exc
    return GenerateOut(
        variant_group=result.variant_group,
        model=result.model,
        creatives=[CreativeOut.model_validate(c) for c in result.creatives],
        approval_ids=[a.id for a in result.approvals],
        blocked_ids=[c.id for c in result.blocked],
    )


@router.get("/{creative_id}", response_model=CreativeOut)
def get_creative(creative_id: uuid.UUID, session: Annotated[Session, Depends(db_dep)]) -> Creative:
    creative = session.get(Creative, creative_id)
    if creative is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Kreatif bulunamadı")
    return creative

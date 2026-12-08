"""Marka rehberi (brand guardrails) yükleyici ve şeması."""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, HttpUrl, field_validator


class BrandInfo(BaseModel):
    name: str = Field(min_length=1)
    business_model: Literal["e-ticaret", "saas", "yerel_hizmet", "b2b"]
    value_proposition: str = Field(min_length=1)
    website_url: HttpUrl
    default_landing_url: HttpUrl
    booking_or_product_url: HttpUrl
    language: str = "tr-TR"


class Audience(BaseModel):
    demographics: str
    locations: list[str] = []
    interests: list[str] = []
    pain_points: list[str] = []


class Voice(BaseModel):
    tone: list[str] = Field(min_length=1)
    formality: Literal["sen", "siz"] = "sen"
    emoji_policy: Literal["yok", "ölçülü", "serbest"] = "ölçülü"
    do: list[str] = []
    dont: list[str] = []


class Guardrails(BaseModel):
    banned_words: list[str] = []
    banned_patterns: list[str] = []
    required_disclaimers: list[str] = []
    restricted_categories: list[str] = []
    max_hashtags: int = Field(default=8, ge=0)
    max_primary_text_chars: int = Field(default=500, gt=0)
    max_headline_chars: int = Field(default=40, gt=0)

    @field_validator("banned_patterns")
    @classmethod
    def _compile_check(cls, patterns: list[str]) -> list[str]:
        for p in patterns:
            try:
                re.compile(p)
            except re.error as exc:
                raise ValueError(f"Geçersiz regex '{p}': {exc}") from exc
        return patterns


class Offer(BaseModel):
    id: str
    description: str
    code: str | None = None
    valid_until: date | None = None


class Support(BaseModel):
    human_escalation_keywords: list[str] = []
    faq_url: HttpUrl | None = None


class BrandConfig(BaseModel):
    brand: BrandInfo
    audience: Audience
    voice: Voice
    guardrails: Guardrails = Guardrails()
    offers: list[Offer] = []
    support: Support = Support()


def load_brand_config(path: str | Path) -> BrandConfig:
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(
            f"Marka rehberi bulunamadı: {p}. config/brand.example.yaml dosyasını kopyalayın."
        )
    with p.open(encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    return BrandConfig.model_validate(data)

"""M1 strateji raporu LLM çıktı şeması."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

Angle = Literal["pain_point", "social_proof", "urgency_offer", "educational", "other"]
Platform = Literal["instagram", "facebook", "tiktok", "linkedin", "x", "youtube"]


class ContentTheme(BaseModel):
    name: str
    why: str = Field(description="Hangi veriye/gözleme dayanıyor")
    formats: list[str] = Field(description="ör. reels, carousel, statik")


class Hook(BaseModel):
    text: str
    angle: Angle
    evidence: str = Field(description="Performans verisi, rakip gözlemi veya 'hipotez' (veri yoksa açıkça)")


class OfferAngle(BaseModel):
    angle: str
    offer_id: str | None = Field(default=None, description="Yalnızca marka rehberindeki tekliflerden")
    rationale: str


class AudienceHypothesis(BaseModel):
    segment: str
    hypothesis: str
    test_design: str = Field(description="Nasıl test edilecek: bütçe, süre, karşılaştırma")
    success_metric: str


class CompetitorInsight(BaseModel):
    competitor: str
    observation: str
    implication: str
    source: str = Field(description="Kaynak türü: ad_library / manuel_not / web")


class NextBrief(BaseModel):
    theme: str
    angle_focus: Angle
    offer_id: str | None = None
    platforms: list[Platform]
    audience_segment: str | None = None


class StrategyOutput(BaseModel):
    title: str
    summary: str = Field(description="5-8 cümlelik yönetici özeti; rakamlar girdideki verilerden")
    content_themes: list[ContentTheme] = Field(min_length=3, max_length=6)
    winning_hooks: list[Hook] = Field(min_length=3, max_length=8)
    offer_angles: list[OfferAngle] = Field(min_length=1, max_length=5)
    audience_hypotheses: list[AudienceHypothesis] = Field(min_length=2, max_length=5)
    competitor_insights: list[CompetitorInsight] = Field(default_factory=list, max_length=10)
    next_week_briefs: list[NextBrief] = Field(min_length=1, max_length=5)
    data_gaps: list[str] = Field(default_factory=list, description="Kararı zayıflatan eksik veriler")

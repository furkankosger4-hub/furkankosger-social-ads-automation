"""İçerik üretici ajanların girdi ve (LLM yapılandırılmış çıktı) şemaları.

LLM çıktı şemaları Claude'un structured outputs özelliğine verilir; bu yüzden
sade tutulmuştur (sayı/uzunluk kısıtları şemada değil, üretim sonrası
doğrulamada ve uyumluluk denetleyicisinde uygulanır).
"""

from __future__ import annotations

import uuid
from typing import Literal

from pydantic import BaseModel, Field

AdAngle = Literal["pain_point", "social_proof", "urgency_offer"]
REQUIRED_AD_ANGLES: tuple[AdAngle, ...] = ("pain_point", "social_proof", "urgency_offer")

CtaCode = Literal[
    "SHOP_NOW", "LEARN_MORE", "SIGN_UP", "BOOK_NOW", "GET_OFFER",
    "ORDER_NOW", "CONTACT_US", "DOWNLOAD", "SUBSCRIBE", "APPLY_NOW",
]
MediaTool = Literal["flux", "midjourney", "heygen", "elevenlabs"]
Platform = Literal["instagram", "facebook", "tiktok", "linkedin", "x", "youtube"]


# ---------------------------------------------------------------------------
# Girdi
# ---------------------------------------------------------------------------
class CreativeBrief(BaseModel):
    """Bir üretim talebinin brief'i (M1 strateji çıktısından veya manuel)."""

    objective: Literal["sales", "leads", "traffic", "engagement", "awareness"] = "sales"
    theme: str = Field(min_length=3, description="İçerik teması / kampanya fikri")
    product_focus: str | None = None
    audience_segment: str | None = None
    offer_id: str | None = None
    platforms: list[Platform] = Field(default_factory=lambda: ["instagram", "facebook"])
    notes: str | None = None
    campaign_id: uuid.UUID | None = None
    strategy_report_id: uuid.UUID | None = None
    parent_creative_id: uuid.UUID | None = None


# ---------------------------------------------------------------------------
# LLM çıktıları
# ---------------------------------------------------------------------------
class MediaPrompt(BaseModel):
    tool: MediaTool
    purpose: str = Field(description="Bu varlık ne için: ör. 'kapak görseli', 'seslendirme'")
    prompt: str = Field(description="Araca doğrudan verilecek prompt (görseller için İngilizce)")
    aspect_ratio: str | None = Field(default=None, description="ör. 9:16, 1:1, 4:5")
    duration_seconds: int | None = None


class AdCopyVariant(BaseModel):
    angle: AdAngle
    hook: str = Field(description="İlk 1-2 saniyede / ilk satırda dikkat çeken cümle")
    headline: str
    primary_text: str
    description: str
    cta: CtaCode
    rationale: str = Field(description="Bu açının bu kitleye neden işleyeceği (iç not)")


class AdCopySet(BaseModel):
    variants: list[AdCopyVariant]


class ReelScene(BaseModel):
    time_range: str = Field(description="ör. 0-3s")
    visual: str
    voiceover: str
    on_screen_text: str


class ReelScript(BaseModel):
    title: str
    hook: str
    scenes: list[ReelScene]
    caption: str
    hashtags: list[str]
    cta: CtaCode
    music_mood: str
    media_prompts: list[MediaPrompt]


class CarouselSlide(BaseModel):
    index: int
    headline: str
    body: str
    visual_brief: str


class CarouselPost(BaseModel):
    slides: list[CarouselSlide]
    caption: str
    hashtags: list[str]
    cta: CtaCode
    media_prompts: list[MediaPrompt]


class StaticImageBrief(BaseModel):
    concept: str
    headline_overlay: str
    visual_description: str
    composition: str
    color_notes: str
    caption: str
    hashtags: list[str]
    cta: CtaCode
    media_prompts: list[MediaPrompt]


class TextPost(BaseModel):
    body: str
    hashtags: list[str]
    cta: CtaCode


class ToneReview(BaseModel):
    score: int = Field(description="0-10, marka tonuna uygunluk")
    on_brand: bool
    issues: list[str]
    policy_concerns: list[str] = Field(
        default_factory=list,
        description="Reklam politikası açısından şüpheli ifadeler (kişisel özellik ima eden, yanıltıcı vb.)",
    )


class RepairedAdCopyVariant(BaseModel):
    """Uyumluluk ihlallerinden sonra düzeltilmiş tek varyasyon."""

    variant: AdCopyVariant
    changes: list[str]

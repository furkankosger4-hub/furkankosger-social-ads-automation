"""M3 yorum/DM sınıflandırma şeması."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

Intent = Literal["purchase_intent", "support_request", "complaint", "question", "praise", "spam", "other"]


class IntentClassification(BaseModel):
    intent: Intent
    confidence: float = Field(ge=0, le=1)
    sentiment: float = Field(ge=-1, le=1, description="-1 çok olumsuz, 1 çok olumlu")
    is_sensitive: bool = Field(description="Hukuki, sağlık, kişisel veri, iade/para, tehdit, basın vb.")
    sensitive_reasons: list[str] = Field(default_factory=list)
    summary: str = Field(description="Tek cümlelik Türkçe özet (insan ekip için)")
    suggested_reply: str | None = Field(default=None, description="Marka tonunda kısa yanıt taslağı (yoksa null)")

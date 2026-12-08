"""Creative satırı <-> denetlenecek metin dönüşümleri."""

from __future__ import annotations

from typing import Any

from app.agents.creative.compliance import CreativeText
from app.db.enums import CreativeType
from app.db.models import Creative

AD_EDITABLE_FIELDS = ("hook", "headline", "primary_text", "description", "cta")


def creative_fields(
    creative_type: CreativeType,
    *,
    hook: str | None,
    headline: str | None,
    primary_text: str | None,
    description: str | None,
    content: dict[str, Any],
) -> dict[str, str]:
    fields: dict[str, str] = {
        "hook": hook or "",
        "headline": headline or "",
        "primary_text": primary_text or "",
        "description": description or "",
    }
    for i, scene in enumerate(content.get("scenes", []) or [], start=1):
        fields[f"scenes[{i}].voiceover"] = scene.get("voiceover", "")
        fields[f"scenes[{i}].on_screen_text"] = scene.get("on_screen_text", "")
    for slide in content.get("slides", []) or []:
        idx = slide.get("index", "?")
        fields[f"slides[{idx}].headline"] = slide.get("headline", "")
        fields[f"slides[{idx}].body"] = slide.get("body", "")
    return fields


def creative_to_text(creative: Creative, overrides: dict[str, Any] | None = None) -> CreativeText:
    data: dict[str, Any] = {
        "hook": creative.hook, "headline": creative.headline, "primary_text": creative.primary_text,
        "description": creative.description, "content": dict(creative.content or {}),
    }
    if overrides:
        for k, v in overrides.items():
            if k == "content" and isinstance(v, dict):
                data["content"] = {**data["content"], **v}
            elif k in data:
                data[k] = v
    is_ad = creative.creative_type == CreativeType.AD_COPY
    return CreativeText(
        fields=creative_fields(creative.creative_type, hook=data["hook"], headline=data["headline"],
                               primary_text=data["primary_text"], description=data["description"],
                               content=data["content"]),
        hashtags=list(data["content"].get("hashtags", []) or []),
        is_ad=is_ad,
        platforms=list(creative.target_platforms or []),
        caption_field=None if is_ad else "primary_text",
        required_fields=("headline", "primary_text") if is_ad else ("primary_text",),
    )

"""İçerik & kreatif üretim ajanı (Modül 2).

Akış (her format için):
  brief -> LLM (yapılandırılmış çıktı) -> uyumluluk denetimi
        -> başarısızsa ihlallerle 1 kez düzeltme denemesi -> tekrar denetim
        -> creatives tablosuna kayıt
        -> geçen / incelenmesi gereken her kreatif için onay talebi (PUBLISH_CREATIVE)
        -> başarısız kalanlar 'draft' + audit (BLOCKED), onaya gönderilmez
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from collections.abc import Callable
from typing import Any, TypeVar, get_args

from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.agents.creative import prompts
from app.agents.creative.compliance import ComplianceChecker, ComplianceReport, CreativeText
from app.agents.creative.schemas import (
    REQUIRED_AD_ANGLES,
    AdCopySet,
    AdCopyVariant,
    CarouselPost,
    CreativeBrief,
    CtaCode,
    ReelScript,
    RepairedAdCopyVariant,
    StaticImageBrief,
    TextPost,
)
from app.agents.creative.texts import AD_EDITABLE_FIELDS, creative_fields, creative_to_text
from app.core.brand import BrandConfig
from app.core.config import Settings
from app.db.enums import (
    ActorType,
    ApprovalActionType,
    AuditOutcome,
    ComplianceStatus,
    CreativeAngle,
    CreativeStatus,
    CreativeType,
    RiskLevel,
)
from app.db.models import ApprovalRequest, Creative
from app.llm.client import LLMClient
from app.safety.approvals import ApprovalEditRejectedError, ApprovalService
from app.safety.audit import record_audit, to_jsonable

AGENT_ID = "creative_agent"
MAX_REPAIR_ATTEMPTS = 1
ANGLE_LABELS_TR = {"pain_point": "Acı Noktası", "social_proof": "Sosyal Kanıt", "urgency_offer": "Aciliyet/Teklif",
                   "educational": "Eğitici", "other": "Diğer"}
TYPE_LABELS_TR = {CreativeType.AD_COPY: "Reklam metni", CreativeType.REEL_SCRIPT: "Reels/TikTok senaryosu",
                  CreativeType.CAROUSEL: "Carousel", CreativeType.STATIC_IMAGE: "Statik görsel brief'i",
                  CreativeType.TEXT_POST: "Metin gönderisi", CreativeType.VIDEO: "Video"}
VALID_CTAS = set(get_args(CtaCode))

M = TypeVar("M", bound=BaseModel)


class GenerationError(RuntimeError):
    """LLM çıktısı gerekli yapıyı/açıları sağlamadığında."""


@dataclass
class GenerationResult:
    variant_group: uuid.UUID
    creatives: list[Creative] = field(default_factory=list)
    approvals: list[ApprovalRequest] = field(default_factory=list)
    blocked: list[Creative] = field(default_factory=list)
    model: str = ""


@dataclass
class _Draft:
    """Kalıcı hâle getirilmeden önceki kreatif alanları."""

    creative_type: CreativeType
    angle: CreativeAngle
    hook: str | None
    headline: str | None
    primary_text: str | None
    description: str | None
    cta: str | None
    content: dict[str, Any]
    media_prompts: list[dict[str, Any]]

    def text(self, platforms: list[str]) -> CreativeText:
        is_ad = self.creative_type == CreativeType.AD_COPY
        return CreativeText(
            fields=creative_fields(self.creative_type, hook=self.hook, headline=self.headline,
                                   primary_text=self.primary_text, description=self.description,
                                   content=self.content),
            hashtags=list(self.content.get("hashtags", [])),
            is_ad=is_ad, platforms=platforms,
            caption_field=None if is_ad else "primary_text",
            required_fields=("headline", "primary_text") if is_ad else ("primary_text",),
        )


# ---------------------------------------------------------------------------
# LLM çıktısı -> taslak dönüşümleri
# ---------------------------------------------------------------------------
def _from_ad_variant(v: AdCopyVariant) -> _Draft:
    return _Draft(CreativeType.AD_COPY, CreativeAngle(v.angle), v.hook, v.headline, v.primary_text,
                  v.description, v.cta, {"rationale": v.rationale}, [])


def _from_reel(r: ReelScript) -> _Draft:
    return _Draft(CreativeType.REEL_SCRIPT, CreativeAngle.OTHER, r.hook, r.title, r.caption, None, r.cta,
                  {"scenes": [s.model_dump() for s in r.scenes], "hashtags": r.hashtags, "music_mood": r.music_mood},
                  [m.model_dump() for m in r.media_prompts])


def _from_carousel(c: CarouselPost) -> _Draft:
    slides = sorted(c.slides, key=lambda s: s.index)
    return _Draft(CreativeType.CAROUSEL, CreativeAngle.EDUCATIONAL, slides[0].headline if slides else None,
                  slides[0].headline if slides else None, c.caption, None, c.cta,
                  {"slides": [s.model_dump() for s in slides], "hashtags": c.hashtags},
                  [m.model_dump() for m in c.media_prompts])


def _from_static(s: StaticImageBrief) -> _Draft:
    return _Draft(CreativeType.STATIC_IMAGE, CreativeAngle.OTHER, None, s.headline_overlay, s.caption, None, s.cta,
                  {"concept": s.concept, "visual_description": s.visual_description, "composition": s.composition,
                   "color_notes": s.color_notes, "hashtags": s.hashtags},
                  [m.model_dump() for m in s.media_prompts])


def _from_text_post(t: TextPost) -> _Draft:
    return _Draft(CreativeType.TEXT_POST, CreativeAngle.OTHER, None, None, t.body, None, t.cta,
                  {"hashtags": t.hashtags}, [])


# ---------------------------------------------------------------------------
class CreativeGenerator:
    def __init__(
        self,
        session: Session,
        settings: Settings,
        brand: BrandConfig,
        llm: LLMClient,
        checker: ComplianceChecker,
        approvals: ApprovalService,
    ) -> None:
        self.session = session
        self.settings = settings
        self.brand = brand
        self.llm = llm
        self.checker = checker
        self.approvals = approvals
        self._system = prompts.build_system_prompt(brand)
        approvals.register(ApprovalActionType.PUBLISH_CREATIVE, CreativeApprovalHandler(checker))

    # --- Reklam metni A/B/C -------------------------------------------------
    def generate_ad_copy(self, brief: CreativeBrief) -> GenerationResult:
        correlation_id = uuid.uuid4()
        prompt = prompts.ad_copy_prompt(brief, self.brand)
        res = self.llm.generate(task="creative.ad_copy", system=self._system, prompt=prompt, output_type=AdCopySet)
        by_angle = self._pick_angles(res.output)
        if len(by_angle) < len(REQUIRED_AD_ANGLES):
            missing = [a for a in REQUIRED_AD_ANGLES if a not in by_angle]
            retry_prompt = prompt + f"\n\nÖnceki denemede şu açılar eksikti: {', '.join(missing)}. Üç açının hepsini üret."
            res = self.llm.generate(task="creative.ad_copy.retry", system=self._system, prompt=retry_prompt,
                                    output_type=AdCopySet)
            by_angle = self._pick_angles(res.output)
            if len(by_angle) < len(REQUIRED_AD_ANGLES):
                raise GenerationError(f"LLM gerekli açıları üretmedi: {sorted(set(REQUIRED_AD_ANGLES) - set(by_angle))}")

        result = GenerationResult(variant_group=uuid.uuid4(), model=res.model)
        for label, angle in zip("ABC", REQUIRED_AD_ANGLES, strict=True):
            draft = _from_ad_variant(by_angle[angle])
            draft, report, history = self._check_and_repair(
                draft, brief, repair=lambda d, rep, a=angle: self._repair_ad_variant(d, a, rep)
            )
            self._persist(result, draft, report, history, brief, label, correlation_id)
        return result

    @staticmethod
    def _pick_angles(out: AdCopySet) -> dict[str, AdCopyVariant]:
        picked: dict[str, AdCopyVariant] = {}
        for v in out.variants:
            picked.setdefault(v.angle, v)
        return picked

    def _repair_ad_variant(self, draft: _Draft, angle: str, report: ComplianceReport) -> _Draft:
        variant = AdCopyVariant(angle=angle, hook=draft.hook or "", headline=draft.headline or "",  # type: ignore[arg-type]
                                primary_text=draft.primary_text or "", description=draft.description or "",
                                cta=draft.cta if draft.cta in VALID_CTAS else "LEARN_MORE",  # type: ignore[arg-type]
                                rationale=draft.content.get("rationale", ""))
        violations = [v.model_dump() for v in report.violations if v.severity != "info"]
        res = self.llm.generate(
            task="creative.ad_copy.repair", system=self._system,
            prompt=prompts.repair_prompt(variant.model_dump_json(indent=2), angle, violations),
            output_type=RepairedAdCopyVariant,
        )
        fixed = res.output.variant
        if fixed.angle != angle:
            fixed = fixed.model_copy(update={"angle": angle})
        repaired = _from_ad_variant(fixed)
        repaired.content["repair_changes"] = res.output.changes
        return repaired

    # --- Tekil formatlar ---------------------------------------------------
    def generate_reel_script(self, brief: CreativeBrief) -> GenerationResult:
        return self._single(brief, "creative.reel_script", prompts.reel_prompt(brief, self.brand), ReelScript, _from_reel)

    def generate_carousel(self, brief: CreativeBrief) -> GenerationResult:
        return self._single(brief, "creative.carousel", prompts.carousel_prompt(brief, self.brand), CarouselPost,
                            _from_carousel)

    def generate_static_image_brief(self, brief: CreativeBrief) -> GenerationResult:
        return self._single(brief, "creative.static_image", prompts.static_prompt(brief, self.brand), StaticImageBrief,
                            _from_static)

    def generate_text_post(self, brief: CreativeBrief, platform: str) -> GenerationResult:
        b = brief.model_copy(update={"platforms": [platform]})
        return self._single(b, "creative.text_post", prompts.text_post_prompt(b, self.brand, platform), TextPost,
                            _from_text_post)

    def _single(self, brief: CreativeBrief, task: str, prompt: str, output_type: type[M],
                convert: Any) -> GenerationResult:
        correlation_id = uuid.uuid4()
        res = self.llm.generate(task=task, system=self._system, prompt=prompt, output_type=output_type)

        def repair(draft: _Draft, report: ComplianceReport) -> _Draft:
            issues = "\n".join(f"- [{v.code}] {v.field}: {v.message}" for v in report.violations if v.severity != "info")
            fixed = self.llm.generate(
                task=task + ".repair", system=self._system,
                prompt=prompt + f"\n\nÖnceki taslak denetimden geçemedi. Şu ihlalleri gidererek yeniden yaz:\n{issues}",
                output_type=output_type,
            )
            return convert(fixed.output)

        result = GenerationResult(variant_group=uuid.uuid4(), model=res.model)
        draft, report, history = self._check_and_repair(convert(res.output), brief, repair=repair)
        self._persist(result, draft, report, history, brief, "A", correlation_id)
        return result

    # --- Ortak -------------------------------------------------------------
    def _check_and_repair(self, draft: _Draft, brief: CreativeBrief, repair: Any
                          ) -> tuple[_Draft, ComplianceReport, list[dict[str, Any]]]:
        report = self.checker.check(draft.text(list(brief.platforms)))
        history: list[dict[str, Any]] = []
        attempts = 0
        while report.status == "failed" and attempts < MAX_REPAIR_ATTEMPTS:
            attempts += 1
            history.append({"attempt": attempts, "violations": [v.model_dump() for v in report.errors]})
            draft = repair(draft, report)
            report = self.checker.check(draft.text(list(brief.platforms)))
        return draft, report, history

    def _persist(self, result: GenerationResult, draft: _Draft, report: ComplianceReport,
                 history: list[dict[str, Any]], brief: CreativeBrief, label: str, correlation_id: uuid.UUID) -> None:
        compliance = ComplianceStatus(report.status)
        creative = Creative(
            campaign_id=brief.campaign_id,
            strategy_report_id=brief.strategy_report_id,
            parent_creative_id=brief.parent_creative_id,
            creative_type=draft.creative_type,
            angle=draft.angle,
            target_platforms=list(brief.platforms),
            variant_group=result.variant_group,
            variant_label=label,
            hook=draft.hook,
            headline=draft.headline,
            primary_text=draft.primary_text,
            description=draft.description,
            cta=draft.cta,
            content=to_jsonable(draft.content),
            media_prompts=to_jsonable(draft.media_prompts),
            language=self.brand.brand.language,
            compliance_status=compliance,
            compliance_report=to_jsonable({**report.model_dump(mode="json"), "repair_history": history}),
            status=CreativeStatus.DRAFT,
            generated_by=result.model,
            generation_params={"brief": brief.model_dump(mode="json"), "model": result.model},
        )
        self.session.add(creative)
        self.session.flush()
        result.creatives.append(creative)

        if compliance == ComplianceStatus.FAILED:
            result.blocked.append(creative)
            record_audit(
                self.session, actor_type=ActorType.AGENT, actor_id=AGENT_ID, action="creative.generated",
                outcome=AuditOutcome.BLOCKED, dry_run=self.settings.dry_run,
                reason="Uyumluluk denetimi düzeltme denemesinden sonra da başarısız; onaya gönderilmedi.",
                inputs={"errors": [v.model_dump() for v in report.errors], "repair_attempts": len(history)},
                entity_type="creative", entity_id=creative.id, correlation_id=correlation_id,
            )
            return

        creative.status = CreativeStatus.PENDING_APPROVAL
        submitted = self.approvals.submit(
            action_type=ApprovalActionType.PUBLISH_CREATIVE,
            risk_level=RiskLevel.MEDIUM if compliance == ComplianceStatus.PASSED else RiskLevel.HIGH,
            title=f"{TYPE_LABELS_TR[creative.creative_type]} {label} · {ANGLE_LABELS_TR[creative.angle.value]}",
            summary=approval_summary(creative, report) + (
                "\n\n⚠️ YORGUNLUK VARYASYONU: Onaylarsanız bu metin, ebeveyn kreatifin bulunduğu AKTİF reklam "
                "setlerine yeni reklam olarak eklenip yayına alınır ve yorgun reklam duraklatılır. Bütçe değişmez."
                if creative.parent_creative_id else ""),
            target_type="creative",
            target_id=creative.id,
            payload={"creative_id": creative.id, "compliance_status": compliance.value},
            rationale={"angle_rationale": draft.content.get("rationale"),
                       "warnings": [v.model_dump() for v in report.warnings]},
            requested_by=AGENT_ID,
            idempotency_key=f"creative:{creative.id}:publish",
            correlation_id=correlation_id,
        )
        result.approvals.append(submitted.request)
        record_audit(
            self.session, actor_type=ActorType.AGENT, actor_id=AGENT_ID, action="creative.generated",
            outcome=AuditOutcome.QUEUED_FOR_APPROVAL, dry_run=self.settings.dry_run,
            reason=f"Kreatif üretildi, uyumluluk: {compliance.value}; onay kuyruğuna alındı.",
            inputs={"variant": label, "angle": creative.angle.value, "warnings": len(report.warnings),
                    "repair_attempts": len(history), "model": result.model},
            entity_type="creative", entity_id=creative.id, correlation_id=correlation_id,
            approval_id=submitted.request.id,
        )


def approval_summary(creative: Creative, report: ComplianceReport) -> str:
    lines = [f"Format: {TYPE_LABELS_TR[creative.creative_type]} · Platform: {', '.join(creative.target_platforms)}"]
    if creative.hook:
        lines.append(f"Hook: {creative.hook}")
    if creative.headline:
        lines.append(f"Başlık: {creative.headline}")
    if creative.primary_text:
        lines.append(f"Metin: {creative.primary_text}")
    if creative.cta:
        lines.append(f"CTA: {creative.cta}")
    status_tr = {"passed": "✅ geçti", "needs_review": "⚠️ inceleme gerekli", "failed": "❌ başarısız"}
    lines.append(f"Uyumluluk: {status_tr[report.status]}")
    for v in report.violations:
        if v.severity != "info":
            lines.append(f"  • [{v.code}] {v.message}" + (f" («{v.match}»)" if v.match else ""))
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Onay işleyicisi
# ---------------------------------------------------------------------------
class CreativeApprovalHandler:
    """PUBLISH_CREATIVE: onay -> kreatif 'approved'; ret -> 'rejected'; düzenle -> yeniden denetim."""

    def __init__(self, checker: ComplianceChecker,
                 after_approve: Callable[[Session, Creative, str, ApprovalRequest], dict[str, Any]] | None = None
                 ) -> None:
        self.checker = checker
        # Yorgunluk varyasyonları (parent_creative_id dolu) için rotasyon kancası; runtime bağlar.
        self.after_approve = after_approve

    def _creative(self, session: Session, request: ApprovalRequest) -> Creative:
        creative = session.get(Creative, request.target_id, with_for_update=True)
        if creative is None:
            raise ApprovalEditRejectedError("Kreatif bulunamadı.")
        return creative

    def validate_edit(self, session: Session, request: ApprovalRequest, edited: dict[str, Any]) -> dict[str, Any]:
        changes = edited.get("changes", edited)
        unknown = set(changes) - set(AD_EDITABLE_FIELDS) - {"content"}
        if unknown:
            raise ApprovalEditRejectedError(f"Düzenlenemeyen alanlar: {sorted(unknown)}")
        if "cta" in changes and changes["cta"] not in VALID_CTAS:
            raise ApprovalEditRejectedError(f"Geçersiz CTA: {changes['cta']}")
        if "content" in changes and not isinstance(changes["content"], dict):
            raise ApprovalEditRejectedError("content bir nesne olmalı.")
        creative = self._creative(session, request)
        report = self.checker.check(creative_to_text(creative, changes))
        if report.status == "failed":
            raise ApprovalEditRejectedError(
                "Düzenlenen metin uyumluluk denetiminden geçmedi.",
                {"violations": [v.model_dump() for v in report.errors]},
            )
        return {"creative_id": str(creative.id), "changes": changes, "compliance": report.model_dump(mode="json")}

    def on_approved(self, session: Session, request: ApprovalRequest, payload: dict[str, Any],
                    actor: str) -> dict[str, Any]:
        creative = self._creative(session, request)
        if creative.status != CreativeStatus.PENDING_APPROVAL:
            raise RuntimeError(f"Kreatif onay beklemiyor (durum: {creative.status.value}).")
        report = dict(creative.compliance_report or {})
        if "changes" in payload:
            changes = payload["changes"]
            for k in AD_EDITABLE_FIELDS:
                if k in changes:
                    setattr(creative, k, changes[k])
            if "content" in changes:
                creative.content = {**(creative.content or {}), **changes["content"]}
            report = {**payload["compliance"], "edited_by": actor, "previous": report}
            creative.compliance_status = ComplianceStatus(payload["compliance"]["status"])
        if creative.compliance_status == ComplianceStatus.FAILED:
            raise RuntimeError("Uyumluluk denetiminden geçmemiş kreatif onaylanamaz.")
        if creative.compliance_status == ComplianceStatus.NEEDS_REVIEW:
            report["human_override"] = {"by": actor, "warnings_acknowledged": True}
        creative.compliance_status = ComplianceStatus.PASSED
        creative.compliance_report = to_jsonable(report)
        creative.status = CreativeStatus.APPROVED
        session.flush()
        result = {"creative_id": str(creative.id), "creative_status": creative.status.value,
                  "edited": "changes" in payload,
                  "human_override": "human_override" in report}
        if creative.parent_creative_id is not None and self.after_approve is not None:
            result["rotation"] = self.after_approve(session, creative, actor, request)
        return result

    def on_rejected(self, session: Session, request: ApprovalRequest, actor: str, note: str | None) -> None:
        creative = self._creative(session, request)
        creative.status = CreativeStatus.REJECTED
        session.flush()


__all__ = ["CreativeApprovalHandler", "CreativeGenerator", "GenerationError", "GenerationResult"]

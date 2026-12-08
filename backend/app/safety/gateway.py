"""Aksiyon geçidi (Action Gateway): reklam platformuna giden TÜM yazma işlemlerinin tek çıkışı.

Her aksiyon şu sırayla ilerler:
    doğrulama → hard-cap → risk/onay yönlendirmesi → yürütme (DRY_RUN'da simülasyon) → DB → audit

Yönlendirme matrisi:
| Aksiyon                         | Hard-cap | İnsan onayı                                   |
|---------------------------------|----------|-----------------------------------------------|
| Kampanyayı PAUSED olarak kur    | —        | Hayır (harcama yaratmaz)                      |
| Yayına alma (PAUSED → ACTIVE)   | Evet ×2  | HER ZAMAN (talepte ve yürütmede kontrol)      |
| Bütçe artışı ≤ %20, 24 saatte 1 | Evet     | Hayır (kural motoru, otomatik)                |
| Bütçe artışı > %20 / manuel     | Evet ×2  | Evet                                          |
| Bütçe azaltma                   | —        | Hayır                                         |
| Duraklatma                      | —        | Hayır (zarar kesme her zaman serbest)         |
| Acil durdurma (tavan eşiği)     | —        | Hayır; sonradan bildirim (Aşama 4)            |
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.http import PlatformError
from app.db.enums import (
    ActorType,
    ApprovalActionType,
    ApprovalStatus,
    AuditOutcome,
    ComplianceStatus,
    CreativeStatus,
    EntityStatus,
    RiskLevel,
)
from app.db.models import Ad, AdSet, ApprovalRequest, Campaign, Creative
from app.integrations.ads.base import AdPlatformClient, AdSetSpec, AdSpec, CampaignSpec, Level
from app.integrations.ads.factory import get_ad_platform
from app.safety.approvals import ApprovalEditRejectedError, ApprovalService
from app.safety.audit import record_audit
from app.safety.hard_cap import BudgetChange, HardCapDecision, HardCapGuard
from app.integrations.storage import public_media
from app.utils.utm import UtmError, apply_utm, build_utm, url_tags

log = logging.getLogger(__name__)

GATEWAY_ID = "action_gateway"
Q2 = Decimal("0.01")
Outcome = Literal["executed", "simulated", "queued_for_approval", "blocked", "skipped", "failed"]


@dataclass
class ActionResult:
    outcome: Outcome
    reason: str
    approval: ApprovalRequest | None = None
    hard_cap: HardCapDecision | None = None
    details: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.outcome in ("executed", "simulated", "queued_for_approval", "skipped")


@dataclass
class Actor:
    type: ActorType
    id: str
    rule_id: uuid.UUID | None = None
    correlation_id: uuid.UUID | None = None


SYSTEM_ACTOR = Actor(ActorType.SYSTEM, GATEWAY_ID)


def _money(value: Any) -> Decimal:
    try:
        amount = Decimal(str(value)).quantize(Q2)
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"Geçersiz tutar: {value!r}") from exc
    if amount <= 0:
        raise ValueError(f"Tutar pozitif olmalı: {amount}")
    return amount


def _level_of(entity: Campaign | AdSet | Ad) -> Level:
    return "campaign" if isinstance(entity, Campaign) else "ad_set" if isinstance(entity, AdSet) else "ad"


class ActionGateway:
    def __init__(
        self,
        session: Session,
        settings: Settings,
        approvals: ApprovalService,
        platform_factory: Callable[[str], AdPlatformClient] | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.session = session
        self.settings = settings
        self.approvals = approvals
        self.now = now
        self._factory = platform_factory or (lambda p: get_ad_platform(settings, p))
        self._clients: dict[str, AdPlatformClient] = {}
        self.guard = HardCapGuard(session, settings, now)
        approvals.register(ApprovalActionType.LAUNCH_CAMPAIGN, LaunchApprovalHandler(self))
        approvals.register(ApprovalActionType.BUDGET_INCREASE, BudgetIncreaseApprovalHandler(self))
        approvals.register(ApprovalActionType.PAUSE_ENTITY, PauseApprovalHandler(self))

    # ------------------------------------------------------------------
    def client(self, platform: str) -> AdPlatformClient:
        if platform not in self._clients:
            self._clients[platform] = self._factory(platform)
        return self._clients[platform]

    def _simulated(self, client: AdPlatformClient) -> bool:
        return self.settings.dry_run or client.is_simulated

    def _audit(self, actor: Actor, action: str, outcome: AuditOutcome, reason: str, entity: Any = None,
               **kw: Any) -> None:
        record_audit(
            self.session, actor_type=actor.type, actor_id=actor.id, action=action, outcome=outcome,
            dry_run=self.settings.dry_run, reason=reason, rule_id=actor.rule_id,
            correlation_id=actor.correlation_id,
            entity_type=_level_of(entity) if entity is not None else kw.pop("entity_type", None),
            entity_id=entity.id if entity is not None else kw.pop("entity_id", None),
            platform=getattr(entity, "platform", None) and entity.platform.value, **kw,
        )

    # ------------------------------------------------------------------
    # 1) PAUSED kurulum
    # ------------------------------------------------------------------
    def push_paused(self, campaign: Campaign, actor: Actor = SYSTEM_ACTOR) -> ActionResult:
        """Kampanya/reklam seti/reklamları platformda PAUSED olarak oluşturur. İdempotenttir:
        external_id'si olan varlıklar atlanır (yarıda kalan bir kurulum yeniden denenebilir)."""
        if campaign.status not in (EntityStatus.DRAFT, EntityStatus.PAUSED):
            return ActionResult("skipped", f"Kampanya durumu {campaign.status.value}; kurulum yapılmaz.")
        problems = self._validate_bundle(campaign)
        if problems:
            self._audit(actor, "campaign.push_paused", AuditOutcome.BLOCKED, "Doğrulama başarısız", campaign,
                        inputs={"problems": problems})
            return ActionResult("blocked", "; ".join(problems), details={"problems": problems})

        client = self.client(campaign.platform.value)
        created: dict[str, list[str]] = {"campaign": [], "ad_set": [], "ad": []}
        try:
            if not campaign.external_id:
                campaign.external_id = client.create_campaign(CampaignSpec(
                    campaign.name, campaign.objective.value, campaign.daily_budget,
                    list((campaign.extra or {}).get("special_ad_categories", []))))
                created["campaign"].append(campaign.external_id)
            campaign.status = EntityStatus.PAUSED
            for ad_set in campaign.ad_sets:
                if not ad_set.external_id:
                    ad_set.external_id = client.create_ad_set(AdSetSpec(
                        campaign.external_id, ad_set.name, ad_set.daily_budget, dict(ad_set.targeting or {}),
                        ad_set.optimization_goal or "conversions", ad_set.start_at, ad_set.end_at))
                    created["ad_set"].append(ad_set.external_id)
                ad_set.status = EntityStatus.PAUSED
                for ad in ad_set.ads:
                    if not ad.external_id:
                        c = ad.creative
                        media = next(iter(public_media(c.assets)), None)
                        res = client.create_ad(AdSpec(
                            ad_set.external_id, ad.name, c.headline or "", c.primary_text or "", c.description,
                            c.cta or "LEARN_MORE", ad.destination_url, url_tags(campaign.platform.value, {}),
                            media and media["url"],
                            media and ("video" if str(media.get("content_type", "")).startswith("video") else "image"),
                        ))
                        ad.external_id, ad.external_creative_id = res.ad_id, res.creative_id
                        created["ad"].append(res.ad_id)
                    ad.status = EntityStatus.PAUSED
            self.session.flush()
        except (PlatformError, ValueError) as exc:
            self.session.flush()  # oluşturulabilenlerin external_id'leri yeniden deneme için saklanır
            self._audit(actor, "campaign.push_paused", AuditOutcome.FAILURE, "Platforma kurulum yarıda kaldı",
                        campaign, response={"created": created}, error=str(exc))
            return ActionResult("failed", str(exc), details={"created": created})
        simulated = self._simulated(client)
        self._audit(actor, "campaign.push_paused", AuditOutcome.SIMULATED if simulated else AuditOutcome.SUCCESS,
                    "Kampanya PAUSED olarak kuruldu; yayına alma insan onayı gerektirir.", campaign,
                    response={"created": created})
        return ActionResult("simulated" if simulated else "executed", "PAUSED kuruldu", details={"created": created})

    def _validate_bundle(self, campaign: Campaign) -> list[str]:
        problems = []
        if campaign.currency != self.settings.currency:
            problems.append(f"Para birimi {campaign.currency} ≠ {self.settings.currency}")
        if campaign.platform.value not in self.settings.enabled_ad_platforms:
            problems.append(f"{campaign.platform.value} etkin değil")
        if not campaign.ad_sets:
            problems.append("Reklam seti yok")
        for s in campaign.ad_sets:
            if s.daily_budget is None and s.lifetime_budget is None and campaign.daily_budget is None:
                problems.append(f"'{s.name}' için bütçe yok")
            if not s.ads:
                problems.append(f"'{s.name}' içinde reklam yok")
            for ad in s.ads:
                c = ad.creative
                if c.status not in (CreativeStatus.APPROVED, CreativeStatus.LIVE) or \
                        c.compliance_status != ComplianceStatus.PASSED:
                    problems.append(f"Kreatif {c.variant_label} onaylı/uyumlu değil ({c.status.value})")
                if not ad.destination_url.startswith("https://"):
                    problems.append(f"'{ad.name}' hedef URL'i https değil")
        return problems

    # ------------------------------------------------------------------
    # 2) Yayına alma (her zaman onaylı)
    # ------------------------------------------------------------------
    def request_launch(self, campaign: Campaign, actor: Actor, rationale: dict[str, Any] | None = None
                       ) -> ActionResult:
        if campaign.status != EntityStatus.PAUSED or not campaign.external_id:
            return ActionResult("skipped", f"Yalnızca platformda PAUSED kampanya yayına alınabilir "
                                           f"(durum: {campaign.status.value}).")
        pending = self.session.execute(select(ApprovalRequest).where(
            ApprovalRequest.target_id == campaign.id,
            ApprovalRequest.action_type == ApprovalActionType.LAUNCH_CAMPAIGN,
            ApprovalRequest.status == ApprovalStatus.PENDING,
        )).scalar_one_or_none()
        if pending is not None:
            return ActionResult("queued_for_approval", "Zaten bekleyen bir yayına alma talebi var.", pending)

        decision = self.guard.check(BudgetChange(activate_campaigns={campaign.id}))
        if not decision.allowed:
            self._audit(actor, "campaign.launch.request", AuditOutcome.BLOCKED, decision.reason, campaign,
                        inputs={"hard_cap": decision.as_dict()})
            return ActionResult("blocked", decision.reason, hard_cap=decision)

        attempt = self.session.execute(select(func.count()).select_from(ApprovalRequest).where(
            ApprovalRequest.target_id == campaign.id,
            ApprovalRequest.action_type == ApprovalActionType.LAUNCH_CAMPAIGN)).scalar_one() + 1
        delta = decision.projected_daily_after - decision.projected_daily_before
        submitted = self.approvals.submit(
            action_type=ApprovalActionType.LAUNCH_CAMPAIGN,
            risk_level=RiskLevel.HIGH,
            title=f"Yayına al: {campaign.name} ({campaign.platform.value})",
            summary=self._launch_summary(campaign, decision),
            target_type="campaign", target_id=campaign.id,
            payload={"campaign_id": campaign.id,
                     "ad_set_budgets": {str(s.id): s.daily_budget for s in campaign.ad_sets}},
            rationale={**(rationale or {}), "hard_cap": decision.as_dict()},
            estimated_daily_spend_delta=delta,
            requested_by=actor.id,
            idempotency_key=f"campaign:{campaign.id}:launch:{attempt}",
            correlation_id=actor.correlation_id,
        )
        return ActionResult("queued_for_approval", "Yayına alma insan onayına gönderildi.", submitted.request,
                            decision)

    def _launch_summary(self, campaign: Campaign, d: HardCapDecision) -> str:
        cur = self.settings.currency
        lines = [f"Platform: {campaign.platform.value} · Hedef: {campaign.objective.value}"]
        if campaign.hypothesis:
            lines.append(f"Hipotez: {campaign.hypothesis}")
        for s in campaign.ad_sets:
            budget = f"{s.daily_budget} {cur}/gün" if s.daily_budget is not None else "kampanya bütçesi"
            lines.append(f"• {s.name}: {budget}, {len(s.ads)} reklam "
                         f"({', '.join(a.creative.variant_label for a in s.ads)})")
        lines.append(f"Öngörülen günlük toplam: {d.projected_daily_before} → {d.projected_daily_after} {cur} "
                     f"(tavan {d.daily_cap})")
        lines.append(f"Bu ay harcanan: {d.spent_month} / {d.monthly_cap} {cur}")
        lines += [f"⚠️ {w}" for w in d.warnings]
        if self.settings.dry_run:
            lines.append("DRY_RUN: onaylansa da gerçek harcama yapılmaz.")
        return "\n".join(lines)

    def activate(self, campaign: Campaign, actor: Actor, budget_overrides: dict[uuid.UUID, Decimal] | None = None,
                 approval_id: uuid.UUID | None = None) -> dict[str, Any]:
        """Onay sonrası yürütme (yalnızca LaunchApprovalHandler çağırır). Hard-cap yeniden denetlenir."""
        if campaign.status != EntityStatus.PAUSED:
            raise RuntimeError(f"Kampanya PAUSED değil ({campaign.status.value}).")
        overrides = budget_overrides or {}
        decision = self.guard.check(BudgetChange(
            budgets={("ad_set", k): v for k, v in overrides.items()}, activate_campaigns={campaign.id}))
        if not decision.allowed:
            # Onay servisi işleyici savepoint'ini geri alır ve hatayı approval.execute.* FAILURE olarak audit'ler.
            raise RuntimeError(f"Hard-cap yürütme anında engelledi: {decision.reason}")
        client = self.client(campaign.platform.value)
        for s in campaign.ad_sets:
            if s.id in overrides and overrides[s.id] != s.daily_budget:
                client.set_daily_budget("ad_set", s.external_id or "", overrides[s.id])
                s.daily_budget = overrides[s.id]
                s.last_budget_change_at = self.now()
        # Aşağıdan yukarı: teslimat yalnızca kampanya en son açıldığında başlar.
        for s in campaign.ad_sets:
            for ad in s.ads:
                client.set_status("ad", ad.external_id or "", "ACTIVE")
                ad.status = EntityStatus.ACTIVE
                ad.creative.status = CreativeStatus.LIVE
            client.set_status("ad_set", s.external_id or "", "ACTIVE")
            s.status = EntityStatus.ACTIVE
        client.set_status("campaign", campaign.external_id or "", "ACTIVE")
        campaign.status = EntityStatus.ACTIVE
        if campaign.start_at is None:
            campaign.start_at = self.now()
        self.session.flush()
        simulated = self._simulated(client)
        self._audit(actor, "campaign.activate", AuditOutcome.SIMULATED if simulated else AuditOutcome.SUCCESS,
                    "Onaylı yayına alma yürütüldü", campaign, inputs={"hard_cap": decision.as_dict()},
                    approval_id=approval_id)
        return {"campaign_id": str(campaign.id), "status": "active", "simulated": simulated,
                "projected_daily": str(decision.projected_daily_after)}

    # ------------------------------------------------------------------
    # 2b) Yorgunluk varyasyonu rotasyonu (bütçe değişmez)
    # ------------------------------------------------------------------
    def rotate_in_variant(self, variant: Creative, actor: Actor, approval_id: uuid.UUID | None = None
                          ) -> ActionResult:
        """Onaylanan yorgunluk varyasyonunu, ebeveyn kreatifin yer aldığı AKTİF reklam setlerine ekler.

        Sıra: yeni reklam PAUSED oluşturulur → ACTIVE yapılır → ebeveyn reklam PAUSED yapılır. Reklam seti
        bütçesi değişmediği için günlük harcama projeksiyonu değişmez (hard-cap etkilenmez); yine de denetim
        kaydına projeksiyon yazılır. Bir reklam setinde hata olursa o setteki ebeveyn reklam çalışmaya devam eder.
        """
        if variant.parent_creative_id is None:
            return ActionResult("skipped", "Varyasyon bir ebeveyn kreatife bağlı değil.")
        if variant.status not in (CreativeStatus.APPROVED, CreativeStatus.LIVE) or \
                variant.compliance_status != ComplianceStatus.PASSED:
            return ActionResult("blocked", "Varyasyon onaylı/uyumlu değil.")
        parent_ads = self.session.execute(
            select(Ad).join(AdSet, Ad.ad_set_id == AdSet.id).where(
                Ad.creative_id == variant.parent_creative_id, AdSet.status == EntityStatus.ACTIVE,
                Ad.status.in_([EntityStatus.ACTIVE, EntityStatus.PAUSED]))
            .order_by(Ad.created_at)).scalars().all()
        if not parent_ads:
            return ActionResult("skipped", "Ebeveyn kreatifin yer aldığı aktif reklam seti yok.")
        projected = str(self.guard.projected_daily())
        rotated: list[dict[str, str]] = []
        errors: list[str] = []
        seen: set[uuid.UUID] = set()
        for parent_ad in parent_ads:
            ad_set = parent_ad.ad_set
            if ad_set.id in seen:
                continue
            seen.add(ad_set.id)
            if any(a.creative_id == variant.id for a in ad_set.ads):
                continue
            campaign = ad_set.campaign
            platform = campaign.platform.value
            kind = "video" if platform == "tiktok" else None
            media = next(iter(public_media(variant.assets, kind)), None)
            if platform == "tiktok" and media is None:
                errors.append(f"{ad_set.name}: TikTok için video varlığı yok")
                continue
            try:
                utm = build_utm(platform=platform, campaign_name=campaign.name, campaign_id=campaign.id,
                                ad_set_name=ad_set.name, variant_label=variant.variant_label,
                                angle=variant.angle.value, creative_id=variant.id)
                url = apply_utm(parent_ad.destination_url, utm, override=True)
            except UtmError as exc:
                errors.append(f"{ad_set.name}: {exc}")
                continue
            ad = Ad(ad_set=ad_set, creative=variant, platform=campaign.platform, status=EntityStatus.DRAFT,
                    name=f"{ad_set.name} · {variant.variant_label}-{variant.angle.value} (yenileme)",
                    destination_url=url, utm_params=utm)
            self.session.add(ad)
            client = self.client(platform)
            try:
                res = client.create_ad(AdSpec(
                    ad_set.external_id or "", ad.name, variant.headline or "", variant.primary_text or "",
                    variant.description, variant.cta or "LEARN_MORE", url, url_tags(platform, {}),
                    media and media["url"],
                    media and ("video" if str(media.get("content_type", "")).startswith("video") else "image")))
                ad.external_id, ad.external_creative_id = res.ad_id, res.creative_id
                ad.status = EntityStatus.PAUSED
                client.set_status("ad", ad.external_id, "ACTIVE")
                ad.status = EntityStatus.ACTIVE
            except (PlatformError, ValueError) as exc:
                self.session.flush()
                errors.append(f"{ad_set.name}: {exc}")
                self._audit(actor, "ad.rotate_in", AuditOutcome.FAILURE, "Varyasyon eklenemedi", ad_set,
                            inputs={"variant_id": str(variant.id)}, error=str(exc), approval_id=approval_id)
                continue
            variant.status = CreativeStatus.LIVE
            self.session.flush()
            paused = self.pause(parent_ad, actor, "Yorgunluk: yerine yeni varyasyon yayına alındı",
                                inputs={"replaced_by_ad": str(ad.id)}, approval_id=approval_id) \
                if parent_ad.status == EntityStatus.ACTIVE else ActionResult("skipped", "ebeveyn zaten duraklatılmış")
            rotated.append({"ad_set": ad_set.name, "new_ad_id": str(ad.id), "parent_ad_id": str(parent_ad.id),
                            "parent_pause": paused.outcome})
            self._audit(actor, "ad.rotate_in", AuditOutcome.SIMULATED if self._simulated(client)
                        else AuditOutcome.SUCCESS, "Yorgunluk varyasyonu reklam setine eklendi", ad,
                        inputs={"variant_id": str(variant.id), "parent_creative_id": str(variant.parent_creative_id),
                                "projected_daily_unchanged": projected}, approval_id=approval_id)
        if not rotated:
            return ActionResult("failed" if errors else "skipped",
                                "; ".join(errors) or "Varyasyon tüm uygun reklam setlerinde zaten var.",
                                details={"errors": errors})
        return ActionResult("simulated" if self.settings.dry_run else "executed",
                            f"{len(rotated)} reklam setine eklendi", details={"rotated": rotated, "errors": errors})

    # ------------------------------------------------------------------
    # 3) Duraklatma (her zaman serbest)
    # ------------------------------------------------------------------
    def pause(self, entity: Campaign | AdSet | Ad, actor: Actor, reason: str,
              inputs: dict[str, Any] | None = None, approval_id: uuid.UUID | None = None) -> ActionResult:
        level = _level_of(entity)
        if entity.status != EntityStatus.ACTIVE:
            return ActionResult("skipped", f"{level} zaten aktif değil ({entity.status.value}).")
        client = self.client(entity.platform.value)
        try:
            client.set_status(level, entity.external_id or "", "PAUSED")
        except PlatformError as exc:
            self._audit(actor, f"{level}.pause", AuditOutcome.FAILURE, reason, entity, inputs=inputs,
                        error=str(exc), approval_id=approval_id)
            return ActionResult("failed", str(exc))
        entity.status = EntityStatus.PAUSED
        self.session.flush()
        simulated = self._simulated(client)
        self._audit(actor, f"{level}.pause", AuditOutcome.SIMULATED if simulated else AuditOutcome.SUCCESS,
                    reason, entity, inputs=inputs, approval_id=approval_id)
        return ActionResult("simulated" if simulated else "executed", reason)

    def request_pause(self, entity: AdSet | Ad, actor: Actor, reason: str, inputs: dict[str, Any]) -> ActionResult:
        """Kuralın requires_approval=True olduğu durumlar için duraklatma talebi."""
        level = _level_of(entity)
        submitted = self.approvals.submit(
            action_type=ApprovalActionType.PAUSE_ENTITY, risk_level=RiskLevel.LOW,
            title=f"Duraklat: {entity.name}", summary=f"{reason}\nGözlenen: {inputs}",
            target_type=level, target_id=entity.id, payload={"level": level, "entity_id": entity.id},
            rationale={"reason": reason, "inputs": inputs}, requested_by=actor.id,
            idempotency_key=f"{level}:{entity.id}:pause:{self.now():%Y%m%d%H}",
            correlation_id=actor.correlation_id,
        )
        return ActionResult("queued_for_approval", reason, submitted.request)

    def emergency_stop(self, reasons: list[str], actor: Actor = SYSTEM_ACTOR) -> list[ActionResult]:
        """Harcama tavan eşiğine ulaşıldığında tüm aktif kampanyaları duraklatır."""
        results = []
        for c in self.session.execute(select(Campaign).where(Campaign.status == EntityStatus.ACTIVE)).scalars():
            results.append(self.pause(c, actor, "ACİL DURDURMA: " + " | ".join(reasons),
                                      inputs={"spent_today": str(self.guard.spent_today()),
                                              "spent_month": str(self.guard.spent_month())}))
        return results

    # ------------------------------------------------------------------
    # 4) Bütçe değişikliği
    # ------------------------------------------------------------------
    def change_budget(self, entity: Campaign | AdSet, new_budget: Decimal, actor: Actor, reason: str, *,
                      auto: bool, inputs: dict[str, Any] | None = None) -> ActionResult:
        level = _level_of(entity)
        if not entity.external_id or entity.status not in (EntityStatus.ACTIVE, EntityStatus.PAUSED):
            return ActionResult("skipped", f"{level} platformda değil veya durumu uygun değil.")
        current = entity.daily_budget
        if current is None:
            return ActionResult("skipped", f"{level} günlük bütçe kullanmıyor (CBO/ömür boyu).")
        try:
            new = _money(new_budget)
        except ValueError as exc:
            return ActionResult("blocked", str(exc))
        if new == current:
            return ActionResult("skipped", "Bütçe zaten bu değerde.")
        inputs = {**(inputs or {}), "current_budget": str(current), "new_budget": str(new)}
        if new < current:
            return self._apply_budget(entity, new, actor, reason, inputs)

        pct = (new - current) / current * 100
        inputs["increase_pct"] = str(pct.quantize(Q2))
        decision = self.guard.check(BudgetChange(budgets={(level, entity.id): new}))
        if not decision.allowed:
            self._audit(actor, f"{level}.budget_increase", AuditOutcome.BLOCKED, decision.reason, entity,
                        inputs={**inputs, "hard_cap": decision.as_dict()})
            return ActionResult("blocked", decision.reason, hard_cap=decision)

        recent = isinstance(entity, AdSet) and entity.last_budget_change_at is not None and \
            entity.last_budget_change_at > self.now() - timedelta(hours=24)
        limit = self.settings.max_auto_budget_increase_pct
        why_approval = (None if auto else "manuel/kural dışı artış") or \
            (f"artış %{pct:.1f} > otomatik sınır %{limit}" if pct > limit else None) or \
            ("son 24 saatte zaten bütçe değişti" if recent else None)
        if why_approval:
            submitted = self.approvals.submit(
                action_type=ApprovalActionType.BUDGET_INCREASE, risk_level=RiskLevel.HIGH if pct > 50 else
                RiskLevel.MEDIUM,
                title=f"Bütçe artışı: {entity.name} {current} → {new} {self.settings.currency}",
                summary=(f"{reason}\nOnay nedeni: {why_approval}\nÖngörülen günlük toplam: "
                         f"{decision.projected_daily_before} → {decision.projected_daily_after} "
                         f"(tavan {decision.daily_cap})" + "".join(f"\n⚠️ {w}" for w in decision.warnings)),
                target_type=level, target_id=entity.id,
                payload={"level": level, "entity_id": entity.id, "current_budget": current, "new_budget": new},
                rationale={"reason": reason, "inputs": inputs, "hard_cap": decision.as_dict()},
                estimated_daily_spend_delta=new - current, requested_by=actor.id,
                idempotency_key=f"{level}:{entity.id}:budget:{current}->{new}:{self.now():%Y%m%d}",
                correlation_id=actor.correlation_id,
            )
            return ActionResult("queued_for_approval", why_approval, submitted.request, decision)
        return self._apply_budget(entity, new, actor, reason, {**inputs, "hard_cap": decision.as_dict()})

    def _apply_budget(self, entity: Campaign | AdSet, new: Decimal, actor: Actor, reason: str,
                      inputs: dict[str, Any], approval_id: uuid.UUID | None = None) -> ActionResult:
        level = _level_of(entity)
        action = f"{level}.budget_{'increase' if new > (entity.daily_budget or 0) else 'decrease'}"
        client = self.client(entity.platform.value)
        try:
            client.set_daily_budget(level, entity.external_id or "", new)
        except PlatformError as exc:
            self._audit(actor, action, AuditOutcome.FAILURE, reason, entity, inputs=inputs, error=str(exc),
                        approval_id=approval_id)
            return ActionResult("failed", str(exc))
        entity.daily_budget = new
        if isinstance(entity, AdSet):
            entity.last_budget_change_at = self.now()
        self.session.flush()
        simulated = self._simulated(client)
        self._audit(actor, action, AuditOutcome.SIMULATED if simulated else AuditOutcome.SUCCESS, reason, entity,
                    inputs=inputs, approval_id=approval_id)
        return ActionResult("simulated" if simulated else "executed", reason, details=inputs)


# ---------------------------------------------------------------------------
# Onay işleyicileri
# ---------------------------------------------------------------------------
class LaunchApprovalHandler:
    """LAUNCH_CAMPAIGN. Düzenle = reklam seti bütçelerini değiştirerek onay (hard-cap yeniden denetlenir)."""

    def __init__(self, gateway: ActionGateway) -> None:
        self.gw = gateway

    def _campaign(self, session: Session, request: ApprovalRequest) -> Campaign:
        campaign = session.get(Campaign, request.target_id, with_for_update=True)
        if campaign is None:
            raise ApprovalEditRejectedError("Kampanya bulunamadı.")
        return campaign

    @staticmethod
    def _budgets(raw: dict[str, Any], campaign: Campaign) -> dict[uuid.UUID, Decimal]:
        ids = {str(s.id) for s in campaign.ad_sets}
        out = {}
        for k, v in (raw or {}).items():
            if k not in ids:
                raise ApprovalEditRejectedError(f"Bu kampanyaya ait olmayan reklam seti: {k}")
            try:
                out[uuid.UUID(k)] = _money(v)
            except ValueError as exc:
                raise ApprovalEditRejectedError(str(exc)) from exc
        return out

    def validate_edit(self, session: Session, request: ApprovalRequest, edited: dict[str, Any]) -> dict[str, Any]:
        unknown = set(edited) - {"ad_set_budgets"}
        if unknown:
            raise ApprovalEditRejectedError(f"Düzenlenebilir alan yalnızca ad_set_budgets: {sorted(unknown)}")
        campaign = self._campaign(session, request)
        budgets = self._budgets(edited.get("ad_set_budgets", {}), campaign)
        decision = self.gw.guard.check(BudgetChange(budgets={("ad_set", k): v for k, v in budgets.items()},
                                                    activate_campaigns={campaign.id}))
        if not decision.allowed:
            raise ApprovalEditRejectedError(f"Düzenlenen bütçeler hard-cap'i aşıyor: {decision.reason}",
                                            {"hard_cap": decision.as_dict()})
        return {"campaign_id": str(campaign.id), "ad_set_budgets": {str(k): str(v) for k, v in budgets.items()}}

    def on_approved(self, session: Session, request: ApprovalRequest, payload: dict[str, Any],
                    actor: str) -> dict[str, Any]:
        campaign = self._campaign(session, request)
        overrides = self._budgets(payload.get("ad_set_budgets", {}), campaign) if request.edited_payload else {}
        return self.gw.activate(campaign, Actor(ActorType.HUMAN, actor), overrides, approval_id=request.id)

    def on_rejected(self, session: Session, request: ApprovalRequest, actor: str, note: str | None) -> None:
        """Ret: kampanya PAUSED kalır (platformda harcama yok); yeniden talep edilebilir."""


class BudgetIncreaseApprovalHandler:
    """BUDGET_INCREASE. Düzenle = new_budget değiştirilerek onay."""

    def __init__(self, gateway: ActionGateway) -> None:
        self.gw = gateway

    def _entity(self, session: Session, payload: dict[str, Any]) -> Campaign | AdSet:
        model = Campaign if payload["level"] == "campaign" else AdSet
        entity = session.get(model, uuid.UUID(str(payload["entity_id"])), with_for_update=True)
        if entity is None:
            raise ApprovalEditRejectedError("Varlık bulunamadı.")
        return entity

    def validate_edit(self, session: Session, request: ApprovalRequest, edited: dict[str, Any]) -> dict[str, Any]:
        if set(edited) != {"new_budget"}:
            raise ApprovalEditRejectedError("Düzenlenebilir alan yalnızca new_budget.")
        try:
            new = _money(edited["new_budget"])
        except ValueError as exc:
            raise ApprovalEditRejectedError(str(exc)) from exc
        entity = self._entity(session, request.payload)
        decision = self.gw.guard.check(BudgetChange(budgets={(request.payload["level"], entity.id): new}))
        if not decision.allowed:
            raise ApprovalEditRejectedError(f"Hard-cap: {decision.reason}", {"hard_cap": decision.as_dict()})
        return {**request.payload, "new_budget": str(new)}

    def on_approved(self, session: Session, request: ApprovalRequest, payload: dict[str, Any],
                    actor: str) -> dict[str, Any]:
        entity = self._entity(session, payload)
        if entity.daily_budget is None or entity.daily_budget != Decimal(str(payload["current_budget"])):
            raise RuntimeError(f"Bütçe talepten sonra değişmiş ({entity.daily_budget}); yeni talep gerekli.")
        new = _money(payload["new_budget"])
        human = Actor(ActorType.HUMAN, actor)
        if new > entity.daily_budget:
            decision = self.gw.guard.check(BudgetChange(budgets={(payload["level"], entity.id): new}))
            if not decision.allowed:
                raise RuntimeError(f"Hard-cap yürütme anında engelledi: {decision.reason}")
        res = self.gw._apply_budget(entity, new, human, "Onaylı bütçe değişikliği",
                                    {"current_budget": payload["current_budget"], "new_budget": str(new)},
                                    approval_id=request.id)
        if res.outcome == "failed":
            raise RuntimeError(res.reason)
        return {"entity_id": str(entity.id), "new_budget": str(new), "outcome": res.outcome}

    def on_rejected(self, session: Session, request: ApprovalRequest, actor: str, note: str | None) -> None:
        """Ret: bütçe değişmez."""


class PauseApprovalHandler:
    def __init__(self, gateway: ActionGateway) -> None:
        self.gw = gateway

    def validate_edit(self, session: Session, request: ApprovalRequest, edited: dict[str, Any]) -> dict[str, Any]:
        raise ApprovalEditRejectedError("Duraklatma talebi düzenlenemez; onaylayın veya reddedin.")

    def on_approved(self, session: Session, request: ApprovalRequest, payload: dict[str, Any],
                    actor: str) -> dict[str, Any]:
        model = AdSet if payload["level"] == "ad_set" else Ad if payload["level"] == "ad" else Campaign
        entity = session.get(model, uuid.UUID(str(payload["entity_id"])))
        if entity is None:
            raise RuntimeError("Varlık bulunamadı.")
        res = self.gw.pause(entity, Actor(ActorType.HUMAN, actor), "Onaylı duraklatma", approval_id=request.id)
        if res.outcome == "failed":
            raise RuntimeError(res.reason)
        return {"entity_id": str(entity.id), "outcome": res.outcome}

    def on_rejected(self, session: Session, request: ApprovalRequest, actor: str, note: str | None) -> None:
        """Ret: varlık aktif kalır."""


__all__ = ["ActionGateway", "ActionResult", "Actor", "SYSTEM_ACTOR"]

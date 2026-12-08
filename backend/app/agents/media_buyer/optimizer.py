"""Medya satın alma ajanı: kuralları değerlendirir ve aksiyonları ActionGateway üzerinden uygular.

Çalışma sırası (her çalışma tek bir correlation_id altında audit'lenir):
 1. PostgreSQL advisory lock — aynı anda iki optimizer çalışamaz (Celery tekrar denemesi vb.).
 2. Acil durum denetimi: bugünkü harcama günlük tavanın %INTRADAY_PAUSE_THRESHOLD_PCT'sine veya aylık
    harcama aylık tavanın %MONTHLY_PAUSE_THRESHOLD_PCT'sine ulaştıysa TÜM aktif kampanyalar
    duraklatılır ve kural değerlendirmesi yapılmaz.
 3. Kurallar öncelik sırasıyla (küçük = önce) değerlendirilir. Bir varlık bu çalışmada duraklatıldıysa
    sonraki kurallar ona uygulanmaz (zarar kesme > ölçekleme); bir çalışmada varlık başına en fazla
    bir bütçe değişikliği yapılır.
 4. Bekleme süresi (cooldown): aynı kural aynı varlıkta ``cooldown_hours`` içinde tekrar tetiklenmez.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import ROUND_DOWN, Decimal
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.agents.creative.generator import CreativeGenerator, GenerationError
from app.agents.creative.schemas import CreativeBrief
from app.agents.media_buyer.rules import DayRow, RuleEvaluator
from app.core.config import Settings
from app.db.enums import ActorType, AuditOutcome, CreativeStatus, EntityLevel, EntityStatus, EvaluationFrequency
from app.db.models import Ad, AdSet, AuditLog, Campaign, Creative, MetricsDaily, OptimizationRule
from app.llm.client import LLMError
from app.safety.audit import record_audit
from app.safety.gateway import ActionGateway, ActionResult, Actor

log = logging.getLogger(__name__)

AGENT_ID = "media_buyer_agent"
LOCK_KEY = 7_301_001  # optimizer için sabit advisory lock anahtarı


@dataclass
class Trigger:
    rule: str
    entity_type: str
    entity_id: str
    entity_name: str
    action: str
    outcome: str
    reason: str
    evaluation: dict[str, Any]


@dataclass
class RunSummary:
    run_id: uuid.UUID
    at: datetime
    skipped_reason: str | None = None
    emergency: list[str] = field(default_factory=list)
    evaluated: dict[str, int] = field(default_factory=dict)
    triggers: list[Trigger] = field(default_factory=list)
    cooldown_skips: int = 0


class Optimizer:
    def __init__(self, session: Session, settings: Settings, gateway: ActionGateway,
                 creative_generator: CreativeGenerator | None = None,
                 now: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self.session = session
        self.settings = settings
        self.gateway = gateway
        self.generator = creative_generator
        self.now = now
        self.evaluator = RuleEvaluator(settings)

    # ------------------------------------------------------------------
    def run(self, frequencies: set[EvaluationFrequency] | None = None) -> RunSummary:
        frequencies = frequencies or {EvaluationFrequency.HOURLY, EvaluationFrequency.DAILY}
        now = self.now()
        summary = RunSummary(uuid.uuid4(), now)
        actor = Actor(ActorType.AGENT, AGENT_ID, correlation_id=summary.run_id)

        if not self.session.execute(text("SELECT pg_try_advisory_xact_lock(:k)"), {"k": LOCK_KEY}).scalar_one():
            summary.skipped_reason = "Başka bir optimizer çalışması sürüyor (advisory lock)."
            self._run_audit(summary, AuditOutcome.SKIPPED)
            return summary

        reasons = self.gateway.guard.emergency_reasons()
        if reasons:
            summary.emergency = reasons
            results = self.gateway.emergency_stop(reasons, actor)
            summary.skipped_reason = f"Acil durdurma: {len(results)} kampanya duraklatıldı; kurallar çalıştırılmadı."
            self._run_audit(summary, AuditOutcome.SUCCESS)
            return summary

        today = now.astimezone(self.settings.tz).date()
        rules = self.session.execute(
            select(OptimizationRule).where(OptimizationRule.is_active.is_(True),
                                           OptimizationRule.frequency.in_(list(frequencies)))
            .order_by(OptimizationRule.priority, OptimizationRule.name)).scalars().all()
        paused: set[uuid.UUID] = set()
        budget_changed: set[uuid.UUID] = set()
        for rule in rules:
            entities = self._entities(rule)
            summary.evaluated[rule.name] = len(entities)
            for entity in entities:
                if entity.id in paused or (isinstance(entity, Ad) and entity.ad_set_id in paused):
                    continue
                action_type = rule.action["type"]
                if action_type in ("increase_budget", "decrease_budget") and entity.id in budget_changed:
                    continue
                if self._in_cooldown(rule, entity, now):
                    summary.cooldown_skips += 1
                    continue
                evaluation = self.evaluator.evaluate(rule.conditions, self._rows(rule.entity_level, entity), today)
                if not evaluation.matched:
                    continue
                rule_actor = Actor(ActorType.AGENT, AGENT_ID, rule.id, summary.run_id)
                result = self._act(rule, entity, rule_actor, evaluation.as_dict())
                if action_type == "pause" and result.outcome in ("executed", "simulated"):
                    paused.add(entity.id)
                if action_type.endswith("_budget") and result.outcome in ("executed", "simulated",
                                                                         "queued_for_approval"):
                    budget_changed.add(entity.id)
                trig = Trigger(rule.name, rule.entity_level.value, str(entity.id), entity.name, action_type,
                               result.outcome, result.reason, evaluation.as_dict())
                summary.triggers.append(trig)
                rule.last_triggered_at = now
                record_audit(
                    self.session, actor_type=ActorType.AGENT, actor_id=AGENT_ID, action="rule.triggered",
                    outcome=_audit_outcome(result), dry_run=self.settings.dry_run,
                    reason=f"Kural '{rule.name}' koşulları sağlandı → {action_type}: {result.reason}",
                    inputs=evaluation.as_dict(), extra_decision={"at": _ts(now), "rule": rule.name,
                                                                 "action": rule.action},
                    entity_type=rule.entity_level.value, entity_id=entity.id, rule_id=rule.id,
                    correlation_id=summary.run_id,
                    approval_id=result.approval.id if result.approval is not None else None,
                    platform=entity.platform.value,
                )
            rule.last_evaluated_at = now
        self.session.flush()
        self._run_audit(summary, AuditOutcome.SUCCESS)
        return summary

    # ------------------------------------------------------------------
    def _entities(self, rule: OptimizationRule) -> list[AdSet | Ad]:
        if rule.entity_level == EntityLevel.AD_SET:
            q = (select(AdSet).join(Campaign, AdSet.campaign_id == Campaign.id)
                 .where(AdSet.status == EntityStatus.ACTIVE, Campaign.status == EntityStatus.ACTIVE))
            if rule.platform is not None:
                q = q.where(AdSet.platform == rule.platform)
            return list(self.session.execute(q.order_by(AdSet.name)).scalars())
        if rule.entity_level == EntityLevel.AD:
            q = (select(Ad).join(AdSet, Ad.ad_set_id == AdSet.id).join(Campaign, AdSet.campaign_id == Campaign.id)
                 .where(Ad.status == EntityStatus.ACTIVE, AdSet.status == EntityStatus.ACTIVE,
                        Campaign.status == EntityStatus.ACTIVE))
            if rule.platform is not None:
                q = q.where(Ad.platform == rule.platform)
            return list(self.session.execute(q.order_by(Ad.name)).scalars())
        log.warning("Desteklenmeyen kural seviyesi: %s (%s)", rule.entity_level, rule.name)
        return []

    def _rows(self, level: EntityLevel, entity: AdSet | Ad) -> list[DayRow]:
        col = MetricsDaily.ad_set_id if level == EntityLevel.AD_SET else MetricsDaily.ad_id
        rows = self.session.execute(
            select(MetricsDaily).where(MetricsDaily.entity_level == level, col == entity.id,
                                       MetricsDaily.currency == self.settings.currency)).scalars()
        return [DayRow.from_model(m) for m in rows]

    def _in_cooldown(self, rule: OptimizationRule, entity: AdSet | Ad, now: datetime) -> bool:
        if rule.cooldown_hours <= 0:
            return False
        cutoff = _ts(now - timedelta(hours=rule.cooldown_hours))
        n = self.session.execute(select(func.count()).select_from(AuditLog).where(
            AuditLog.action == "rule.triggered", AuditLog.rule_id == rule.id,
            AuditLog.entity_id == str(entity.id), AuditLog.decision["at"].astext > cutoff)).scalar_one()
        return n > 0

    # ------------------------------------------------------------------
    def _act(self, rule: OptimizationRule, entity: AdSet | Ad, actor: Actor,
             evaluation: dict[str, Any]) -> ActionResult:
        action = rule.action
        reason = f"[{rule.name}] {rule.description}"
        atype = action["type"]
        if atype == "pause":
            if rule.requires_approval:
                return self.gateway.request_pause(entity, actor, reason, evaluation)
            return self.gateway.pause(entity, actor, reason, inputs=evaluation)
        if atype in ("increase_budget", "decrease_budget"):
            if not isinstance(entity, AdSet):
                return ActionResult("skipped", "Bütçe aksiyonu yalnızca reklam seti seviyesinde desteklenir.")
            if entity.daily_budget is None:
                return ActionResult("skipped", "Reklam setinin günlük bütçesi yok (CBO).")
            pct = self.evaluator.resolve_pct(action)
            sign = 1 if atype == "increase_budget" else -1
            new = (entity.daily_budget * (1 + sign * pct / 100)).quantize(Decimal("0.01"), rounding=ROUND_DOWN)
            return self.gateway.change_budget(entity, new, actor, reason, auto=not rule.requires_approval,
                                              inputs={"pct": str(pct)})
        if atype == "generate_creative_variations":
            return self._refresh_creatives(entity, actor, evaluation)
        if atype == "notify":
            return ActionResult("skipped", "Bildirim kaydedildi (kanallar Aşama 4'te).")
        return ActionResult("failed", f"Bilinmeyen aksiyon: {atype}")

    def _refresh_creatives(self, entity: AdSet | Ad, actor: Actor, evaluation: dict[str, Any]) -> ActionResult:
        if not isinstance(entity, Ad):
            return ActionResult("skipped", "Kreatif yenileme reklam seviyesinde desteklenir.")
        parent: Creative = entity.creative
        # Aynı reklam setindeki reklamlar aynı kitleye gittiği için yorgunluk set düzeyinde ele alınır:
        # setteki herhangi bir kreatif için açık (onay/yayın bekleyen) varyasyon varsa yenisi üretilmez.
        siblings = select(Ad.creative_id).where(Ad.ad_set_id == entity.ad_set_id)
        open_children = self.session.execute(select(func.count()).select_from(Creative).where(
            Creative.parent_creative_id.in_(siblings),
            Creative.status.in_([CreativeStatus.PENDING_APPROVAL, CreativeStatus.APPROVED]))).scalar_one()
        if open_children:
            return ActionResult("skipped", f"Bu reklam seti için zaten {open_children} yeni varyasyon "
                                           f"onay/yayın bekliyor.")
        if self.generator is None:
            return ActionResult("skipped", "Kreatif üretici yapılandırılmamış; yalnızca kayıt düşüldü.")
        base = dict((parent.generation_params or {}).get("brief") or {})
        observed = {c["metric"]: c["observed"] for c in evaluation.get("conditions", [])}
        brief = CreativeBrief.model_validate({
            **base,
            "theme": base.get("theme") or parent.headline or "Mevcut kampanya",
            "platforms": base.get("platforms") or list(parent.target_platforms or []) or ["instagram", "facebook"],
            "campaign_id": parent.campaign_id, "parent_creative_id": parent.id,
            "notes": (f"Kreatif yorgunluğu: CTR değişimi %{observed.get('ctr_pct')}, frekans "
                      f"{observed.get('frequency')}. Önceki hook \"{parent.hook}\" ve başlık \"{parent.headline}\" "
                      f"yorgun; tamamen farklı hook ve görsel fikirleri üret."),
        })
        try:
            res = self.generator.generate_ad_copy(brief)
        except (GenerationError, LLMError) as exc:
            return ActionResult("failed", f"Varyasyon üretilemedi: {exc}")
        return ActionResult("queued_for_approval",
                            f"{len(res.creatives)} yeni varyasyon üretildi; {len(res.approvals)} tanesi onay kuyruğunda "
                            f"(yayına alma ayrıca onay gerektirir).",
                            details={"creative_ids": [str(c.id) for c in res.creatives]})

    def _run_audit(self, s: RunSummary, outcome: AuditOutcome) -> None:
        record_audit(
            self.session, actor_type=ActorType.AGENT, actor_id=AGENT_ID, action="optimizer.run", outcome=outcome,
            dry_run=self.settings.dry_run,
            reason=s.skipped_reason or f"{len(s.triggers)} kural tetiklendi",
            inputs={"evaluated": s.evaluated, "cooldown_skips": s.cooldown_skips, "emergency": s.emergency,
                    "triggers": [{"rule": t.rule, "entity": t.entity_name, "outcome": t.outcome} for t in s.triggers]},
            extra_decision={"at": _ts(s.at)}, correlation_id=s.run_id,
        )


def _ts(dt: datetime) -> str:
    """Sözlük sırası = zaman sırası olacak sabit biçimli UTC zaman damgası (cooldown sorgusu için)."""
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _audit_outcome(result: ActionResult) -> AuditOutcome:
    return {"executed": AuditOutcome.SUCCESS, "simulated": AuditOutcome.SIMULATED,
            "queued_for_approval": AuditOutcome.QUEUED_FOR_APPROVAL, "blocked": AuditOutcome.BLOCKED,
            "skipped": AuditOutcome.SKIPPED, "failed": AuditOutcome.FAILURE}[result.outcome]


__all__ = ["Optimizer", "RunSummary", "Trigger"]

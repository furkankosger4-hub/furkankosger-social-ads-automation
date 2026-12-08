"""M3 — Topluluk yöneticisi: yorum/DM alımı, sınıflandırma ve yönlendirme.

| Durum | Aksiyon | Onay |
|---|---|---|
| Spam yorumu | Gizle | Hayır |
| Spam DM | Yok say | — |
| Satın alma niyeti (hassas değil, güven ≥ eşik) | Ürün linkiyle standart yanıt (organik UTM) | Hayır |
| Övgü (hassas değil, güven ≥ eşik) | Kısa teşekkür | Hayır |
| Soru | LLM taslağı → onay kuyruğu | Evet |
| Şikâyet / destek / hassas / düşük güven / kişisel veri | İnsan ekibe eskalasyon (Telegram/Slack/WhatsApp) + taslak yanıt onaya | Evet |
| DM, 24 saat penceresi dışında | Eskalasyon (otomatik mesaj gönderilmez) | — |
| Aynı kişiye günlük otomatik yanıt sınırı aşıldı | Taslak onaya (bot döngüsü koruması) | Evet |

Tüm otomatik yanıtlar uyumluluk denetiminden geçer; geçmezse onaya düşer.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.agents.community.classifier import IntentClassifier, RuleSignals
from app.agents.community.schemas import IntentClassification
from app.agents.creative.compliance import ComplianceChecker, CreativeText
from app.core.brand import BrandConfig
from app.core.config import Settings
from app.core.http import PlatformError
from app.db.enums import (
    ActorType,
    ApprovalActionType,
    ApprovalStatus,
    AuditOutcome,
    InteractionChannel,
    InteractionIntent,
    InteractionStatus,
    RiskLevel,
    SocialPlatform,
)
from app.db.models import ApprovalRequest, SocialInteraction
from app.integrations.social.base import SocialClient, UnsupportedOperation
from app.integrations.social.factory import get_social_client
from app.llm.client import LLMClient
from app.notifications.service import NotificationService
from app.safety.approvals import ApprovalEditRejectedError, ApprovalService
from app.safety.audit import record_audit, to_jsonable
from app.utils.utm import apply_utm

log = logging.getLogger(__name__)
AGENT_ID = "community_agent"
ANONYMIZED = "[anonimleştirildi]"
AUTO_ACTOR = (ActorType.AGENT, AGENT_ID)


@dataclass
class IncomingInteraction:
    platform: str
    channel: str
    external_id: str
    text: str
    received_at: datetime
    author_external_id: str | None = None
    author_handle: str | None = None
    thread_external_id: str | None = None
    post_external_id: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class RouteResult:
    interaction_id: uuid.UUID
    action: str
    status: str
    reason: str
    approval_id: uuid.UUID | None = None


class CommunityManager:
    def __init__(self, session: Session, settings: Settings, brand: BrandConfig, llm: LLMClient,
                 checker: ComplianceChecker, approvals: ApprovalService, notifications: NotificationService,
                 social_factory: Callable[[str], SocialClient] | None = None,
                 now: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self.session = session
        self.settings = settings
        self.brand = brand
        self.checker = checker
        self.approvals = approvals
        self.notifications = notifications
        self.classifier = IntentClassifier(brand, llm)
        self.social_factory = social_factory or (lambda p: get_social_client(settings, p))
        self.now = now
        approvals.register(ApprovalActionType.SEND_SENSITIVE_REPLY, ReplyApprovalHandler(self))

    # --- alım ----------------------------------------------------------------
    def ingest(self, ev: IncomingInteraction) -> tuple[SocialInteraction, bool]:
        """İdempotent kayıt (platform+kanal+external_id benzersiz). (kayıt, yeni_mi) döner."""
        stmt = insert(SocialInteraction).values(
            id=uuid.uuid4(), platform=SocialPlatform(ev.platform), channel=InteractionChannel(ev.channel),
            external_id=ev.external_id, thread_external_id=ev.thread_external_id,
            post_external_id=ev.post_external_id, author_external_id=ev.author_external_id,
            author_handle=ev.author_handle, text=ev.text[:10000], received_at=ev.received_at,
            raw=to_jsonable(ev.raw),
        ).on_conflict_do_nothing(constraint="uq_social_interactions_platform_channel_external_id"
                                 ).returning(SocialInteraction.id)
        new_id = self.session.execute(stmt).scalar_one_or_none()
        row = self.session.execute(select(SocialInteraction).where(
            SocialInteraction.platform == ev.platform, SocialInteraction.channel == ev.channel,
            SocialInteraction.external_id == ev.external_id)).scalar_one()
        return row, new_id is not None

    # --- KVKK saklama -------------------------------------------------------------
    def anonymize_old(self, limit: int = 5000) -> int:
        """COMMUNITY_RETENTION_DAYS'ten eski etkileşimlerin kişisel verilerini siler (metin, yazar, ham gövde) ve
        ilgili onay taleplerindeki alıntıyı kaldırır. Sınıflandırma ve durum (istatistik) korunur.
        audit_logs değiştirilemez olduğu için oraya kullanıcı metni hiç yazılmaz (yalnızca niyet/güven)."""
        cutoff = self.now() - timedelta(days=self.settings.community_retention_days)
        rows = self.session.execute(select(SocialInteraction).where(
            SocialInteraction.received_at < cutoff, SocialInteraction.author_external_id.is_not(None)
            | (SocialInteraction.text != ANONYMIZED)).limit(limit).with_for_update(skip_locked=True)).scalars().all()
        for it in rows:
            cls = (it.raw or {}).get("classification") or {}
            it.text, it.author_external_id, it.author_handle = ANONYMIZED, None, None
            it.thread_external_id = None if it.channel == InteractionChannel.DM else it.thread_external_id
            it.raw = {"classification": {k: cls.get(k) for k in ("intent", "confidence", "sentiment",
                                                                  "is_sensitive")}, "anonymized": True}
            if it.approval_id:
                req = self.session.get(ApprovalRequest, it.approval_id)
                if req is not None and req.status != ApprovalStatus.PENDING:
                    req.summary = f"{ANONYMIZED} (KVKK saklama süresi doldu)"
                    req.rationale = {"anonymized": True}
        self.session.flush()
        if rows:
            record_audit(self.session, actor_type=ActorType.SYSTEM, actor_id=AGENT_ID,
                         action="community.anonymize", outcome=AuditOutcome.SUCCESS, dry_run=self.settings.dry_run,
                         reason=f"{len(rows)} etkileşim anonimleştirildi",
                         inputs={"cutoff": cutoff, "retention_days": self.settings.community_retention_days})
        return len(rows)

    # --- yönlendirme -------------------------------------------------------------
    def process(self, it: SocialInteraction) -> RouteResult:
        if it.status != InteractionStatus.NEW:
            return RouteResult(it.id, "skip", it.status.value, "Zaten işlenmiş")
        own = {self.settings.meta_page_id, self.settings.meta_instagram_business_id} - {""}
        if it.author_external_id and it.author_external_id in own:
            return self._finish(it, "ignore", InteractionStatus.IGNORED, "Markanın kendi mesajı")
        cls, signals, model = self.classifier.classify(it.text, platform=it.platform.value, channel=it.channel.value)
        it.intent = InteractionIntent(cls.intent)
        it.intent_confidence = cls.confidence  # type: ignore[assignment]
        it.sentiment = cls.sentiment  # type: ignore[assignment]
        it.is_sensitive = cls.is_sensitive
        it.raw = {**(it.raw or {}), "classification": cls.model_dump(), "model": model,
                  "signals": signals.__dict__}
        self.session.flush()
        return self._route(it, cls, signals)

    def _route(self, it: SocialInteraction, cls: IntentClassification, signals: RuleSignals) -> RouteResult:
        s = self.settings
        is_dm = it.channel == InteractionChannel.DM
        confident = cls.confidence >= float(s.community_auto_reply_min_confidence)
        if cls.intent == "spam" and not cls.is_sensitive:
            if is_dm:
                return self._finish(it, "ignore", InteractionStatus.IGNORED, "Spam DM yok sayıldı")
            return self._hide(it)
        if is_dm and self.now() - it.received_at > timedelta(hours=s.community_dm_window_hours):
            return self._escalate(it, cls, f"DM {s.community_dm_window_hours} saatlik yanıt penceresi dışında")
        if cls.is_sensitive or cls.intent in ("complaint", "support_request") or not confident:
            why = "; ".join(cls.sensitive_reasons) or (f"niyet: {cls.intent}" if confident else
                                                       f"düşük güven ({cls.confidence:.2f})")
            return self._escalate(it, cls, why)
        if cls.intent in ("purchase_intent", "praise"):
            text = self._purchase_reply(it) if cls.intent == "purchase_intent" else self._thanks_reply()
            if self._auto_replies_today(it) >= s.community_max_auto_replies_per_author_per_day:
                return self._queue_reply(it, text, RiskLevel.LOW, "Kişiye günlük otomatik yanıt sınırı aşıldı")
            report = self._check(text, it.platform.value)
            if report is not None:
                return self._queue_reply(it, text, RiskLevel.MEDIUM, f"Yanıt uyumluluk denetimini geçmedi: {report}")
            return self._send(it, text, AUTO_ACTOR, InteractionStatus.AUTO_REPLIED, f"Otomatik yanıt ({cls.intent})")
        if cls.intent == "question" and cls.suggested_reply:
            return self._queue_reply(it, cls.suggested_reply, RiskLevel.LOW, "Soru: taslak yanıt onay bekliyor")
        return self._finish(it, "ignore", InteractionStatus.IGNORED, f"Aksiyon gerektirmiyor ({cls.intent})")

    # --- yanıt metinleri ------------------------------------------------------------
    def _greet(self) -> str:
        return "Merhaba" if self.brand.voice.formality == "sen" else "Merhabalar"

    def _purchase_reply(self, it: SocialInteraction) -> str:
        url = apply_utm(str(self.brand.brand.booking_or_product_url), {
            "utm_source": it.platform.value, "utm_medium": "social", "utm_campaign": "community-replies",
            "utm_content": f"{it.channel.value}-purchase-intent"})
        today = self.now().astimezone(self.settings.tz).date()
        offer = next((o for o in self.brand.offers if o.valid_until is None or o.valid_until >= today), None)
        you = "sen" if self.brand.voice.formality == "sen" else "siz"
        offer_txt = f" {offer.description}" + (f" (kod: {offer.code})" if offer.code else "") + "." if offer else ""
        return (f"{self._greet()}! İlgin için teşekkürler." if you == "sen" else
                f"{self._greet()}! İlginiz için teşekkür ederiz.") + \
            f"{offer_txt} Detaylar ve sipariş için: {url}"

    def _thanks_reply(self) -> str:
        heart = " 💛" if self.brand.voice.emoji_policy != "yok" else ""
        return ("Güzel sözlerin için çok teşekkürler!" if self.brand.voice.formality == "sen"
                else "Güzel sözleriniz için çok teşekkür ederiz!") + heart

    def _check(self, text: str, platform: str) -> str | None:
        rep = self.checker.check(CreativeText(fields={"reply": text}, is_ad=False, platforms=[platform],
                                              required_fields=("reply",)))
        if rep.status == "failed":
            return ", ".join(v.code for v in rep.errors)
        return None

    def _auto_replies_today(self, it: SocialInteraction) -> int:
        if not it.author_external_id:
            return 0
        since = self.now() - timedelta(days=1)
        return self.session.execute(select(func.count()).select_from(SocialInteraction).where(
            SocialInteraction.author_external_id == it.author_external_id,
            SocialInteraction.platform == it.platform,
            SocialInteraction.status == InteractionStatus.AUTO_REPLIED,
            SocialInteraction.replied_at >= since)).scalar_one()

    # --- aksiyonlar --------------------------------------------------------------
    def _audit(self, it: SocialInteraction, action: str, outcome: AuditOutcome, reason: str, **kw: Any) -> None:
        record_audit(self.session, actor_type=kw.pop("actor_type", ActorType.AGENT),
                     actor_id=kw.pop("actor_id", AGENT_ID), action=action, outcome=outcome,
                     dry_run=self.settings.dry_run, reason=reason, entity_type="interaction", entity_id=it.id,
                     platform=it.platform.value,
                     inputs={"intent": it.intent.value, "confidence": it.intent_confidence,
                             "sensitive": it.is_sensitive, "channel": it.channel.value}, **kw)

    def _finish(self, it: SocialInteraction, action: str, status: InteractionStatus, reason: str) -> RouteResult:
        it.status = status
        self.session.flush()
        self._audit(it, f"community.{action}", AuditOutcome.SKIPPED if action == "ignore" else AuditOutcome.SUCCESS,
                    reason)
        return RouteResult(it.id, action, status.value, reason)

    def _hide(self, it: SocialInteraction) -> RouteResult:
        client = self.social_factory(it.platform.value)
        try:
            client.hide_comment(it.external_id)
        except (PlatformError, UnsupportedOperation) as exc:
            return self._escalate(it, None, f"Spam yorumu gizlenemedi: {exc}")
        it.status = InteractionStatus.HIDDEN
        self.session.flush()
        self._audit(it, "community.hide", AuditOutcome.SIMULATED if client.is_simulated else AuditOutcome.SUCCESS,
                    "Spam yorumu gizlendi")
        return RouteResult(it.id, "hide", it.status.value, "Spam yorumu gizlendi")

    def _send(self, it: SocialInteraction, text: str, actor: tuple[ActorType, str], status: InteractionStatus,
              reason: str, approval_id: uuid.UUID | None = None) -> RouteResult:
        client = self.social_factory(it.platform.value)
        try:
            if it.channel == InteractionChannel.DM:
                if not it.author_external_id:
                    raise UnsupportedOperation("DM alıcısı bilinmiyor")
                ref = client.send_dm(it.author_external_id, text)
            else:
                ref = client.reply_to_comment(it.external_id, text)
        except (PlatformError, UnsupportedOperation) as exc:
            if approval_id is not None:
                raise RuntimeError(f"Yanıt gönderilemedi: {exc}") from exc
            return self._escalate(it, None, f"Otomatik yanıt gönderilemedi: {exc}")
        it.reply_text, it.replied_at, it.reply_external_id, it.status = text, self.now(), ref, status
        self.session.flush()
        self._audit(it, "community.reply", AuditOutcome.SIMULATED if client.is_simulated else AuditOutcome.SUCCESS,
                    reason, actor_type=actor[0], actor_id=actor[1], response={"reply_id": ref, "text": text},
                    approval_id=approval_id)
        return RouteResult(it.id, "reply", status.value, reason, approval_id)

    def _queue_reply(self, it: SocialInteraction, draft: str, risk: RiskLevel, reason: str,
                     escalated: bool = False) -> RouteResult:
        req = self.approvals.submit(
            action_type=ApprovalActionType.SEND_SENSITIVE_REPLY, risk_level=risk,
            # Başlık değiştirilemez audit'e de yazılır → kişisel veri (kullanıcı adı) içermez.
            title=f"Yanıt onayı: {it.platform.value} {it.channel.value} ({it.intent.value})",
            summary=(f"Kimden: {it.author_handle or it.author_external_id or '?'}\nGelen: {it.text[:700]}\n\nNiyet: {it.intent.value} (güven {it.intent_confidence})"
                     f"\nNeden onay: {reason}\n\nTaslak yanıt:\n{draft}"),
            target_type="interaction", target_id=it.id,
            payload={"interaction_id": it.id, "reply_text": draft},
            rationale={"reason": reason, "classification": (it.raw or {}).get("classification")},
            requested_by=AGENT_ID, idempotency_key=f"interaction:{it.id}:reply",
        ).request
        it.approval_id = req.id
        it.status = InteractionStatus.ESCALATED if escalated else InteractionStatus.PENDING_APPROVAL
        self.session.flush()
        self._audit(it, "community.reply_queued", AuditOutcome.QUEUED_FOR_APPROVAL, reason, approval_id=req.id)
        return RouteResult(it.id, "queue_reply", it.status.value, reason, req.id)

    def _escalate(self, it: SocialInteraction, cls: IntentClassification | None, why: str) -> RouteResult:
        channels = self.notifications.alert(
            f"Eskalasyon: {it.platform.value} {it.channel.value} ({it.intent.value})",
            f"Kimden: {it.author_handle or it.author_external_id or '?'}\nMesaj: {it.text[:1500]}\n\n"
            f"Neden insan gerekiyor: {why}\nÖzet: {cls.summary if cls else '-'}\nKayıt: {it.id}",
            severity="critical" if it.is_sensitive else "warning", escalation=True)
        it.escalated_to = ",".join(channels) or "kuyruk"
        it.status = InteractionStatus.ESCALATED
        self.session.flush()
        self._audit(it, "community.escalate", AuditOutcome.SUCCESS, why, extra_decision={"channels": list(channels)})
        if cls is not None and cls.suggested_reply and cls.intent != "spam":
            res = self._queue_reply(it, cls.suggested_reply, RiskLevel.HIGH, f"Eskalasyon: {why}", escalated=True)
            return RouteResult(it.id, "escalate", it.status.value, why, res.approval_id)
        return RouteResult(it.id, "escalate", it.status.value, why)


class ReplyApprovalHandler:
    """SEND_SENSITIVE_REPLY: onay → yanıtı gönder; düzenle → uyumluluk yeniden denetlenir."""

    def __init__(self, manager: CommunityManager) -> None:
        self.m = manager

    def _interaction(self, session: Session, request: ApprovalRequest) -> SocialInteraction:
        it = session.get(SocialInteraction, request.target_id, with_for_update=True)
        if it is None:
            raise ApprovalEditRejectedError("Etkileşim bulunamadı.")
        return it

    def validate_edit(self, session: Session, request: ApprovalRequest, edited: dict[str, Any]) -> dict[str, Any]:
        text = str(edited.get("reply_text", "")).strip()
        if set(edited) != {"reply_text"} or not text:
            raise ApprovalEditRejectedError("Düzenlenebilir alan yalnızca reply_text (boş olamaz).")
        it = self._interaction(session, request)
        problems = self.m._check(text, it.platform.value)  # noqa: SLF001
        if problems:
            report = self.m.checker.check(CreativeText(fields={"reply": text}, is_ad=False,
                                                       platforms=[it.platform.value], required_fields=("reply",)))
            raise ApprovalEditRejectedError("Yanıt uyumluluk denetiminden geçmedi.",
                                            {"violations": [v.model_dump() for v in report.errors]})
        return {**request.payload, "reply_text": text}

    def on_approved(self, session: Session, request: ApprovalRequest, payload: dict[str, Any],
                    actor: str) -> dict[str, Any]:
        it = self._interaction(session, request)
        if it.replied_at is not None:
            raise RuntimeError("Bu etkileşime zaten yanıt verilmiş.")
        window = timedelta(hours=self.m.settings.community_dm_window_hours)
        if it.channel == InteractionChannel.DM and self.m.now() - it.received_at > window:
            raise RuntimeError("DM yanıt penceresi kapandı; platform politikası gereği gönderilemez.")
        res = self.m._send(it, payload["reply_text"], (ActorType.HUMAN, actor), InteractionStatus.RESOLVED,  # noqa: SLF001
                           "Onaylı yanıt gönderildi", approval_id=request.id)
        return {"interaction_id": str(it.id), "status": res.status}

    def on_rejected(self, session: Session, request: ApprovalRequest, actor: str, note: str | None) -> None:
        it = self._interaction(session, request)
        it.status = InteractionStatus.ESCALATED
        it.escalated_to = it.escalated_to or f"reddedildi:{actor}"
        session.flush()


__all__ = ["CommunityManager", "IncomingInteraction", "ReplyApprovalHandler", "RouteResult"]

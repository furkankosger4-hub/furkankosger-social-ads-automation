"""Organik içerik takvimi: onaylı kreatif → takvim kaydı → yayın onayı → zamanlanmış yayın.

Yaşam döngüsü (content_calendar.status):
    pending_approval → (onay) scheduled → publishing → published
                     → (ret) cancelled                → failed (kalıcı hata / kaçırılan pencere / belirsiz)
Güvenlik:
- Her gönderi insan onayından geçer (PUBLISH_ORGANIC_POST). "Düzenle" ile metin/saat değiştirilebilir;
  metin uyumluluk denetiminden yeniden geçer.
- Çift yayın koruması: kayıt platform çağrısından ÖNCE 'publishing' olarak işlenir (commit). Süreç
  çağrı sırasında çökerse kayıt 'publishing'de kalır ve otomatik tekrar denenmez; 30 dk sonra
  'failed' + insan uyarısı ("platformda kontrol edin").
- Planlanan saatten ORGANIC_MISSED_WINDOW_MINUTES fazla gecikmiş gönderi otomatik yayınlanmaz.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.agents.creative.compliance import ComplianceChecker, CreativeText
from app.core.config import Settings
from app.core.http import PlatformError
from app.db.enums import (
    ActorType,
    ApprovalActionType,
    AuditOutcome,
    CalendarStatus,
    ComplianceStatus,
    CreativeStatus,
    CreativeType,
    PostFormat,
    RiskLevel,
    SocialPlatform,
)
from app.db.models import ApprovalRequest, ContentCalendar, Creative
from app.integrations.social.base import MediaItem, PublishRequest, SocialClient, UnsupportedOperation
from app.integrations.social.factory import get_social_client
from app.integrations.storage import public_media
from app.notifications.service import NotificationService
from app.safety.approvals import ApprovalEditRejectedError, ApprovalService
from app.safety.audit import record_audit
from app.scheduling.best_time import BestTimePlanner

log = logging.getLogger(__name__)
AGENT_ID = "content_scheduler"
STUCK_AFTER = timedelta(minutes=30)  # işçi başına en fazla 5 gönderi × IG hazırlık beklemesi
FORMAT_BY_TYPE = {CreativeType.REEL_SCRIPT: PostFormat.REEL, CreativeType.CAROUSEL: PostFormat.CAROUSEL,
                  CreativeType.STATIC_IMAGE: PostFormat.IMAGE, CreativeType.TEXT_POST: PostFormat.TEXT,
                  CreativeType.VIDEO: PostFormat.SHORT_VIDEO}
TEXT_PLATFORMS = {"facebook", "linkedin", "x"}


class ScheduleError(ValueError):
    """Planlama ön koşulu sağlanmadı (kreatif durumu, platform, medya, saat)."""


@dataclass
class PublishSummary:
    published: int = 0
    retried: int = 0
    failed: int = 0
    stuck: int = 0


class ContentScheduler:
    def __init__(self, session: Session, settings: Settings, checker: ComplianceChecker, approvals: ApprovalService,
                 notifications: NotificationService, social_factory: Callable[[str], SocialClient] | None = None,
                 now: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self.session = session
        self.settings = settings
        self.checker = checker
        self.approvals = approvals
        self.notifications = notifications
        self.social_factory = social_factory or (lambda p: get_social_client(settings, p))
        self.now = now
        self.planner = BestTimePlanner(session, settings)
        approvals.register(ApprovalActionType.PUBLISH_ORGANIC_POST, OrganicPostApprovalHandler(self))

    # --- planlama ---------------------------------------------------------------
    def _media(self, creative: Creative, fmt: PostFormat) -> list[dict[str, Any]]:
        if fmt == PostFormat.TEXT:
            return []
        kind = "video" if fmt in (PostFormat.REEL, PostFormat.SHORT_VIDEO) else "image"
        media = [{"url": a["url"], "kind": kind} for a in public_media(creative.assets, kind)]
        need = 2 if fmt == PostFormat.CAROUSEL else 1
        if len(media) >= need:
            return media[:10]
        if self.settings.dry_run:
            # DRY_RUN: medya üretimi/yüklemesi olmadan akışı gösterebilmek için yer tutucu (yayınlanmaz).
            return [{"url": f"https://dryrun.invalid/{creative.id}/{i}.{'mp4' if kind == 'video' else 'jpg'}",
                     "kind": kind, "placeholder": True} for i in range(need)]
        raise ScheduleError(f"{fmt.value} için en az {need} adet herkese açık {kind} varlığı gerekli "
                            f"(R2/S3'e yüklenmiş).")

    def caption_text(self, caption: str, hashtags: list[str]) -> str:
        return caption.strip() + ("\n\n" + " ".join(hashtags) if hashtags else "")

    def schedule(self, creative: Creative, platform: str, *, scheduled_at: datetime | None = None,
                 requested_by: str = AGENT_ID) -> ContentCalendar:
        if platform not in self.settings.enabled_social_platforms:
            raise ScheduleError(f"{platform} etkin değil.")
        if creative.status not in (CreativeStatus.APPROVED, CreativeStatus.LIVE) or \
                creative.compliance_status != ComplianceStatus.PASSED:
            raise ScheduleError("Yalnızca onaylı ve uyumluluk denetiminden geçmiş kreatif planlanabilir.")
        fmt = FORMAT_BY_TYPE.get(creative.creative_type)
        if fmt is None:
            raise ScheduleError(f"{creative.creative_type.value} organik gönderiye dönüştürülemez (reklam metni).")
        if fmt == PostFormat.TEXT and platform not in TEXT_PLATFORMS:
            raise ScheduleError(f"{platform} metin-yalnız gönderiyi desteklemez.")
        media = self._media(creative, fmt)
        now = self.now()
        if scheduled_at is not None:
            if scheduled_at.tzinfo is None or scheduled_at < now + timedelta(minutes=5):
                raise ScheduleError("scheduled_at saat dilimli ve en az 5 dk sonrası olmalı.")
            reason = "manuel seçilen saat"
        else:
            slot = self.planner.next_slot(platform, now)
            scheduled_at, reason = slot.at, slot.reason
        hashtags = list((creative.content or {}).get("hashtags") or [])[: self.checker.brand.guardrails.max_hashtags]
        attempt = self.session.execute(select(func.count()).select_from(ContentCalendar).where(
            ContentCalendar.creative_id == creative.id, ContentCalendar.platform == platform)).scalar_one() + 1
        entry = ContentCalendar(
            creative_id=creative.id, platform=SocialPlatform(platform), post_format=fmt,
            caption=creative.primary_text or "", hashtags=hashtags, media=media, scheduled_at=scheduled_at,
            schedule_reason=reason, status=CalendarStatus.PENDING_APPROVAL,
            idempotency_key=f"post:{creative.id}:{platform}:{attempt}")
        self.session.add(entry)
        self.session.flush()
        placeholder = any(m.get("placeholder") for m in media)
        req = self.approvals.submit(
            action_type=ApprovalActionType.PUBLISH_ORGANIC_POST, risk_level=RiskLevel.MEDIUM,
            title=f"Organik gönderi: {platform} {fmt.value} — {scheduled_at.astimezone(self.settings.tz):%d.%m %H:%M}",
            summary=(f"Platform: {platform} · Format: {fmt.value}\nSaat: "
                     f"{scheduled_at.astimezone(self.settings.tz):%d.%m.%Y %H:%M} ({reason})\nMedya: {len(media)} adet"
                     + (" (DRY_RUN yer tutucu)" if placeholder else "") + "\n\nMetin:\n"
                     + self.caption_text(entry.caption, hashtags)),
            target_type="content_calendar", target_id=entry.id,
            payload={"calendar_id": str(entry.id), "caption": entry.caption, "scheduled_at": scheduled_at.isoformat()},
            requested_by=requested_by, idempotency_key=f"calendar:{entry.id}:publish",
        ).request
        entry.approval_id = req.id
        self.session.flush()
        return entry

    # --- yayın --------------------------------------------------------------------
    def _alert(self, entry: ContentCalendar, title: str, text: str) -> None:
        self.notifications.alert(title, f"{text}\nPlatform: {entry.platform.value} · Kayıt: {entry.id}",
                                 severity="warning")

    def _audit(self, entry: ContentCalendar, action: str, outcome: AuditOutcome, reason: str, **kw: Any) -> None:
        record_audit(self.session, actor_type=ActorType.SYSTEM, actor_id=AGENT_ID, action=action, outcome=outcome,
                     dry_run=self.settings.dry_run, reason=reason, entity_type="content_calendar",
                     entity_id=entry.id, platform=entry.platform.value,
                     inputs={"attempt": entry.attempt_count, "scheduled_at": entry.scheduled_at}, **kw)

    def recover_stuck(self) -> int:
        # updated_at veritabanı saatiyle yazıldığı için karşılaştırma da DB saatiyle yapılır.
        stuck = self.session.execute(select(ContentCalendar).where(
            ContentCalendar.status == CalendarStatus.PUBLISHING,
            ContentCalendar.updated_at < func.now() - STUCK_AFTER)
            .with_for_update(skip_locked=True)).scalars().all()
        for e in stuck:
            e.status = CalendarStatus.FAILED
            e.last_error = "Yayın sonucu belirsiz (süreç yarıda kaldı); çift paylaşımı önlemek için tekrar denenmedi."
            self._audit(e, "post.publish", AuditOutcome.FAILURE, e.last_error)
            self._alert(e, "Gönderi durumu belirsiz", e.last_error + " Platformda kontrol edin.")
        self.session.flush()
        return len(stuck)

    def publish_due(self, commit: Callable[[], None] | None = None, limit: int = 5) -> PublishSummary:
        """Zamanı gelmiş gönderileri yayınlar.

        ``commit`` (iş kuyruğunda ``session.commit``): önce seçilen TÜM kayıtlar 'publishing' olarak
        kalıcılaştırılır, sonra tek tek yayınlanır. Böylece kilitler bırakıldığında başka bir işçi aynı
        kayıtları tekrar seçemez (çift paylaşım koruması)."""
        commit = commit or self.session.flush
        summary = PublishSummary(stuck=self.recover_stuck())
        now = self.now()
        due = self.session.execute(select(ContentCalendar).where(
            ContentCalendar.status == CalendarStatus.SCHEDULED, ContentCalendar.scheduled_at <= now)
            .order_by(ContentCalendar.scheduled_at).limit(limit).with_for_update(skip_locked=True)).scalars().all()
        missed = timedelta(minutes=self.settings.organic_missed_window_minutes)
        batch: list[ContentCalendar] = []
        for e in due:
            if now - e.scheduled_at > missed and e.attempt_count == 0:
                e.status = CalendarStatus.FAILED
                e.last_error = f"Planlanan saat {missed} kadar kaçırıldı; yeniden planlama için insan kararı gerekli."
                self._audit(e, "post.publish", AuditOutcome.SKIPPED, e.last_error)
                self._alert(e, "Gönderi saati kaçırıldı", e.last_error)
                summary.failed += 1
                continue
            e.status = CalendarStatus.PUBLISHING
            e.attempt_count += 1
            batch.append(e)
        self.session.flush()
        commit()
        for e in batch:
            self._publish_one(e, summary)
            self.session.flush()
            commit()
        return summary

    def _publish_one(self, e: ContentCalendar, summary: PublishSummary) -> None:
        client = self.social_factory(e.platform.value)
        if any(m.get("placeholder") for m in e.media or []) and not client.is_simulated:
            raise RuntimeError("Yer tutucu medya gerçek platforma gönderilemez.")  # DRY_RUN dışında oluşmaz
        req = PublishRequest(platform=e.platform.value, post_format=e.post_format.value,
                             caption=self.caption_text(e.caption, list(e.hashtags or [])),
                             media=[MediaItem(m["url"], m["kind"]) for m in e.media or []],
                             first_comment=e.first_comment, idempotency_key=e.idempotency_key)
        try:
            post = client.publish(req)
        except UnsupportedOperation as exc:
            self._fail(e, str(exc), summary)
            return
        except PlatformError as exc:
            if exc.retryable and e.attempt_count < self.settings.organic_publish_max_attempts:
                e.status = CalendarStatus.SCHEDULED
                e.scheduled_at = self.now() + timedelta(minutes=5 * 2 ** (e.attempt_count - 1))
                e.last_error = str(exc)
                self._audit(e, "post.publish", AuditOutcome.FAILURE, "Geçici hata; yeniden denenecek", error=str(exc))
                summary.retried += 1
            else:
                self._fail(e, str(exc), summary)
            return
        e.status = CalendarStatus.PUBLISHED
        e.published_at = self.now()
        e.external_post_id = post.external_id
        e.permalink = post.permalink
        e.last_error = None
        if e.creative_id:
            creative = self.session.get(Creative, e.creative_id)
            if creative is not None and creative.status == CreativeStatus.APPROVED:
                creative.status = CreativeStatus.LIVE
        self._audit(e, "post.publish", AuditOutcome.SIMULATED if client.is_simulated else AuditOutcome.SUCCESS,
                    "Gönderi yayınlandı", response={"external_id": post.external_id, "permalink": post.permalink})
        summary.published += 1

    def _fail(self, e: ContentCalendar, error: str, summary: PublishSummary) -> None:
        e.status = CalendarStatus.FAILED
        e.last_error = error
        self._audit(e, "post.publish", AuditOutcome.FAILURE, "Yayın başarısız", error=error)
        self._alert(e, "Gönderi yayınlanamadı", error)
        summary.failed += 1


class OrganicPostApprovalHandler:
    EDITABLE = {"caption", "scheduled_at", "hashtags"}

    def __init__(self, scheduler: ContentScheduler) -> None:
        self.s = scheduler

    def _entry(self, session: Session, request: ApprovalRequest) -> ContentCalendar:
        e = session.get(ContentCalendar, request.target_id, with_for_update=True)
        if e is None:
            raise ApprovalEditRejectedError("Takvim kaydı bulunamadı.")
        return e

    def validate_edit(self, session: Session, request: ApprovalRequest, edited: dict[str, Any]) -> dict[str, Any]:
        unknown = set(edited) - self.EDITABLE
        if unknown or not edited:
            raise ApprovalEditRejectedError(f"Düzenlenebilir alanlar: {sorted(self.EDITABLE)}")
        e = self._entry(session, request)
        out: dict[str, Any] = {"calendar_id": str(e.id)}
        caption = str(edited.get("caption", e.caption))
        hashtags = list(edited.get("hashtags", e.hashtags or []))
        rep = self.s.checker.check(CreativeText(fields={"caption": caption}, hashtags=hashtags, is_ad=False,
                                                platforms=[e.platform.value], caption_field="caption",
                                                required_fields=("caption",) if e.post_format == PostFormat.TEXT
                                                else ()))
        if rep.status == "failed":
            raise ApprovalEditRejectedError("Düzenlenen metin uyumluluk denetiminden geçmedi.",
                                            {"violations": [v.model_dump() for v in rep.errors]})
        out.update(caption=caption, hashtags=hashtags)
        if "scheduled_at" in edited:
            try:
                at = datetime.fromisoformat(str(edited["scheduled_at"]))
            except ValueError as exc:
                raise ApprovalEditRejectedError("scheduled_at ISO-8601 olmalı.") from exc
            if at.tzinfo is None or at < self.s.now() + timedelta(minutes=5):
                raise ApprovalEditRejectedError("scheduled_at saat dilimli ve en az 5 dk sonrası olmalı.")
            out["scheduled_at"] = at.isoformat()
        return out

    def on_approved(self, session: Session, request: ApprovalRequest, payload: dict[str, Any],
                    actor: str) -> dict[str, Any]:
        e = self._entry(session, request)
        if e.status != CalendarStatus.PENDING_APPROVAL:
            raise RuntimeError(f"Kayıt onay beklemiyor ({e.status.value}).")
        if request.edited_payload:
            e.caption = payload["caption"]
            e.hashtags = payload["hashtags"]
            if payload.get("scheduled_at"):
                e.scheduled_at = datetime.fromisoformat(payload["scheduled_at"])
                e.schedule_reason = f"onaylayan tarafından değiştirildi ({actor})"
        if e.scheduled_at < self.s.now():
            slot = self.s.planner.next_slot(e.platform.value, self.s.now(), exclude_id=e.id)
            e.scheduled_at, e.schedule_reason = slot.at, f"onay geç geldi, yeniden planlandı: {slot.reason}"
        e.status = CalendarStatus.SCHEDULED
        session.flush()
        return {"calendar_id": str(e.id), "scheduled_at": e.scheduled_at.isoformat()}

    def on_rejected(self, session: Session, request: ApprovalRequest, actor: str, note: str | None) -> None:
        e = self._entry(session, request)
        e.status = CalendarStatus.CANCELLED
        e.last_error = f"Reddedildi ({actor}): {note or '-'}"
        session.flush()


__all__ = ["ContentScheduler", "OrganicPostApprovalHandler", "PublishSummary", "ScheduleError"]

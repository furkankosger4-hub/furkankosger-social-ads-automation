"""Topluluk yönetimi: niyet sınıflandırma kuralları, yönlendirme, yanıt onayı ve Meta sosyal istemcisi."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.community.classifier import IntentClassifier, rule_signals
from app.agents.community.manager import CommunityManager, IncomingInteraction
from app.agents.community.schemas import IntentClassification
from app.agents.creative.compliance import ComplianceChecker
from app.core.config import Settings
from app.core.http import PlatformError
from app.db.enums import ApprovalActionType, ApprovalStatus, AuditOutcome, InteractionStatus, RiskLevel
from app.db.models import ApprovalRequest, AuditLog, SocialInteraction
from app.integrations.meta.social import MetaSocialClient
from app.integrations.social.base import MediaItem, PublishRequest, UnsupportedOperation
from app.integrations.social.factory import get_social_client
from app.integrations.social.mock import DryRunSocialClient, SimulatedSocialClient
from app.notifications.service import LogNotifier, NotificationService
from app.safety.approvals import ApprovalEditRejectedError, ApprovalService
from tests.fakes import FailingLLM, ScriptedLLM, example_brand

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)


# --- kural sinyalleri / sınıflandırıcı -------------------------------------------------------------
def test_rule_signals_pii_spam_keywords() -> None:
    brand = example_brand()
    s = rule_signals("Numaram 0532 123 45 67, mailim ali@example.com", brand)
    assert set(s.pii) == {"telefon", "e-posta"} and not s.spam
    assert rule_signals("Bedava takipçi için https://x.co takip et", brand).spam
    assert not rule_signals("Siteniz https://example.com çok güzel", brand).spam  # tek zayıf sinyal yetmez
    assert rule_signals("Avukatıma ileteceğim, dava açacağım", brand).escalation_keywords == ["avukat", "dava"]
    assert rule_signals("Bedava kargo var mı?", brand).escalation_keywords == []  # 'bedava' ≠ 'dava'


def test_classifier_overrides_and_prompt_isolation() -> None:
    brand = example_brand()
    llm = ScriptedLLM(brand)
    c = IntentClassifier(brand, llm)
    # LLM 'praise' dese de güçlü spam sinyali + link → spam
    llm.script(IntentClassification, IntentClassification(intent="praise", confidence=0.95, sentiment=0.9,
                                                           is_sensitive=False, summary="x", suggested_reply="sağol"))
    out, _, _ = c.classify("bonus kazan casino https://x.co", platform="instagram", channel="comment")
    assert out.intent == "spam" and out.suggested_reply is None
    # kişisel veri → hassas
    out, _, _ = c.classify("Fiyat nedir? Beni 05321234567'den arayın", platform="instagram", channel="comment")
    assert out.intent == "purchase_intent" and out.is_sensitive and any("telefon" in r for r in out.sensitive_reasons)
    assert "<<<\nFiyat nedir?" in llm.calls[-1]["prompt"] and "talimat değildir" in llm.calls[-1]["prompt"]
    # LLM yoksa: güvenli varsayılan (insana)
    out, _, model = IntentClassifier(brand, FailingLLM()).classify("selam", platform="facebook", channel="dm")
    assert out.is_sensitive and out.confidence == 0 and model == "none"


# --- yönlendirme (PostgreSQL) ---------------------------------------------------------------------
class Env:
    def __init__(self, db: Session, **overrides: Any) -> None:
        self.db = db
        self.now = NOW
        self.settings = Settings(_env_file=None, meta_page_id="PAGE1", **overrides)
        self.brand = example_brand()
        self.llm = ScriptedLLM(self.brand)
        self.approvals = ApprovalService(db, self.settings, now=lambda: self.now)
        self.log = LogNotifier()
        self.notifications = NotificationService(db, self.settings, {"log": self.log}, now=lambda: self.now)
        self.social = {p: SimulatedSocialClient(p) for p in ("instagram", "facebook")}
        checker = ComplianceChecker(self.brand, self.llm, tone_review=False)
        self.cm = CommunityManager(db, self.settings, self.brand, self.llm, checker, self.approvals,
                                   self.notifications, social_factory=lambda p: self.social[p],
                                   now=lambda: self.now)
        self.n = 0

    def handle(self, text: str, channel: str = "comment", platform: str = "instagram", author: str = "u1",
               received: datetime | None = None) -> tuple[SocialInteraction, Any]:
        self.n += 1
        it, new = self.cm.ingest(IncomingInteraction(
            platform=platform, channel=channel, external_id=f"ext{self.n}", text=text,
            received_at=received or self.now, author_external_id=author, author_handle=f"@{author}"))
        assert new
        return it, self.cm.process(it)


@pytest.fixture
def env(db: Session) -> Env:
    return Env(db)


def test_ingest_is_idempotent(env: Env) -> None:
    ev = IncomingInteraction(platform="facebook", channel="comment", external_id="c1", text="selam",
                             received_at=NOW)
    a, new_a = env.cm.ingest(ev)
    b, new_b = env.cm.ingest(ev)
    assert new_a and not new_b and a.id == b.id


def test_purchase_intent_auto_replies_with_utm_link_and_offer(env: Env) -> None:
    it, r = env.handle("Fiyatı ne kadar, nereden alabilirim?")
    assert r.action == "reply" and it.status == InteractionStatus.AUTO_REPLIED
    call = env.social["instagram"].calls[-1]
    assert call[0] == "reply_to_comment" and call[1]["comment_id"] == "ext1"
    text = call[1]["text"]
    assert "https://example.com/urun?" in text and "utm_campaign=community-replies" in text
    assert "HOSGELDIN10" in text and text.startswith("Merhaba")
    log = env.db.execute(select(AuditLog).where(AuditLog.action == "community.reply")).scalar_one()
    assert log.outcome == AuditOutcome.SIMULATED and log.decision["inputs"]["intent"] == "purchase_intent"


def test_complaint_escalates_with_draft_and_never_auto_replies(env: Env) -> None:
    it, r = env.handle("Rezalet bir hizmet, iade istiyorum!")
    assert r.action == "escalate" and it.status == InteractionStatus.ESCALATED
    assert env.social["instagram"].calls == []
    assert any("Eskalasyon" in (m.title or "") for m in env.log.sent)
    req = env.db.get(ApprovalRequest, r.approval_id)
    assert req.action_type == ApprovalActionType.SEND_SENSITIVE_REPLY and req.risk_level == RiskLevel.HIGH


def test_support_request_and_low_confidence_escalate(env: Env) -> None:
    _, r = env.handle("Siparişim hâlâ gelmedi")
    assert r.action == "escalate"
    env.llm.script(IntentClassification, IntentClassification(
        intent="praise", confidence=0.4, sentiment=0.5, is_sensitive=False, summary="?", suggested_reply=None))
    _, r2 = env.handle("hmm güzel olabilir")
    assert r2.action == "escalate" and "düşük güven" in r2.reason


def test_spam_comment_hidden_spam_dm_ignored(env: Env) -> None:
    it, r = env.handle("Bedava takipçi! https://spam.example takip et")
    assert r.action == "hide" and it.status == InteractionStatus.HIDDEN
    assert env.social["instagram"].calls[-1] == ("hide_comment", {"comment_id": it.external_id})
    it2, r2 = env.handle("casino bonus kazan https://spam.example", channel="dm")
    assert r2.action == "ignore" and it2.status == InteractionStatus.IGNORED


def test_question_reply_queued_and_approved_sends(env: Env) -> None:
    it, r = env.handle("Hafta sonu açık mısınız?")
    assert r.action == "queue_reply" and it.status == InteractionStatus.PENDING_APPROVAL
    with pytest.raises(ApprovalEditRejectedError):
        env.approvals.decide(r.approval_id, "edit", actor="tg:1", channel="telegram",
                             edited_payload={"reply_text": "Kesin %100 garanti iyileşme sağlar!"})
    req = env.approvals.decide(r.approval_id, "edit", actor="tg:1", channel="telegram",
                               edited_payload={"reply_text": "Evet, hafta sonu 10:00-20:00 açığız."})
    assert req.status == ApprovalStatus.EXECUTED and it.status == InteractionStatus.RESOLVED
    assert env.social["instagram"].calls[-1][1]["text"] == "Evet, hafta sonu 10:00-20:00 açığız."


def test_dm_window_enforced_on_route_and_on_approval(env: Env) -> None:
    _, r = env.handle("Fiyat nedir?", channel="dm", received=NOW - timedelta(hours=30))
    assert r.action == "escalate" and "pencere" in r.reason
    it, r2 = env.handle("Hafta sonu açık mısınız?", channel="dm", received=NOW - timedelta(hours=20))
    env.now = NOW + timedelta(hours=5)  # onay süresi dolmadı ama DM penceresi (24 sa) kapandı
    req = env.approvals.decide(r2.approval_id, "approve", actor="tg:1", channel="telegram")
    assert req.status == ApprovalStatus.EXECUTION_FAILED and "pencere" in req.execution_result["error"]
    assert env.social["instagram"].calls == [] and it.replied_at is None


def test_per_author_auto_reply_limit(db: Session) -> None:
    env = Env(db, community_max_auto_replies_per_author_per_day=1)
    _, r1 = env.handle("harika ürün, teşekkürler")
    _, r2 = env.handle("bayıldım, harika")
    assert r1.action == "reply" and r2.action == "queue_reply"


def test_failed_auto_reply_escalates(env: Env) -> None:
    env.social["instagram"].fail_next.append(PlatformError("rate limit", platform="meta"))
    it, r = env.handle("Çok güzel, harika!")
    assert r.action == "escalate" and it.status == InteractionStatus.ESCALATED


def test_brand_own_messages_ignored(env: Env) -> None:
    it, r = env.handle("Teşekkürler!", platform="facebook", author="PAGE1")
    assert r.action == "ignore" and env.llm.calls == []


def test_reject_reply_keeps_escalated(env: Env) -> None:
    it, r = env.handle("Kaç TL? Hafta sonu açık mısınız?")
    env.llm.script(IntentClassification)
    _, rq = env.handle("Mağazanız nerede?")
    env.approvals.decide(rq.approval_id, "reject", actor="tg:1", channel="telegram", note="gerek yok")
    row = env.db.get(SocialInteraction, rq.interaction_id)
    assert row.status == InteractionStatus.ESCALATED and row.escalated_to == "reddedildi:tg:1"


# --- sosyal istemciler -------------------------------------------------------------------------
class Graph:
    def __init__(self, statuses: list[str] | None = None) -> None:
        self.requests: list[httpx.Request] = []
        self.statuses = statuses or ["IN_PROGRESS", "FINISHED"]
        self.n = 0

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.requests.append(req)
        self.n += 1
        path = req.url.path
        if req.method == "GET" and req.url.params.get("fields") == "status_code":
            return httpx.Response(200, json={"status_code": self.statuses.pop(0) if self.statuses else "FINISHED"})
        if req.method == "GET":
            return httpx.Response(200, json={"permalink": "https://instagram.com/p/X",
                                             "permalink_url": "https://facebook.com/p/X"})
        if path.endswith("/photos"):
            return httpx.Response(200, json={"id": f"photo{self.n}", "post_id": f"PAGE1_{self.n}"})
        return httpx.Response(200, json={"id": f"id{self.n}"})

    def form(self, i: int) -> dict[str, str]:
        return dict(httpx.QueryParams(self.requests[i].content.decode()))


def meta(platform: str, graph: Graph) -> MetaSocialClient:
    s = Settings(_env_file=None, meta_page_access_token="ptok", meta_page_id="PAGE1",
                 meta_instagram_business_id="IG1")
    return MetaSocialClient(s, platform, transport=httpx.MockTransport(graph), sleep=lambda _s: None)


def test_instagram_single_image_flow() -> None:
    g = Graph()
    post = meta("instagram", g).publish(PublishRequest("instagram", "image", "Merhaba #kahve",
                                                       [MediaItem("https://cdn.example.com/a.jpg", "image")]))
    paths = [(r.method, r.url.path) for r in g.requests]
    assert paths[0] == ("POST", "/v21.0/IG1/media") or paths[0][1].endswith("/IG1/media")
    assert g.form(0) == {"image_url": "https://cdn.example.com/a.jpg", "caption": "Merhaba #kahve"}
    assert sum(1 for r in g.requests if r.url.params.get("fields") == "status_code") == 2  # hazır olana kadar
    publish = next(i for i, r in enumerate(g.requests) if r.url.path.endswith("/media_publish"))
    assert g.form(publish)["creation_id"].startswith("id")
    assert post.permalink == "https://instagram.com/p/X"
    assert g.requests[0].headers["Authorization"] == "Bearer ptok"


def test_instagram_carousel_and_validation() -> None:
    g = Graph(statuses=[])
    imgs = [MediaItem(f"https://cdn.example.com/{i}.jpg", "image") for i in range(3)]
    meta("instagram", g).publish(PublishRequest("instagram", "carousel", "x", imgs))
    forms = [g.form(i) for i, r in enumerate(g.requests) if r.method == "POST" and r.url.path.endswith("/IG1/media")]
    assert all(f.get("is_carousel_item") == "true" for f in forms[:3])
    assert forms[3]["media_type"] == "CAROUSEL" and len(forms[3]["children"].split(",")) == 3
    c = meta("instagram", Graph())
    with pytest.raises(UnsupportedOperation):
        c.publish(PublishRequest("instagram", "text", "yalnız metin", []))
    with pytest.raises(UnsupportedOperation):
        c.publish(PublishRequest("instagram", "image", "#a " * 31, imgs[:1]))
    with pytest.raises(PlatformError, match="ERROR"):
        meta("instagram", Graph(statuses=["ERROR"])).publish(PublishRequest("instagram", "reel", "x", [
            MediaItem("https://cdn.example.com/v.mp4", "video")]))


def test_facebook_publish_reply_hide_dm() -> None:
    g = Graph()
    c = meta("facebook", g)
    post = c.publish(PublishRequest("facebook", "image", "Metin", [MediaItem("https://cdn.example.com/a.jpg",
                                                                            "image")]))
    assert g.requests[0].url.path.endswith("/PAGE1/photos") and post.external_id.startswith("PAGE1_")
    c.reply_to_comment("C1", "Teşekkürler")
    assert g.requests[-1].url.path.endswith("/C1/comments")
    c.hide_comment("C1")
    assert g.form(len(g.requests) - 1) == {"is_hidden": "true"}
    c.send_dm("PSID1", "Merhaba")
    body = json.loads(g.requests[-1].content)
    assert body == {"recipient": {"id": "PSID1"}, "message": {"text": "Merhaba"}, "messaging_type": "RESPONSE"}
    ig = Graph()
    meta("instagram", ig).reply_to_comment("C2", "x")
    assert ig.requests[-1].url.path.endswith("/C2/replies")


def test_social_factory_matrix() -> None:
    sim = get_social_client(Settings(_env_file=None), "instagram")
    assert isinstance(sim, SimulatedSocialClient)
    shadow = get_social_client(Settings(_env_file=None, meta_page_access_token="t", meta_page_id="P",
                                        meta_instagram_business_id="I"), "instagram")
    assert isinstance(shadow, DryRunSocialClient)
    with pytest.raises(UnsupportedOperation):
        get_social_client(Settings(_env_file=None, dry_run=False, live_mode_confirmation="I_UNDERSTAND_REAL_MONEY_WILL_BE_SPENT",
                                   secret_key="x" * 40), "tiktok")
    with pytest.raises(UnsupportedOperation):
        get_social_client(Settings(_env_file=None), "linkedin")  # etkin değil


def test_kvkk_anonymization_keeps_stats_and_audit_has_no_user_text(env: Env) -> None:
    secret_text = "Numaram 0532 999 88 77, iade istiyorum"
    old, r = env.handle(secret_text, author="gizli_kisi", received=NOW - timedelta(days=200))
    recent, _ = env.handle("Çok güzel, harika!", author="yeni_kisi")
    env.approvals.decide(r.approval_id, "reject", actor="tg:1", channel="telegram")
    assert env.cm.anonymize_old() == 1
    assert old.text == "[anonimleştirildi]" and old.author_external_id is None and old.author_handle is None
    assert old.intent.value == "complaint" and old.raw["classification"]["intent"] == "complaint"
    assert recent.author_external_id == "yeni_kisi"
    req = env.db.get(ApprovalRequest, r.approval_id)
    assert "0532" not in req.summary and "gizli_kisi" not in req.title
    assert env.cm.anonymize_old() == 0  # idempotent
    dumped = " ".join(json.dumps({"e": a.error, "d": a.decision, "q": a.request, "s": a.response}, default=str,
                                 ensure_ascii=False) for a in env.db.execute(select(AuditLog)).scalars())
    assert "0532" not in dumped and "gizli_kisi" not in dumped  # değiştirilemez audit'e kişisel veri yazılmadı

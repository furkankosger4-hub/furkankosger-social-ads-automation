"""Aşama 4 uçtan uca demo (``python -m app.cli ops-demo``), yalnızca DRY_RUN.

Topluluk yönlendirme, onay botu, organik yayın, yorgunluk rotasyonu ve günlük raporu simüle saatle çalıştırır
ve sonucu Markdown olarak yazar. Varsayılan olarak tüm DB değişiklikleri geri alınır.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.agents.community.manager import IncomingInteraction
from app.agents.media_buyer.simulation import Simulation
from app.core.brand import BrandConfig
from app.core.config import Settings
from app.db.enums import (
    ApprovalActionType,
    ApprovalStatus,
    ComplianceStatus,
    CreativeAngle,
    CreativeStatus,
    CreativeType,
    RiskLevel,
)
from app.db.models import ApprovalRequest, AuditLog, Creative
from app.integrations.ads.factory import simulator
from app.integrations.social.factory import social_simulator
from app.llm.client import LLMClient
from app.notifications.service import LogNotifier
from app.reporting.daily import deliver
from app.runtime import build_stack

SAMPLES = [
    ("instagram", "comment", "Bu kahve makinesinin fiyatı ne kadar, nereden alabilirim?"),
    ("facebook", "comment", "Rezalet! Siparişim kırık geldi, iade istiyorum yoksa avukata gideceğim."),
    ("instagram", "dm", "Hafta sonu da açık mısınız?"),
    ("instagram", "comment", "Bedava takipçi kazan!! https://spam.example takip et"),
    ("instagram", "comment", "Çok güzel olmuş, bayıldım 😍"),
    ("instagram", "dm", "Numaram 0532 123 45 67, siparişimi kontrol eder misiniz?"),
]


def run_ops_demo(session: Session, settings: Settings, brand: BrandConfig, llm: LLMClient,
                 start: date | None = None) -> str:
    """``start`` verilmezse ayın 1'inden başlar. ``seed-demo`` bugünden 5 gün önceyi verir: simüle saat bugüne
    gelir, böylece bekleyen onaylar gerçek saatte de geçerli kalır (panel demosu ve E2E testleri)."""
    start = start or datetime.now(settings.tz).date().replace(day=1)
    # Paylaşılan simülatörler: demo verisi kalıcı yapılırsa (seed-demo) API/işler aynı sahte platformu görür.
    sim = Simulation(session, settings, brand, llm, start, ad_platform=simulator("meta", settings.currency))
    sim.setup()
    sim.run(5)  # yorgunluk varyasyonları kuyruğa girer; set henüz aktif (bkz. stage3_simulation.md)
    social = {p: social_simulator(p) for p in ("instagram", "facebook", "tiktok")}
    log = LogNotifier()
    st = build_stack(session, settings, brand=brand, llm=llm, notifiers={"log": log},
                     ad_factory=lambda _p: sim.sim, social_factory=lambda p: social[p], now=sim.clock)
    tz = settings.tz
    md = [f"# Aşama 4 — Operasyon demosu ({brand.brand.name}, DRY_RUN)", "",
          f"_Simüle saat: {sim.clock().astimezone(tz):%d.%m.%Y %H:%M} · LLM: `{llm.name}` · tüm platform "
          "çağrıları simülatöre gider; DB değişiklikleri geri alındı._", ""]

    # 1) Yorgunluk rotasyonu
    variants = session.execute(select(ApprovalRequest).join(Creative, ApprovalRequest.target_id == Creative.id)
                               .where(ApprovalRequest.action_type == ApprovalActionType.PUBLISH_CREATIVE,
                                      ApprovalRequest.status == ApprovalStatus.PENDING,
                                      ApprovalRequest.expires_at > sim.clock(),
                                      Creative.parent_creative_id.is_not(None))).scalars().all()
    md += ["", "## 1) Yorgunluk varyasyonu → insan onayı → reklam setine rotasyon", ""]
    if variants:
        req = st.approvals.decide(variants[0].id, "approve", actor="dashboard:demo", channel="dashboard")
        md += [f"Onaylanan: `{req.title}`", "", "```json",
               json.dumps(req.execution_result, ensure_ascii=False, indent=2), "```", ""]
    else:
        md.append("- Kuyrukta yorgunluk varyasyonu yok.")

    # 2) Topluluk
    md += ["## 2) Yorum / DM sınıflandırma ve yönlendirme", "",
           "| Kanal | Mesaj | Niyet (güven) | Hassas | Aksiyon | Gönderilen / taslak yanıt |",
           "|---|---|---|---|---|---|"]
    for i, (platform, channel, text) in enumerate(SAMPLES):
        it, _ = st.community.ingest(IncomingInteraction(
            platform=platform, channel=channel, external_id=f"demo{i}", text=text, received_at=sim.clock(),
            author_external_id=f"user{i}", author_handle=f"@kullanici{i}"))
        r = st.community.process(it)
        draft = it.reply_text or (session.get(ApprovalRequest, r.approval_id).payload["reply_text"]  # type: ignore[union-attr]
                                  if r.approval_id else "—")
        md.append(f"| {platform}/{channel} | {text} | {it.intent.value} ({it.intent_confidence}) | "
                  f"{'evet' if it.is_sensitive else 'hayır'} | **{r.action}** — {r.reason} | {draft} |")

    # 3) Organik yayın
    creative = Creative(creative_type=CreativeType.STATIC_IMAGE, angle=CreativeAngle.SOCIAL_PROOF,
                        target_platforms=["instagram", "facebook"], variant_label="A",
                        primary_text="Güne taze çekilmiş bir fincanla başla. Bu hafta yeni harmanımızı dene.",
                        content={"hashtags": ["#kahve", "#sabahritüeli"]}, assets=[],
                        compliance_status=ComplianceStatus.PASSED, status=CreativeStatus.APPROVED,
                        generated_by="demo")
    session.add(creative)
    session.flush()
    entries = [st.scheduler.schedule(creative, p) for p in ("instagram", "facebook")]
    for e in entries:
        st.bot.decide(str(e.approval_id), "approve", "telegram:demo_onaylayici", "telegram")
    sim.clock.t = max(e.scheduled_at for e in entries) + timedelta(minutes=1)
    summary = st.scheduler.publish_due()
    md += ["", "## 3) Organik takvim → onay → zamanlanmış yayın", "",
           "| Platform | Planlanan saat | Neden | Onaylayan | Sonuç |", "|---|---|---|---|---|"]
    for e in entries:
        md.append(f"| {e.platform.value} | {e.scheduled_at.astimezone(tz):%d.%m %H:%M} | {e.schedule_reason} | "
                  f"telegram:demo_onaylayici | `{e.status.value}` {e.permalink or ''} |")
    md += ["", f"Yayın özeti: yayınlanan {summary.published}, yeniden denenecek {summary.retried}, "
               f"başarısız {summary.failed}. (DRY_RUN'da medya yer tutucudur; canlıda R2/S3 varlığı zorunlu.)"]

    # 4) Onay botu
    announced = st.notifications.announce_pending()
    md += ["", "## 4) Onay botu (Telegram/Slack)", "", f"Kanallara duyurulan bekleyen talep: **{announced}**", ""]
    first = next((m for m in log.sent if m.buttons), None)
    if first is not None:
        md += ["Örnek mesaj — düğmeler: " + " · ".join(b.label for b in first.buttons), "", "```",
               first.title or "", "", first.text, "```"]
    reply_req = session.execute(select(ApprovalRequest).where(
        ApprovalRequest.action_type == ApprovalActionType.SEND_SENSITIVE_REPLY,
        ApprovalRequest.status == ApprovalStatus.PENDING, ApprovalRequest.risk_level == RiskLevel.LOW)
    ).scalars().first()
    if reply_req is not None:
        res = st.bot.decide(str(reply_req.id), "edit", "slack:U_DEMO", "slack",
                            {"reply_text": "Evet, hafta sonu verilen siparişler pazartesi kargoya çıkar."})
        md.append(f"\nDüzenle-onayla (Slack, `{reply_req.title}`): {res.message}")
    unauthorized = st.bot._unauthorized("telegram", "999")  # noqa: SLF001 — demo: yetkisiz basış
    md.append(f"\nYetkisiz kullanıcı düğmeye bastığında: _{unauthorized.message}_ (audit: "
              "`approval.unauthorized_attempt`)")

    # 5) Günlük rapor
    report = st.reports.daily()
    deliver(session, settings, st.notifications, report)
    md += ["", f"## 5) {report.title} — kanallara giden metin", "",
           "_Günlük rapor dünün tam gününü kapsar; yukarıdaki bugünkü topluluk/organik olaylar yarınki rapora girer._",
           "", "```", report.text, "```"]
    prefixes = ("community.", "post.", "ad.", "notification.", "report.", "approval.")
    counts = session.execute(select(AuditLog.action, func.count()).group_by(AuditLog.action)
                             .order_by(AuditLog.action)).all()
    md += ["", "## Audit özeti (Aşama 4 aksiyonları)", "", "| Aksiyon | Kayıt |", "|---|---|"]
    md += [f"| `{a}` | {n} |" for a, n in counts if a.startswith(prefixes)]
    return "\n".join(md) + "\n"


def write(out: Path, text: str) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")


__all__ = ["run_ops_demo", "write"]

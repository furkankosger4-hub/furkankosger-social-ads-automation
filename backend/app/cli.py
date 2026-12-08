"""Komut satırı araçları.

    python -m app.cli demo-creatives [--brand config/brand.demo.yaml] [--out FILE] [--commit]
    python -m app.cli expire-approvals
    python -m app.cli simulate [--days 10] [--platform meta] [--out FILE] [--commit]
    python -m app.cli weekly-strategy [--brand ...] [--out FILE] [--commit]
    python -m app.cli preflight                                           # canlıya geçiş kontrolü (salt okuma)
    python -m app.cli hash-password                                       # DASHBOARD_ADMIN_PASSWORD_HASH
    python -m app.cli ops-demo [--brand ...] [--out FILE] [--commit]      # Aşama 4: topluluk/yayın/bot/rapor
    python -m app.cli seed-demo [--brand ...]                             # panel demosu / E2E için kalıcı veri

``demo-creatives`` tüm formatlarda içerik üretir, uyumluluk denetiminden geçirir,
onay kuyruğuna alır, örnek onay kararları verir ve sonuçları Markdown olarak yazar.
Varsayılan olarak veritabanı değişikliklerini geri alır (--commit ile kalıcı olur).
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.agents.creative.compliance import ComplianceChecker, ComplianceReport, CreativeText
from app.agents.creative.generator import CreativeGenerator, GenerationResult
from app.agents.creative.schemas import CreativeBrief
from app.core.brand import load_brand_config
from app.core.config import REPO_ROOT, Settings, get_settings
from app.db.models import ApprovalRequest, Creative
from app.db.session import get_engine
from app.llm.client import get_llm_client
from app.safety.approvals import ApprovalEditRejectedError, ApprovalService


APPROVER_SIM = "dashboard:simulasyon"


def _creative_md(c: Creative, req: ApprovalRequest | None) -> str:
    out = [f"#### {c.variant_label} · `{c.creative_type.value}` · açı: `{c.angle.value}`", ""]
    for label, value in (("Hook", c.hook), ("Başlık", c.headline), ("Metin", c.primary_text),
                         ("Açıklama", c.description), ("CTA", c.cta)):
        if value:
            out.append(f"- **{label}:** {value}")
    content = dict(c.content or {})
    if content.get("scenes"):
        out += ["", "| Zaman | Görsel | Seslendirme | Ekrandaki yazı |", "|---|---|---|---|"]
        out += [f"| {s['time_range']} | {s['visual']} | {s['voiceover']} | {s['on_screen_text']} |"
                for s in content["scenes"]]
    if content.get("slides"):
        out += [""] + [f"{s['index']}. **{s['headline']}** — {s['body']} _(görsel: {s['visual_brief']})_"
                       for s in content["slides"]]
    if content.get("hashtags"):
        out.append(f"- **Hashtag:** {' '.join(content['hashtags'])}")
    for mp in c.media_prompts or []:
        extra = ", ".join(x for x in (mp.get("aspect_ratio"), f"{mp['duration_seconds']} sn" if mp.get(
            "duration_seconds") else None) if x)
        out.append(f"- **Medya prompt'u ({mp['tool']}, {mp['purpose']}{', ' + extra if extra else ''}):** "
                   f"`{mp['prompt']}`")
    rep = c.compliance_report or {}
    out.append(f"- **Uyumluluk:** `{c.compliance_status.value}`"
               + (f" · ton puanı {rep['tone']['score']}/10" if rep.get("tone") and rep["tone"].get("score") else ""))
    for v in rep.get("violations", []):
        out.append(f"  - `{v['severity']}` `{v['code']}` — {v['message']}")
    if rep.get("repair_history"):
        out.append(f"  - Otomatik düzeltme denemesi: {len(rep['repair_history'])}")
    out.append(f"- **Kreatif durumu:** `{c.status.value}`"
               + (f" · onay talebi `{req.status.value}` (risk `{req.risk_level.value}`)" if req else ""))
    return "\n".join(out)


def _result_md(title: str, result: GenerationResult) -> str:
    by_target = {a.target_id: a for a in result.approvals}
    parts = [f"### {title}", "", f"_Model: `{result.model}` · varyasyon grubu `{result.variant_group}`_", ""]
    for c in result.creatives:
        parts += [_creative_md(c, by_target.get(c.id)), ""]
    return "\n".join(parts)


def _compliance_md(checker: ComplianceChecker) -> str:
    cases = [
        ("Temiz metin", "Bu hafta kavrulan çekirdekler iki günde kapında."),
        ("Yasaklı kelime + Türkçe ek", "Tazelik garantili, %100 arabica!"),
        ("Kişisel özellik sorusu (Meta politikası)", "Stresli misin? Kahven hazır."),
        ("Listede olmayan kişisel özellik (LLM incelemesine kalır)", "Uykusuz musun? Kahven hazır."),
        ("Kanıt gerektiren üstünlük iddiası", "Türkiye'nin en iyi kahvesi burada."),
        ("Kısaltılmış link", "Hemen incele: https://bit.ly/kahve"),
        ("Büyük harf ve ünlem", "HEMEN ŞİMDİ ABONE OL!!"),
    ]
    rows = ["| Durum | Metin | Sonuç | Bulgular |", "|---|---|---|---|"]
    for label, text in cases:
        rep: ComplianceReport = checker.check(CreativeText(fields={"headline": "Taze kahve", "primary_text": text},
                                                           platforms=["instagram"],
                                                           required_fields=("headline", "primary_text")))
        findings = "<br>".join(f"`{v.severity}` {v.code}" + (f" («{v.match}»)" if v.match else "")
                               for v in rep.violations) or "—"
        rows.append(f"| {label} | {text} | **{rep.status}** | {findings} |")
    return "\n".join(rows)


def demo_creatives(brand_path: str, out: Path, commit: bool) -> int:
    settings = get_settings()
    brand = load_brand_config(brand_path)
    llm = get_llm_client(settings, brand)
    engine = get_engine(settings.database_url)
    conn = engine.connect()
    trans = conn.begin()
    session = Session(bind=conn, join_transaction_mode="create_savepoint")
    try:
        checker = ComplianceChecker(brand, llm, tone_review=settings.compliance_llm_tone_review,
                                    min_tone_score=settings.compliance_min_tone_score)
        approvals = ApprovalService(session, settings)
        gen = CreativeGenerator(session, settings, brand, llm, checker, approvals)
        brief = CreativeBrief(theme="Kış sabahları için taze kahve aboneliği", offer_id="ilkay20",
                              platforms=["instagram", "facebook"], objective="sales",
                              audience_segment="Evden çalışan kahve meraklıları")
        ad = gen.generate_ad_copy(brief)
        reel = gen.generate_reel_script(brief.model_copy(update={"platforms": ["instagram", "tiktok"]}))
        carousel = gen.generate_carousel(brief)
        static = gen.generate_static_image_brief(brief)
        post = gen.generate_text_post(brief, "linkedin")

        decisions = []
        decisions.append(approvals.decide(ad.approvals[0].id, "approve", actor="dashboard:demo", channel="dashboard"))
        decisions.append(approvals.decide(ad.approvals[1].id, "edit", actor="telegram:demo", channel="telegram",
                                          edited_payload={"changes": {"headline": "Kahveseverler anlatıyor"}}))
        decisions.append(approvals.decide(ad.approvals[2].id, "reject", actor="slack:demo", channel="slack",
                                          note="Teklif bu hafta değil, gelecek hafta yayınlanacak"))
        try:
            approvals.decide(reel.approvals[0].id, "edit", actor="dashboard:demo", channel="dashboard",
                             edited_payload={"changes": {"hook": "Mucize kahve!"}})
            edit_refused = "beklenmedik şekilde kabul edildi"
        except ApprovalEditRejectedError as exc:
            edit_refused = f"reddedildi: {exc} — {json.dumps(exc.details['violations'][0], ensure_ascii=False)}"
        for r in [ad, reel, carousel, static, post]:
            for c in r.creatives:
                session.refresh(c)

        mock_note = ("> ⚠️ Bu çıktılar **deterministik mock LLM** ile üretildi (ortamda Anthropic API anahtarı yok). "
                     "Akışı, veri yapısını ve denetimleri gösterir; metin kalitesi gerçek Claude çıktısını temsil etmez."
                     if llm.name == "mock-llm" else f"> Model: `{llm.name}`")
        md = [
            "# Aşama 2 — Örnek Çıktılar", "",
            f"Marka: **{brand.brand.name}** (kurgusal demo markası, `{Path(brand_path).name}`) · "
            f"DRY_RUN={settings.dry_run}", "", mock_note, "",
            "## 1. Uyumluluk denetleyicisi — örnek vakalar", "", _compliance_md(checker), "",
            "## 2. Üretilen kreatifler", "",
            _result_md("Reklam metni A/B/C (3 psikolojik açı)", ad),
            _result_md("Reels / TikTok senaryosu", reel),
            _result_md("Carousel", carousel),
            _result_md("Statik görsel brief'i", static),
            _result_md("LinkedIn metin gönderisi", post),
            "## 3. Onay kararları (örnek)", "",
            "| Talep | Karar | Kanal | Sonuç |", "|---|---|---|---|",
        ]
        for d in decisions:
            md.append(f"| {d.title} | {d.decided_by} | {d.decision_channel} | `{d.status.value}` "
                      f"{json.dumps(d.execution_result or {}, ensure_ascii=False)} |")
        md += ["", f"Reels senaryosunda yasaklı ifadeli düzenleme denemesi **{edit_refused}**; talep beklemede kaldı.",
               "", f"Bekleyen onay sayısı: **{len(approvals.pending())}**", ""]
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("\n".join(md), encoding="utf-8")
        print(f"Yazıldı: {out}")
        if commit:
            session.commit()
            trans.commit()
        return 0
    finally:
        session.close()
        if trans.is_active:
            trans.rollback()
        conn.close()


def _fmt(v: object, suffix: str = "") -> str:
    if v is None:
        return "—"
    if isinstance(v, Decimal):
        return f"{v:.2f}{suffix}"
    return f"{v}{suffix}"


def _isolated_session(settings: Settings) -> tuple[Session, Any, Any]:
    conn = get_engine(settings.database_url).connect()
    trans = conn.begin()
    return Session(bind=conn, join_transaction_mode="create_savepoint"), conn, trans


def simulate(brand_path: str, days: int, platform: str, out: Path, commit: bool) -> int:
    from app.agents.media_buyer.simulation import Simulation
    from app.db.models import AuditLog

    settings = get_settings()
    if not settings.dry_run:
        print("Simülasyon yalnızca DRY_RUN=true ile çalışır.", file=sys.stderr)
        return 2
    brand = load_brand_config(brand_path)
    llm = get_llm_client(settings, brand)
    session, conn, trans = _isolated_session(settings)
    try:
        start = datetime.now(settings.tz).date().replace(day=1)
        sim = Simulation(session, settings, brand, llm, start, platform=platform)
        build = sim.setup()
        sim.run(days)
        c = build.campaign
        md = [
            "# Aşama 3 — DRY_RUN Medya Satın Alma Simülasyonu", "",
            f"Marka: **{brand.brand.name}** (kurgusal) · Platform: `{platform}` (SimulatedAdPlatform) · "
            f"DRY_RUN={settings.dry_run} · LLM: `{llm.name}` · Başlangıç: {start} · {days} gün", "",
            "> Hiçbir gerçek API çağrısı yapılmadı. Platform metrikleri simülatörün performans profillerinden "
            "(kazanan / kaybeden / yorgun) üretildi; kural motoru, hard-cap, onay kuyruğu ve audit gerçek kodla "
            "çalıştı.", "",
            "## Ayarlar", "",
            f"- Hedef ROAS ≥ {settings.target_roas} · Hedef CPA ≤ {settings.target_cpa} {settings.currency}",
            f"- Günlük tavan {settings.daily_spend_hard_cap} · Aylık tavan {settings.monthly_budget_cap} "
            f"{settings.currency} · Otomatik artış ≤ %{settings.max_auto_budget_increase_pct}/gün",
            f"- Zarar kes: harcama > {settings.kill_switch_cpa_multiplier}× CPA ve 0 dönüşüm · ROAS "
            f"{settings.kill_switch_roas_consecutive_days} gün üst üste < hedef",
            f"- Ölçekle: ROAS > hedef ve frekans < {settings.scaling_max_frequency} · Yorgunluk: CTR "
            f"{settings.fatigue_lookback_days} günde −%{settings.fatigue_ctr_drop_pct}+ ve frekans > "
            f"{settings.fatigue_min_frequency}", "",
            "## Kurulum", "",
            f"- 3 kreatif varyasyonu (A/B/C) üretildi, uyumluluk denetiminden geçti ve onaylandı (`{APPROVER_SIM}`).",
            f"- Kampanya **{c.name}** platformda PAUSED kuruldu: {build.push.details.get('created')}",
            f"- Yayına alma: `{build.launch.outcome if build.launch else '—'}` → onaylandı → kampanya `{c.status.value}`",
            "", "Örnek UTM'li hedef URL:", "", f"`{c.ad_sets[0].ads[0].destination_url}`", "",
            "## Günlük seyir", "",
            "| Gün | Hesap harcaması | Reklam seti | Harcama | ROAS | CTR % | Frekans | Sonraki sabah durum / bütçe |",
            "|---|---|---|---|---|---|---|---|",
        ]
        for d in sim.days:
            for i, a in enumerate(d.ad_sets):
                md.append(f"| {d.day if i == 0 else ''} | {_fmt(d.account_spend) if i == 0 else ''} | {a['name']} | "
                          f"{_fmt(a['budget_used'])} | {_fmt(a['roas'])} | {_fmt(a['ctr_pct'])} | "
                          f"{_fmt(a['frequency'])} | `{a['status_after']}` / {_fmt(a['budget_after'])} |")
        md += ["", "## Ajan kararları (sabah optimizer çalışmaları)", "",
               "| Veri günü (ertesi sabah değerlendirildi) | Kural | Varlık | Sonuç | Gerekçe |", "|---|---|---|---|---|"]
        for d in sim.days:
            assert d.run is not None
            for t in d.run.triggers:
                md.append(f"| {d.day} | `{t.rule}` | {t.entity_name} | **{t.outcome}** | {t.reason} |")
            if d.run.skipped_reason:
                md.append(f"| {d.day} | — | — | — | {d.run.skipped_reason} |")
        md += ["", "## Bekleyen onaylar (insan kararı gerekiyor)", ""]
        md += [f"- **{p.title}** · `{p.action_type.value}` · risk `{p.risk_level.value}`" for p in sim.pending()] \
            or ["- yok"]
        sample = session.execute(select(AuditLog).where(AuditLog.action == "rule.triggered")
                                 .order_by(AuditLog.id)).scalars().first()
        if sample is not None:
            md += ["", "## Örnek audit kaydı (`rule.triggered`)", "", "```json",
                   json.dumps({"action": sample.action, "outcome": sample.outcome.value, "dry_run": sample.dry_run,
                               "entity_type": sample.entity_type, "decision": sample.decision},
                              ensure_ascii=False, indent=2), "```"]
        from app.agents.strategy.weekly import WeeklyStrategyAgent

        strat = WeeklyStrategyAgent(session, settings, brand, llm, None, now=sim.clock).run()
        md += ["", "## M1 — Haftalık strateji raporu (simülasyon verisiyle)", "",
               f"_Dönem {strat.report.period_start} – {strat.report.period_end} · model `{strat.report.generated_by}`_",
               "", strat.output.summary, "", "| Açı | Harcama | ROAS | CTR % | CPA |", "|---|---|---|---|---|"]
        for angle, k in strat.snapshot["by_angle"].items():
            md.append(f"| {angle} | {k['spend']:.2f} | {k['roas']} | {k['ctr_pct']} | {k['cpa']} |")
        md += ["", "Hook önerileri:", ""] + [f"- `{h.angle}` {h.text} — _{h.evidence}_"
                                             for h in strat.output.winning_hooks[:5]]
        md += ["", "Gelecek hafta brief'leri:", ""] + [f"- {b.theme} · odak `{b.angle_focus}` · teklif `{b.offer_id}`"
                                                       for b in strat.output.next_week_briefs]
        md += ["", "Veri boşlukları:", ""] + ([f"- {g}" for g in strat.data_gaps] or ["- yok"])
        counts = session.execute(select(AuditLog.action, func.count()).group_by(AuditLog.action)
                                 .order_by(AuditLog.action)).all()
        md += ["", "## Audit özeti", "", "| Aksiyon | Kayıt |", "|---|---|"]
        md += [f"| `{a}` | {n} |" for a, n in counts]
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("\n".join(md) + "\n", encoding="utf-8")
        print(f"Yazıldı: {out}")
        if commit:
            session.commit()
            trans.commit()
        return 0
    finally:
        session.close()
        if trans.is_active:
            trans.rollback()
        conn.close()


def weekly_strategy(brand_path: str, out: Path, commit: bool) -> int:
    from app.agents.strategy.weekly import WeeklyStrategyAgent
    from app.integrations.ads.factory import has_credentials
    from app.integrations.meta.ad_library import MetaAdLibraryClient

    settings = get_settings()
    brand = load_brand_config(brand_path)
    llm = get_llm_client(settings, brand)
    library = MetaAdLibraryClient(settings) if has_credentials(settings, "meta") else None
    session, conn, trans = _isolated_session(settings)
    try:
        res = WeeklyStrategyAgent(session, settings, brand, llm, library).run()
        o = res.output
        md = [f"# {o.title}", "", o.summary, "", "## İçerik temaları", ""]
        md += [f"- **{t.name}** ({', '.join(t.formats)}) — {t.why}" for t in o.content_themes]
        md += ["", "## Hook'lar", ""] + [f"- `{h.angle}` {h.text} — _{h.evidence}_" for h in o.winning_hooks]
        md += ["", "## Teklif açıları", ""] + [f"- {x.angle} (`{x.offer_id}`) — {x.rationale}" for x in o.offer_angles]
        md += ["", "## Kitle hipotezleri", ""] + [f"- **{x.segment}:** {x.hypothesis} · test: {x.test_design} · "
                                                   f"başarı: {x.success_metric}" for x in o.audience_hypotheses]
        md += ["", "## Rakip içgörüleri", ""] + ([f"- **{x.competitor}** [{x.source}] {x.observation} → "
                                                  f"{x.implication}" for x in o.competitor_insights] or ["- yok"])
        md += ["", "## Veri boşlukları", ""] + ([f"- {g}" for g in res.data_gaps] or ["- yok"])
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("\n".join(md) + "\n", encoding="utf-8")
        print(f"Yazıldı: {out}")
        if commit:
            session.commit()
            trans.commit()
        return 0
    finally:
        session.close()
        if trans.is_active:
            trans.rollback()
        conn.close()


def expire_approvals() -> int:
    from app.db.session import session_scope

    settings = get_settings()
    with session_scope(settings.database_url) as session:
        n = ApprovalService(session, settings).expire_stale()
    print(f"Süresi dolan talep: {n}")
    return 0


def ops_demo(brand_path: str, out: Path, commit: bool) -> int:
    from app.ops_demo import run_ops_demo, write

    settings = get_settings()
    if not settings.dry_run:
        print("Demo yalnızca DRY_RUN=true ile çalışır.", file=sys.stderr)
        return 2
    brand = load_brand_config(brand_path)
    session, conn, trans = _isolated_session(settings)
    try:
        write(out, run_ops_demo(session, settings, brand, get_llm_client(settings, brand)))
        print(f"Yazıldı: {out}")
        if commit:
            session.commit()
            trans.commit()
        return 0
    finally:
        session.close()
        if trans.is_active:
            trans.rollback()
        conn.close()


def seed_demo(brand_path: str) -> int:
    """Ops demosunu bugüne hizalı olarak çalıştırır ve kalıcı yazar (yalnızca DRY_RUN, üretim dışı, boş DB)."""
    from datetime import timedelta

    from app.db.models import Campaign
    from app.ops_demo import run_ops_demo

    settings = get_settings()
    if not settings.dry_run or settings.app_env == "production":
        print("seed-demo yalnızca DRY_RUN=true ve APP_ENV!=production ile çalışır.", file=sys.stderr)
        return 2
    brand = load_brand_config(brand_path)
    session, conn, trans = _isolated_session(settings)
    try:
        if session.execute(select(func.count()).select_from(Campaign)).scalar_one():
            print("Veritabanında zaten kampanya var; seed-demo yalnızca boş bir demo/E2E veritabanına yazılır.",
                  file=sys.stderr)
            return 2
        start = datetime.now(settings.tz).date() - timedelta(days=5)
        run_ops_demo(session, settings, brand, get_llm_client(settings, brand), start=start)
        session.commit()
        trans.commit()
        print("Demo verisi yazıldı.")
        return 0
    finally:
        session.close()
        if trans.is_active:
            trans.rollback()
        conn.close()


def preflight_cmd() -> int:
    import redis

    from app.integrations.ads.factory import get_ad_platform
    from app.preflight import Preflight, render

    settings = get_settings()
    try:
        engine = get_engine(settings.database_url)
    except Exception as exc:  # geçersiz URL: rapora yaz
        print(f"Veritabanı motoru kurulamadı: {exc}", file=sys.stderr)
        engine = None
    checks = Preflight(settings, engine, ad_factory=lambda p: get_ad_platform(settings, p),
                       redis_ping=lambda: bool(redis.Redis.from_url(settings.redis_url, socket_timeout=3).ping())
                       ).run()
    print(render(checks))
    return 1 if any(c.status == "FAIL" for c in checks) else 0


def hash_password_cmd() -> int:
    """DASHBOARD_ADMIN_PASSWORD_HASH üretir. Şifre terminalden gizli okunur, hiçbir yere yazılmaz."""
    import getpass

    from app.api.auth import hash_password

    pw = getpass.getpass("Panel şifresi (en az 12 karakter): ")
    if pw != getpass.getpass("Tekrar: "):
        print("Şifreler eşleşmiyor.", file=sys.stderr)
        return 1
    try:
        print(hash_password(pw))
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="app.cli")
    sub = p.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("demo-creatives")
    d.add_argument("--brand", default=str(REPO_ROOT / "config" / "brand.demo.yaml"))
    d.add_argument("--out", default=str(REPO_ROOT / "docs" / "examples" / "stage2_samples.md"))
    d.add_argument("--commit", action="store_true")
    sub.add_parser("expire-approvals")
    sm = sub.add_parser("simulate")
    sm.add_argument("--brand", default=str(REPO_ROOT / "config" / "brand.demo.yaml"))
    sm.add_argument("--days", type=int, default=10)
    sm.add_argument("--platform", choices=["meta"], default="meta")  # TikTok video varlığı gerektirir
    sm.add_argument("--out", default=str(REPO_ROOT / "docs" / "examples" / "stage3_simulation.md"))
    sm.add_argument("--commit", action="store_true")
    ws = sub.add_parser("weekly-strategy")
    ws.add_argument("--brand", default=str(REPO_ROOT / "config" / "brand.demo.yaml"))
    ws.add_argument("--out", default=str(REPO_ROOT / "docs" / "examples" / "stage3_weekly_strategy.md"))
    ws.add_argument("--commit", action="store_true")
    sub.add_parser("hash-password")
    sub.add_parser("preflight")
    od = sub.add_parser("ops-demo")
    od.add_argument("--brand", default=str(REPO_ROOT / "config" / "brand.demo.yaml"))
    od.add_argument("--out", default=str(REPO_ROOT / "docs" / "examples" / "stage4_operations.md"))
    od.add_argument("--commit", action="store_true")
    sd = sub.add_parser("seed-demo")
    sd.add_argument("--brand", default=str(REPO_ROOT / "config" / "brand.demo.yaml"))
    args = p.parse_args(argv)
    if args.cmd == "demo-creatives":
        return demo_creatives(args.brand, Path(args.out), args.commit)
    if args.cmd == "simulate":
        return simulate(args.brand, args.days, args.platform, Path(args.out), args.commit)
    if args.cmd == "preflight":
        return preflight_cmd()
    if args.cmd == "hash-password":
        return hash_password_cmd()
    if args.cmd == "ops-demo":
        return ops_demo(args.brand, Path(args.out), args.commit)
    if args.cmd == "seed-demo":
        return seed_demo(args.brand)
    if args.cmd == "weekly-strategy":
        return weekly_strategy(args.brand, Path(args.out), args.commit)
    return expire_approvals()


if __name__ == "__main__":
    sys.exit(main())

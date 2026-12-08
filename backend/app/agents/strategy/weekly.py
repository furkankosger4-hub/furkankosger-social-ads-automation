"""M1 — Haftalık strateji ve rakip istihbaratı ajanı.

Girdiler:
  1. Kendi performansımız (metrics_daily): hesap toplamı (bu hafta / önceki hafta / KPI hedefleri),
     kreatif açısına göre kırılım, en iyi / en kötü kreatifler, kural motoru aksiyonları.
  2. Rakip kaynakları: Meta Ad Library API (varsa ve sonuç dönerse) + config/competitors.yaml manuel notları.
Çıktı: strategy_reports satırı (temalar, hook'lar, teklif açıları, kitle hipotezleri, rakip içgörüleri)
ve gelecek haftanın kreatif brief'leri (CreativeGenerator'a doğrudan verilebilir).

Uydurma önleme: LLM'e yalnızca verilen rakamları ve kaynakları kullanması, veri yoksa "hipotez"
demesi söylenir; çıktıdaki teklif kimlikleri marka rehberine karşı doğrulanır, bilinmeyenler atılır.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml
from sqlalchemy import func, literal_column, select
from sqlalchemy.orm import Session

from app.agents.creative.schemas import CreativeBrief
from app.agents.strategy.schemas import StrategyOutput
from app.core.brand import BrandConfig
from app.core.config import REPO_ROOT, Settings
from app.core.http import PlatformError
from app.db.enums import ActorType, AuditOutcome, EntityLevel, ReportType
from app.db.models import Ad, AuditLog, Creative, MetricsDaily, StrategyReport
from app.integrations.meta.ad_library import MetaAdLibraryClient
from app.llm.client import LLMClient
from app.safety.audit import record_audit, to_jsonable

log = logging.getLogger(__name__)
AGENT_ID = "strategy_agent"


def _ratio(a: Any, b: Any, k: int = 1) -> float | None:
    return round(float(a) * k / float(b), 4) if b else None


def _kpis(spend: Any, imps: Any, clicks: Any, conv: Any, value: Any) -> dict[str, Any]:
    return {"spend": float(spend or 0), "impressions": int(imps or 0), "clicks": int(clicks or 0),
            "conversions": float(conv or 0), "conversion_value": float(value or 0),
            "roas": _ratio(value, spend), "cpa": _ratio(spend, conv), "ctr_pct": _ratio(clicks, imps, 100)}


@dataclass
class CompetitorSource:
    competitor: str
    kind: str          # ad_library / manuel_not
    text: str
    url: str | None = None


@dataclass
class StrategyRunResult:
    report: StrategyReport
    output: StrategyOutput
    snapshot: dict[str, Any]
    sources: list[CompetitorSource] = field(default_factory=list)
    data_gaps: list[str] = field(default_factory=list)


class WeeklyStrategyAgent:
    def __init__(self, session: Session, settings: Settings, brand: BrandConfig, llm: LLMClient,
                 ad_library: MetaAdLibraryClient | None = None,
                 now: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self.session = session
        self.settings = settings
        self.brand = brand
        self.llm = llm
        self.ad_library = ad_library
        self.now = now

    # --- 1) Performans --------------------------------------------------------
    def _account(self, start: date, end: date) -> dict[str, Any]:
        row = self.session.execute(select(
            func.sum(MetricsDaily.spend), func.sum(MetricsDaily.impressions), func.sum(MetricsDaily.clicks),
            func.sum(MetricsDaily.conversions), func.sum(MetricsDaily.conversion_value),
        ).where(MetricsDaily.entity_level == EntityLevel.ACCOUNT, MetricsDaily.metric_date.between(start, end),
                MetricsDaily.currency == self.settings.currency)).one()
        return _kpis(*row)

    def performance_snapshot(self, start: date, end: date) -> dict[str, Any]:
        s = self.settings
        prev_start, prev_end = start - timedelta(days=7), start - timedelta(days=1)
        ad_rows = (select(Creative.id, Creative.variant_label, Creative.angle, Creative.creative_type,
                          Creative.hook, Creative.headline,
                          func.sum(MetricsDaily.spend), func.sum(MetricsDaily.impressions),
                          func.sum(MetricsDaily.clicks), func.sum(MetricsDaily.conversions),
                          func.sum(MetricsDaily.conversion_value))
                   .join(Ad, MetricsDaily.ad_id == Ad.id).join(Creative, Ad.creative_id == Creative.id)
                   .where(MetricsDaily.entity_level == EntityLevel.AD, MetricsDaily.metric_date.between(start, end),
                          MetricsDaily.currency == s.currency)
                   .group_by(Creative.id))
        creatives = []
        by_angle: dict[str, list[Any]] = {}
        for cid, label, angle, ctype, hook, headline, *m in self.session.execute(ad_rows):
            creatives.append({"creative_id": str(cid), "label": label, "angle": angle.value, "type": ctype.value,
                              "hook": hook, "headline": headline, **_kpis(*m)})
            acc = by_angle.setdefault(angle.value, [Decimal(0), 0, 0, Decimal(0), Decimal(0)])
            for i, v in enumerate(m):
                acc[i] += v or 0
        min_spend = float(s.target_cpa)
        ranked = sorted([c for c in creatives if c["spend"] >= min_spend and c["roas"] is not None],
                        key=lambda c: c["roas"], reverse=True)
        rule_name = literal_column("audit_logs.decision ->> 'rule'")
        actions = dict(self.session.execute(
            select(rule_name, func.count())
            .where(AuditLog.action == "rule.triggered",
                   AuditLog.decision["at"].astext >= f"{start.isoformat()}T00",
                   AuditLog.decision["at"].astext < f"{(end + timedelta(days=1)).isoformat()}T00")
            .group_by(rule_name)).all())
        return {
            "period": {"start": start.isoformat(), "end": end.isoformat()},
            "currency": s.currency,
            "targets": {"roas": float(s.target_roas), "cpa": float(s.target_cpa), "ctr_pct": float(s.target_ctr_pct)},
            "account": self._account(start, end),
            "previous_week": self._account(prev_start, prev_end),
            "by_angle": {k: _kpis(*v) for k, v in by_angle.items()},
            "top_creatives": ranked[:3],
            "bottom_creatives": ranked[::-1][:3] if len(ranked) > 3 else [],
            "min_spend_for_ranking": min_spend,
            "rule_actions": actions,
        }

    # --- 2) Rakipler ------------------------------------------------------------
    def competitor_sources(self, gaps: list[str]) -> list[CompetitorSource]:
        path = Path(self.settings.competitors_config_path)
        path = path if path.is_absolute() else REPO_ROOT / path
        if not path.exists():
            gaps.append(f"Rakip listesi yok ({path.name}); rakip içgörüsü üretilmedi.")
            return []
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        sources: list[CompetitorSource] = []
        for comp in data.get("competitors", []):
            name = comp.get("name", "?")
            for note in comp.get("notes", []) or []:
                sources.append(CompetitorSource(name, "manuel_not", str(note)))
            page_id = str(comp.get("facebook_page_id") or "")
            if not page_id:
                continue
            if self.ad_library is None:
                gaps.append(f"{name}: Ad Library istemcisi yapılandırılmamış.")
                continue
            try:
                ads = self.ad_library.search(page_ids=[page_id], limit=20)
            except (PlatformError, ValueError) as exc:
                gaps.append(f"{name}: Ad Library sorgusu başarısız ({exc}).")
                continue
            if not ads:
                gaps.append(f"{name}: Ad Library sonuç döndürmedi (TR ticari reklamları API kapsamı dışında "
                            f"olabilir).")
            for ad in ads[:10]:
                text = " | ".join(ad.titles[:1] + ad.bodies[:1])[:400]
                sources.append(CompetitorSource(name, "ad_library", f"{text} (yayında: {ad.active_days_hint})",
                                                ad.snapshot_url))
        return sources

    # --- 3) LLM -----------------------------------------------------------------
    def _system(self) -> str:
        b, a = self.brand.brand, self.brand.audience
        offers = [o.model_dump(mode="json") for o in self.brand.offers]
        return f"""Sen {b.name} markası için çalışan kıdemli bir performans pazarlaması stratejistisin. Türkçe yazarsın.
Marka: {b.value_proposition} (iş modeli: {b.business_model}, site: {b.website_url})
Hedef kitle: {a.demographics}; acı noktaları: {"; ".join(a.pain_points) or "-"}
Geçerli teklifler (yalnızca bunların id'lerini kullan): {json.dumps(offers, ensure_ascii=False)}

Kesin kurallar:
- Rakamları YALNIZCA verilen performans verisinden al; hesaplama yaparsan kaynağını belirt.
- Veri yetersizse bunu söyle ve öneriyi "hipotez" olarak işaretle; veri uydurma.
- Rakip içgörüleri YALNIZCA verilen rakip kaynaklarına dayanmalı; kaynak yoksa competitor_insights boş kalsın.
- Kişisel özellik varsayan, sağlık/finans vaadi içeren veya platform politikalarını ihlal eden öneri yapma.
- Teklif açılarında listede olmayan indirim/kod önerme."""

    def _prompt(self, snapshot: dict[str, Any], sources: list[CompetitorSource], gaps: list[str]) -> str:
        comp = "\n".join(f"- [{s.kind}] {s.competitor}: {s.text}" for s in sources) or "- (kaynak yok)"
        return (f"Dönem: {snapshot['period']['start']} – {snapshot['period']['end']}\n\n"
                f"# Performans verisi (JSON)\n{json.dumps(snapshot, ensure_ascii=False, indent=1)}\n\n"
                f"# Rakip kaynakları\n{comp}\n\n# Bilinen veri boşlukları\n"
                + ("\n".join(f"- {g}" for g in gaps) or "- yok")
                + "\n\nGelecek hafta için içerik temaları, kazanan hook'lar, teklif açıları, kitle hipotezleri "
                  "(test tasarımıyla), rakip içgörüleri ve 1-5 kreatif brief'i üret.")

    # --- Çalıştır -------------------------------------------------------------
    def run(self, period_end: date | None = None) -> StrategyRunResult:
        today = self.now().astimezone(self.settings.tz).date()
        end = period_end or today - timedelta(days=1)
        start = end - timedelta(days=6)
        gaps: list[str] = []
        snapshot = self.performance_snapshot(start, end)
        if snapshot["account"]["spend"] == 0:
            gaps.append("Bu dönemde reklam harcaması yok; öneriler performans verisine değil hipotezlere dayanır.")
        sources = self.competitor_sources(gaps)
        res = self.llm.generate(task="strategy.weekly", system=self._system(),
                                prompt=self._prompt(snapshot, sources, gaps), output_type=StrategyOutput)
        out = res.output
        valid_offers = {o.id for o in self.brand.offers}
        for item in [*out.offer_angles, *out.next_week_briefs]:
            if item.offer_id and item.offer_id not in valid_offers:
                gaps.append(f"LLM bilinmeyen teklif önerdi ({item.offer_id}); kaldırıldı.")
                item.offer_id = None
        all_gaps = gaps + out.data_gaps
        report = StrategyReport(
            report_type=ReportType.WEEKLY_STRATEGY, period_start=start, period_end=end, title=out.title[:200],
            summary=out.summary,
            content_themes=[t.model_dump() for t in out.content_themes],
            winning_hooks=[h.model_dump() for h in out.winning_hooks],
            offer_angles=[o.model_dump() for o in out.offer_angles],
            audience_hypotheses=[a.model_dump() for a in out.audience_hypotheses],
            competitor_insights=[c.model_dump() for c in out.competitor_insights],
            performance_snapshot=to_jsonable({**snapshot, "next_week_briefs": [b.model_dump() for b in
                                                                               out.next_week_briefs],
                                              "data_gaps": all_gaps}),
            sources=to_jsonable([s.__dict__ for s in sources]),
            generated_by=res.model,
        )
        self.session.add(report)
        self.session.flush()
        record_audit(
            self.session, actor_type=ActorType.AGENT, actor_id=AGENT_ID, action="strategy.weekly_report",
            outcome=AuditOutcome.SUCCESS, dry_run=self.settings.dry_run,
            reason=f"Haftalık strateji raporu üretildi ({start}–{end})",
            inputs={"spend": snapshot["account"]["spend"], "sources": len(sources), "gaps": all_gaps,
                    "model": res.model, "mock": res.mock},
            entity_type="strategy_report", entity_id=report.id,
        )
        return StrategyRunResult(report, out, snapshot, sources, all_gaps)

    @staticmethod
    def briefs(report: StrategyReport) -> list[CreativeBrief]:
        """Rapordaki brief'leri CreativeGenerator girdisine dönüştürür (strategy_report_id bağlı)."""
        out = []
        for b in (report.performance_snapshot or {}).get("next_week_briefs", []):
            out.append(CreativeBrief(theme=b["theme"], offer_id=b.get("offer_id"), platforms=b["platforms"],
                                     audience_segment=b.get("audience_segment"), strategy_report_id=report.id,
                                     notes=f"Odak açı: {b['angle_focus']}"))
        return out


__all__ = ["CompetitorSource", "StrategyRunResult", "WeeklyStrategyAgent"]

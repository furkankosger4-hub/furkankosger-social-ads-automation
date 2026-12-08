"""DRY_RUN / anahtarsız geliştirme için deterministik LLM.

Çıktılar marka rehberindeki alanlardan (ad, değer önerisi, acı noktaları,
teklifler) şablonla üretilir. Amaç akışın uçtan uca çalışması ve testlerin
tekrarlanabilir olmasıdır; metin kalitesi gerçek Claude çıktısını temsil etmez.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any, TypeVar

from pydantic import BaseModel

from app.agents.creative.schemas import (
    AdCopySet,
    AdCopyVariant,
    CarouselPost,
    CarouselSlide,
    MediaPrompt,
    ReelScene,
    ReelScript,
    RepairedAdCopyVariant,
    StaticImageBrief,
    TextPost,
    ToneReview,
)
from app.agents.community.schemas import IntentClassification
from app.agents.strategy.schemas import (
    AudienceHypothesis,
    CompetitorInsight,
    ContentTheme,
    Hook,
    NextBrief,
    OfferAngle,
    StrategyOutput,
)
from app.core.brand import BrandConfig
from app.llm.client import LLMError, LLMResult

T = TypeVar("T", bound=BaseModel)

MOCK_MODEL = "mock-llm"


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


class MockLLMClient:
    def __init__(self, brand: BrandConfig) -> None:
        self.brand = brand
        self.calls: list[dict[str, Any]] = []
        self._builders: dict[type[BaseModel], Callable[[str], BaseModel]] = {
            AdCopySet: self._ad_copy_set,
            RepairedAdCopyVariant: self._repair,
            ReelScript: self._reel,
            CarouselPost: self._carousel,
            StaticImageBrief: self._static,
            TextPost: self._text_post,
            ToneReview: lambda _p: ToneReview(score=8, on_brand=True, issues=[]),
            StrategyOutput: self._strategy,
            IntentClassification: self._classify,
        }

    @property
    def name(self) -> str:
        return MOCK_MODEL

    def generate(self, *, task: str, system: str, prompt: str, output_type: type[T]) -> LLMResult[T]:
        self.calls.append({"task": task, "output_type": output_type.__name__, "prompt": prompt})
        builder = self._builders.get(output_type)
        if builder is None:
            raise LLMError(f"MockLLMClient {output_type.__name__} üretemiyor")
        out = builder(prompt)
        assert isinstance(out, output_type)
        return LLMResult(output=out, model=MOCK_MODEL, usage={}, mock=True)

    # ------------------------------------------------------------------
    @property
    def _pain(self) -> str:
        return self.brand.audience.pain_points[0] if self.brand.audience.pain_points else "zaman kaybı"

    @property
    def _offer(self) -> str:
        return self.brand.offers[0].description if self.brand.offers else "Bu haftaya özel avantaj"

    @staticmethod
    def _theme(prompt: str) -> str:
        m = re.search(r"Tema:\s*(.+)", prompt)
        return m.group(1).strip() if m else "yeni sezon"

    def _variant(self, angle: str) -> AdCopyVariant:
        b = self.brand.brand
        g = self.brand.guardrails
        if angle == "pain_point":
            v = AdCopyVariant(
                angle="pain_point",
                hook=f"{self._pain} canını mı sıkıyor?",
                headline="Bu derde pratik bir çözüm",
                primary_text=(
                    f"{self._pain} günlük hayatını zorlaştırmasın. {b.value_proposition} "
                    "Nasıl çalıştığını incele, sana uygun olanı seç."
                ),
                description="Detaylar sayfada",
                cta="LEARN_MORE",
                rationale="Kitlenin bilinen acı noktasıyla açılıyor, çözümü sakin bir dille sunuyor.",
            )
        elif angle == "social_proof":
            v = AdCopyVariant(
                angle="social_proof",
                hook="Müşterilerimiz ne diyor?",
                headline="Kullanıcılarımız anlatıyor",
                primary_text=(
                    f"{b.name} kullanıcılarının yorumlarına göz at. {b.value_proposition} "
                    "Deneyimleri okuyup kendin karar ver."
                ),
                description="Gerçek kullanıcı yorumları",
                cta="SHOP_NOW",
                rationale="Sosyal kanıt, kararsız kitlede güven eşiğini düşürür.",
            )
        else:
            v = AdCopyVariant(
                angle="urgency_offer",
                hook="Bu fırsat hafta sonu bitiyor",
                headline="Sınırlı süreli avantaj",
                primary_text=f"{self._offer}. {b.value_proposition} Kampanya süresince geçerli.",
                description="Kampanya koşulları sayfada",
                cta="GET_OFFER",
                rationale="Net teklif ve süre sınırı, sıcak kitlede dönüşümü hızlandırır.",
            )
        v.headline = _clip(v.headline, g.max_headline_chars)
        v.primary_text = _clip(v.primary_text, g.max_primary_text_chars)
        return v

    def _classify(self, prompt: str) -> IntentClassification:
        """Anahtar kelime sezgisi (yalnızca DRY_RUN/test; gerçek sınıflandırma Claude ile yapılır)."""
        m = re.search(r"<<<\n(.*)\n>>>", prompt, re.S)
        text = (m.group(1) if m else prompt).lower()
        rules: list[tuple[str, tuple[str, ...], float]] = [
            ("complaint", ("rezalet", "berbat", "memnun değil", "şikayet", "şikâyet", "kötü", "iade"), -0.7),
            ("support_request", ("sipariş", "kargo", "gelmedi", "nerede kaldı", "hesab"), -0.2),
            ("purchase_intent", ("fiyat", "kaç tl", "nasıl alabilirim", "nereden al", "link", "satın", "stok"), 0.3),
            ("praise", ("harika", "teşekkür", "bayıldım", "çok güzel", "efsane", "süper"), 0.8),
        ]
        for intent, words, sentiment in rules:
            if any(w in text for w in words):
                reply = {"complaint": "Yaşadığın sorun için üzgünüz. Detayları DM'den yazarsan ekibimiz hemen ilgilenecek.",
                         "support_request": "Hemen kontrol edelim; sipariş numaranı DM'den paylaşır mısın?",
                         }.get(intent)
                return IntentClassification(intent=intent, confidence=0.9, sentiment=sentiment,  # type: ignore[arg-type]
                                            is_sensitive=intent == "complaint", summary=f"Mock: {intent}",
                                            suggested_reply=reply)
        if "?" in text:
            return IntentClassification(intent="question", confidence=0.85, sentiment=0.0, is_sensitive=False,
                                        summary="Mock: soru",
                                        suggested_reply=f"Güzel soru! {self.brand.brand.value_proposition}")
        return IntentClassification(intent="other", confidence=0.6, sentiment=0.0, is_sensitive=False,
                                    summary="Mock: diğer", suggested_reply=None)

    def _strategy(self, prompt: str) -> StrategyOutput:
        """Girdideki performans JSON'u ve rakip satırlarından şablonla rapor (uydurma rakam içermez)."""
        a = self.brand.audience
        m = re.search(r"# Performans verisi \(JSON\)\n(.*?)\n\n# Rakip", prompt, re.S)
        snap: dict[str, Any] = json.loads(m.group(1)) if m else {}
        acct = snap.get("account", {})
        angles = snap.get("by_angle", {})
        ranked = sorted(angles, key=lambda k: angles[k].get("roas") or 0, reverse=True)
        best = ranked[0] if len(ranked) > 1 and angles[ranked[0]].get("roas") != angles[ranked[1]].get("roas") \
            else None
        top = snap.get("top_creatives", [])
        comps = re.findall(r"^- \[(\w+)\] ([^:]+): (.+)$", prompt, re.M)
        offer_id = self.brand.offers[0].id if self.brand.offers else None
        pains = a.pain_points or ["zaman kaybı"]
        summary = (f"Dönem harcaması {acct.get('spend', 0)} {snap.get('currency', '')}, ROAS {acct.get('roas')}, "
                   f"CPA {acct.get('cpa')}. "
                   + (f"En yüksek ROAS'lı açı: {best}. " if best else "Açı karşılaştırması için veri yok. ")
                   + "Bu rapor deterministik mock LLM ile üretildi; öneriler şablondur.")
        hooks = [Hook(text=c["hook"] or c["headline"] or "-", angle=c["angle"],
                      evidence=f"ROAS {c['roas']}, harcama {c['spend']}") for c in top[:3]]
        hooks += [Hook(text=f"“{p}” sorununa pratik çözüm", angle="pain_point", evidence="hipotez (veri yok)") for p in pains]
        hooks += [Hook(text="Kullanıcılarımız anlatıyor", angle="social_proof", evidence="hipotez (veri yok)"),
                  Hook(text="Bu hafta sona eriyor", angle="urgency_offer", evidence="hipotez (veri yok)")]
        return StrategyOutput(
            title=f"Haftalık strateji · {snap.get('period', {}).get('start', '')}",
            summary=summary,
            content_themes=[ContentTheme(name=f"{p} için pratik çözüm", why="Marka rehberindeki acı noktası",
                                         formats=["reels", "carousel"]) for p in pains[:2]]
            + [ContentTheme(name="Kullanıcı deneyimleri", why="Sosyal kanıt açısı testi", formats=["reels"]),
               ContentTheme(name="Nasıl yapılır içerikleri", why="Eğitici içerik organik erişim için",
                            formats=["carousel"])],
            winning_hooks=hooks[:8],
            offer_angles=[OfferAngle(angle="İlk alışveriş avantajı", offer_id=offer_id,
                                     rationale="Rehberdeki geçerli teklif")],
            audience_hypotheses=[
                AudienceHypothesis(segment=a.demographics, hypothesis=f"{pains[0]} vurgusu bu kitlede CTR'ı artırır",
                                   test_design="2 reklam seti × 3 gün, eşit bütçe", success_metric="CTR ve CPA"),
                AudienceHypothesis(segment="Site ziyaretçileri (yeniden hedefleme)",
                                   hypothesis="Teklif açısı sıcak kitlede ROAS'ı yükseltir",
                                   test_design="Teklif vs sosyal kanıt, 5 gün", success_metric="ROAS"),
            ],
            competitor_insights=[CompetitorInsight(competitor=name.strip(), observation=text.strip(),
                                                   implication="Farklılaşacak bir hook test edilmeli", source=kind)
                                 for kind, name, text in comps[:10]],
            next_week_briefs=[NextBrief(theme=f"{pains[0]} için pratik çözüm",
                                        angle_focus=best or "pain_point",  # type: ignore[arg-type]
                                        offer_id=offer_id, platforms=["instagram", "facebook"])],
            data_gaps=[] if acct.get("spend") else ["Performans verisi yok"],
        )

    def _ad_copy_set(self, prompt: str) -> AdCopySet:
        return AdCopySet(variants=[self._variant(a) for a in ("pain_point", "social_proof", "urgency_offer")])

    def _repair(self, prompt: str) -> RepairedAdCopyVariant:
        m = re.search(r"angle=(pain_point|social_proof|urgency_offer)", prompt)
        angle = m.group(1) if m else "pain_point"
        return RepairedAdCopyVariant(variant=self._variant(angle), changes=["Mock: güvenli şablona dönüldü"])

    def _hashtags(self) -> list[str]:
        base = re.sub(r"\W+", "", self.brand.brand.name.lower()) or "marka"
        return [f"#{base}", "#yenisezon", "#keşfet"][: self.brand.guardrails.max_hashtags]

    def _reel(self, prompt: str) -> ReelScript:
        theme = self._theme(prompt)
        return ReelScript(
            title=f"{theme} — 20 sn dikey video",
            hook=f"{self._pain}? 3 saniyede çözümü gör.",
            scenes=[
                ReelScene(time_range="0-3s", visual="Yakın plan: sorunu yaşayan kişi, hafif hayal kırıklığı",
                          voiceover=f"{self._pain} tanıdık geldi mi?", on_screen_text="Tanıdık mı?"),
                ReelScene(time_range="3-10s", visual="Ürünün kullanımı, hızlı kesmeler",
                          voiceover=self.brand.brand.value_proposition, on_screen_text="Pratik çözüm"),
                ReelScene(time_range="10-17s", visual="Mutlu kullanıcı, sonuç anı",
                          voiceover="Farkı ilk günden hisset.", on_screen_text="Fark et"),
                ReelScene(time_range="17-20s", visual="Logo + ürün sayfası ekranı",
                          voiceover="Detaylar profildeki linkte.", on_screen_text=self._offer),
            ],
            caption=f"{theme}: {self.brand.brand.value_proposition}",
            hashtags=self._hashtags(),
            cta="SHOP_NOW",
            music_mood="enerjik, modern, telifsiz",
            media_prompts=[
                MediaPrompt(tool="heygen", purpose="sunucu avatar videosu",
                            prompt="Friendly Turkish presenter, natural light, vertical framing", aspect_ratio="9:16",
                            duration_seconds=20),
                MediaPrompt(tool="elevenlabs", purpose="Türkçe seslendirme",
                            prompt="Samimi, enerjik, orta tempolu Türkçe kadın sesi", duration_seconds=20),
            ],
        )

    def _carousel(self, prompt: str) -> CarouselPost:
        theme = self._theme(prompt)
        slides = [
            CarouselSlide(index=1, headline=f"{self._pain}?", body="Yalnız değilsin.",
                          visual_brief="Sade arka plan, büyük tipografi"),
            CarouselSlide(index=2, headline="Neden olur?", body="En yaygın 3 sebep ve kolay önlemler.",
                          visual_brief="İkonlu 3'lü liste"),
            CarouselSlide(index=3, headline="Çözüm", body=self.brand.brand.value_proposition,
                          visual_brief="Ürün fotoğrafı, temiz kompozisyon"),
            CarouselSlide(index=4, headline="Kendin dene", body=self._offer, visual_brief="Teklif kartı, marka renkleri"),
        ]
        return CarouselPost(
            slides=slides, caption=f"{theme} rehberi — kaydet, sonra lazım olur.", hashtags=self._hashtags(),
            cta="LEARN_MORE",
            media_prompts=[MediaPrompt(tool="flux", purpose="kapak slaytı",
                                       prompt="Minimal flat lay product photo, soft daylight, 4:5 social post",
                                       aspect_ratio="4:5")],
        )

    def _static(self, prompt: str) -> StaticImageBrief:
        return StaticImageBrief(
            concept=f"{self._theme(prompt)} — tek mesajlı statik reklam",
            headline_overlay="Fark et",
            visual_description="Ürün merkezde, doğal ışık, sade arka plan",
            composition="Ürün ortada, başlık üst üçte birde, logo sağ alt",
            color_notes="Marka renkleri, yüksek kontrast başlık",
            caption=self.brand.brand.value_proposition,
            hashtags=self._hashtags(),
            cta="SHOP_NOW",
            media_prompts=[MediaPrompt(tool="flux", purpose="ana görsel",
                                       prompt="Clean studio product shot, natural light, centered, 1:1",
                                       aspect_ratio="1:1")],
        )

    def _text_post(self, prompt: str) -> TextPost:
        return TextPost(
            body=f"{self._theme(prompt)} üzerine kısa bir not: {self.brand.brand.value_proposition}",
            hashtags=self._hashtags()[:2],
            cta="LEARN_MORE",
        )

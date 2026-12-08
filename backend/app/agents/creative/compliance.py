"""Marka rehberi ve reklam politikası uyumluluk denetleyicisi.

Deterministik kurallar önce çalışır (hızlı, açıklanabilir, test edilebilir).
İsteğe bağlı LLM ton değerlendirmesi yalnızca uyarı üretebilir; hiçbir zaman
tek başına bir metni "geçti" yapamaz.

Önem dereceleri:
- error   -> status=failed       (onaya gönderilmez; düzeltme gerekir)
- warning -> status=needs_review (onaylayıcı ihlali görerek karar verir)
- info    -> bilgi amaçlı, durumu etkilemez
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal
from urllib.parse import urlparse

from pydantic import BaseModel

from app.agents.creative.prompts import build_system_prompt, tone_review_prompt
from app.agents.creative.schemas import ToneReview
from app.core.brand import BrandConfig
from app.llm.client import LLMClient, LLMError

CHECKER_VERSION = "2026.12-1"

Severity = Literal["error", "warning", "info"]

# Türkçe harfleri ASCII'ye katlama (1:1 karakter eşlemesi -> indeksler korunur)
_FOLD_TABLE = str.maketrans({"ı": "i", "ş": "s", "ğ": "g", "ü": "u", "ö": "o", "ç": "c",
                             "â": "a", "î": "i", "û": "u"})


def fold(text: str) -> str:
    """Türkçe-duyarlı küçük harf + ASCII katlama. Uzunluk korunur."""
    text = text.replace("İ", "i").replace("I", "ı")
    lowered = "".join(ch.lower() if len(ch.lower()) == 1 else ch for ch in text)
    return lowered.translate(_FOLD_TABLE)


# Kısa terimlerde izin verilen ekler (çoğul + hâl ekleri). Katlanmış (ASCII) biçimde.
_SHORT_TERM_SUFFIX = r"(?:l[ae]r)?(?:[iu]|[ae]|d[ae]|t[ae]|d[ae]n|t[ae]n|n[iu]n|y[ae]|y[iu])?"
_PREFIX_MATCH_MIN_LEN = 5


def _term_regex(term: str) -> re.Pattern[str]:
    """Türkçe eklerle eşleşen yasaklı terim kalıbı.

    - 5+ karakterli terimler kelime başından önek olarak eşleşir: 'garanti' -> garantili, garantisi.
    - Kısa terimler (ör. 'kel') yalnızca tam kelime + yaygın çoğul/hâl ekleriyle eşleşir; böylece
      'kelime' gibi ilgisiz kelimeler yakalanmaz.
    """
    folded = fold(term.strip())
    t = re.escape(folded).replace(r"\ ", r"\s+")
    if not folded[-1:].isalnum():
        return re.compile(rf"(?<!\w){t}")
    if len(folded) >= _PREFIX_MATCH_MIN_LEN:
        return re.compile(rf"(?<!\w){t}\w*")
    return re.compile(rf"(?<!\w){t}{_SHORT_TERM_SUFFIX}(?!\w)")


# --- Yerleşik politika kalıpları (katlanmış metin üzerinde) --------------------
PERSONAL_ATTRIBUTE_RE = re.compile(
    r"(?<!\w)(kilolu|sisman|obez|sisko|borclu|issiz|depresyon\w*|diyabet\w*|hasta|kel|hamile|"
    r"bekar|bosanmis|yalniz|stresli|kaygili|sivilceli|zayif)\s+(mi|mu)(sun|sunuz|siniz|sin)(?!\w)"
)
ERROR_CLAIM_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("kesin sonuç vaadi", re.compile(r"(?<!\w)kesin\s+(sonuc|cozum|kazanc)\w*")),
    ("hızlı kilo kaybı vaadi", re.compile(r"\d+\s*(gunde|haftada|ayda)\s*\d+\s*(kilo|kg)")),
    ("garantili kazanç vaadi", re.compile(r"(garantili|kesin)\s+(kazanc|gelir|getiri)\w*")),
    ("mucize iddiası", re.compile(r"(?<!\w)mucize\w*")),
]
WARNING_CLAIM_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("önce/sonra karşılaştırması (sağlık/güzellikte kısıtlı)",
     re.compile(r"(?<!\w)once\s*(ve|/|-)\s*sonra(?!\w)")),
    ("kanıt gerektiren üstünlük iddiası",
     re.compile(r"(?<!\w)(en\s+iyi|1\s*numara|bir\s+numara|lider\s+marka|turkiye'?nin\s+en)(?!\w)")),
    ("risksizlik iddiası", re.compile(r"(?<!\w)(risksiz|sifir\s+risk)\w*")),
    ("doğrulanması gereken kıtlık/aciliyet", re.compile(r"(?<!\w)son\s+\d+\s+(adet|kisi|urun)(?!\w)")),
]
URL_RE = re.compile(r"https?://[^\s)\"']+|(?<![\w@])(?:www\.)[^\s)\"']+", re.I)
URL_SHORTENERS = {"bit.ly", "tinyurl.com", "t.co", "goo.gl", "ow.ly", "is.gd", "cutt.ly", "shorturl.at"}
EMOJI_RE = re.compile("[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F1E6-\U0001F1FF]")
REPEATED_PUNCT_RE = re.compile(r"[!?]{2,}")

# Bilinen platform sınırları (Aşama 3/4 entegrasyonlarında güncel dokümana göre doğrulanacak)
PLATFORM_CAPTION_LIMITS = {"instagram": 2200, "facebook": 63206, "tiktok": 2200, "linkedin": 3000,
                           "x": 280, "youtube": 5000}
PLATFORM_HASHTAG_LIMITS = {"instagram": 30}
META_HEADLINE_RECOMMENDED = 40
META_PRIMARY_TEXT_VISIBLE = 125
TIKTOK_AD_TEXT_LIMIT = 100


class Violation(BaseModel):
    code: str
    severity: Severity
    field: str
    message: str
    match: str | None = None


class ToneResult(BaseModel):
    score: int | None = None
    on_brand: bool | None = None
    issues: list[str] = []
    reviewer: str | None = None


class ComplianceReport(BaseModel):
    status: Literal["passed", "needs_review", "failed"]
    violations: list[Violation]
    tone: ToneResult | None = None
    checked_at: datetime
    checker_version: str = CHECKER_VERSION

    @property
    def errors(self) -> list[Violation]:
        return [v for v in self.violations if v.severity == "error"]

    @property
    def warnings(self) -> list[Violation]:
        return [v for v in self.violations if v.severity == "warning"]


@dataclass
class CreativeText:
    """Denetlenecek, kullanıcıya görünen metinler."""

    fields: dict[str, str]
    hashtags: list[str] = field(default_factory=list)
    is_ad: bool = True
    platforms: list[str] = field(default_factory=list)
    caption_field: str | None = None  # organik gönderide platform sınırı uygulanacak alan
    required_fields: tuple[str, ...] = ()

    def combined(self) -> str:
        return "\n".join(t for t in self.fields.values() if t) + ("\n" + " ".join(self.hashtags) if self.hashtags else "")


class ComplianceChecker:
    def __init__(
        self,
        brand: BrandConfig,
        llm: LLMClient | None = None,
        *,
        tone_review: bool = True,
        min_tone_score: int = 6,
    ) -> None:
        self.brand = brand
        self.llm = llm
        self.tone_review = tone_review and llm is not None
        self.min_tone_score = min_tone_score
        g = brand.guardrails
        self._banned = [(w, _term_regex(w)) for w in g.banned_words if w.strip()]
        self._brand_patterns = [re.compile(p) for p in g.banned_patterns]
        hosts = {urlparse(str(u)).hostname for u in
                 (brand.brand.website_url, brand.brand.default_landing_url, brand.brand.booking_or_product_url)}
        self._brand_hosts = {h.removeprefix("www.") for h in hosts if h}

    # ------------------------------------------------------------------
    def check(self, text: CreativeText) -> ComplianceReport:
        v: list[Violation] = []
        v += self._required(text)
        for name, value in text.fields.items():
            if not value:
                continue
            v += self._banned_terms(name, value)
            v += self._policy_patterns(name, value)
            v += self._style(name, value)
            v += self._links(name, value)
        v += self._lengths(text)
        v += self._hashtags(text)
        v += self._disclaimers(text)
        v += self._formality(text)
        if self.brand.guardrails.restricted_categories:
            v.append(Violation(
                code="RESTRICTED_CATEGORY", severity="warning", field="*",
                message="Marka kısıtlı kategoride ("
                        + ", ".join(self.brand.guardrails.restricted_categories)
                        + "); platformun özel politikalarına göre insan kontrolü gerekir.",
            ))
        tone = None
        if self.tone_review and not any(x.severity == "error" for x in v):
            tone, tone_violations = self._tone(text)
            v += tone_violations

        status: Literal["passed", "needs_review", "failed"]
        if any(x.severity == "error" for x in v):
            status = "failed"
        elif any(x.severity == "warning" for x in v):
            status = "needs_review"
        else:
            status = "passed"
        return ComplianceReport(status=status, violations=v, tone=tone, checked_at=datetime.now(UTC))

    # ------------------------------------------------------------------
    @staticmethod
    def _required(text: CreativeText) -> list[Violation]:
        return [
            Violation(code="MISSING_FIELD", severity="error", field=f, message="Zorunlu alan boş.")
            for f in text.required_fields if not (text.fields.get(f) or "").strip()
        ]

    def _banned_terms(self, name: str, value: str) -> list[Violation]:
        out: list[Violation] = []
        folded = fold(value)
        for word, rx in self._banned:
            m = rx.search(folded)
            if m:
                out.append(Violation(code="BANNED_WORD", severity="error", field=name,
                                     message=f"Yasaklı ifade: '{word}'", match=value[m.start():m.end()]))
        for rx in self._brand_patterns:
            m = rx.search(value) or rx.search(folded)
            if m:
                out.append(Violation(code="BANNED_PATTERN", severity="error", field=name,
                                     message=f"Marka rehberindeki yasaklı kalıp: {rx.pattern}", match=m.group(0)))
        return out

    @staticmethod
    def _policy_patterns(name: str, value: str) -> list[Violation]:
        out: list[Violation] = []
        folded = fold(value)
        m = PERSONAL_ATTRIBUTE_RE.search(folded)
        if m:
            out.append(Violation(
                code="PERSONAL_ATTRIBUTE", severity="error", field=name,
                message="Kişisel özelliğe doğrudan atıf (Meta/TikTok politikası): okuyucuya bir özelliği "
                        "olup olmadığını sorma.",
                match=value[m.start():m.end()],
            ))
        for label, rx in ERROR_CLAIM_PATTERNS:
            m = rx.search(folded)
            if m:
                out.append(Violation(code="PROHIBITED_CLAIM", severity="error", field=name,
                                     message=f"Yasaklı/yanıltıcı iddia: {label}", match=value[m.start():m.end()]))
        for label, rx in WARNING_CLAIM_PATTERNS:
            m = rx.search(folded)
            if m:
                out.append(Violation(code="CLAIM_NEEDS_EVIDENCE", severity="warning", field=name,
                                     message=f"İnsan kontrolü gerekli: {label}", match=value[m.start():m.end()]))
        return out

    def _style(self, name: str, value: str) -> list[Violation]:
        out: list[Violation] = []
        letters = [c for c in value if c.isalpha()]
        if len(letters) >= 12 and sum(c.isupper() for c in letters) / len(letters) > 0.6:
            out.append(Violation(code="EXCESSIVE_CAPS", severity="warning", field=name,
                                 message="Metnin çoğu büyük harf; platformlar tarafından düşük kalite sayılabilir."))
        m = REPEATED_PUNCT_RE.search(value)
        if m:
            out.append(Violation(code="EXCESSIVE_PUNCTUATION", severity="warning", field=name,
                                 message="Art arda ünlem/soru işareti.", match=m.group(0)))
        if self.brand.voice.emoji_policy == "yok":
            m = EMOJI_RE.search(value)
            if m:
                out.append(Violation(code="EMOJI_NOT_ALLOWED", severity="warning", field=name,
                                     message="Marka rehberi emoji kullanımına izin vermiyor.", match=m.group(0)))
        return out

    def _links(self, name: str, value: str) -> list[Violation]:
        out: list[Violation] = []
        for raw in URL_RE.findall(value):
            url = raw if raw.lower().startswith("http") else "https://" + raw
            host = (urlparse(url).hostname or "").removeprefix("www.")
            if host in URL_SHORTENERS:
                out.append(Violation(code="URL_SHORTENER", severity="error", field=name,
                                     message="Kısaltılmış link kullanılamaz (platformlar reddedebilir, UTM kaybolur).",
                                     match=raw))
            elif host and not any(host == h or host.endswith("." + h) for h in self._brand_hosts):
                out.append(Violation(code="EXTERNAL_LINK", severity="warning", field=name,
                                     message=f"Marka alan adı dışında link: {host}", match=raw))
        return out

    def _lengths(self, text: CreativeText) -> list[Violation]:
        g = self.brand.guardrails
        out: list[Violation] = []
        f = text.fields
        if text.is_ad:
            headline, primary = f.get("headline") or "", f.get("primary_text") or ""
            if len(headline) > g.max_headline_chars:
                out.append(Violation(code="HEADLINE_TOO_LONG", severity="error", field="headline",
                                     message=f"Başlık {len(headline)} karakter (sınır {g.max_headline_chars})."))
            elif len(headline) > META_HEADLINE_RECOMMENDED and {"facebook", "instagram"} & set(text.platforms):
                out.append(Violation(code="HEADLINE_MAY_TRUNCATE", severity="info", field="headline",
                                     message=f"Meta'da {META_HEADLINE_RECOMMENDED}+ karakterli başlık kesilebilir."))
            if len(primary) > g.max_primary_text_chars:
                out.append(Violation(code="PRIMARY_TEXT_TOO_LONG", severity="error", field="primary_text",
                                     message=f"Ana metin {len(primary)} karakter (sınır {g.max_primary_text_chars})."))
            elif len(primary) > META_PRIMARY_TEXT_VISIBLE and {"facebook", "instagram"} & set(text.platforms):
                out.append(Violation(code="PRIMARY_TEXT_FOLDED", severity="info", field="primary_text",
                                     message=f"Meta akışında ilk ~{META_PRIMARY_TEXT_VISIBLE} karakterden sonrası "
                                             "'devamını gör' altında kalır."))
            if "tiktok" in text.platforms and len(primary) > TIKTOK_AD_TEXT_LIMIT:
                out.append(Violation(code="TIKTOK_AD_TEXT_TOO_LONG", severity="error", field="primary_text",
                                     message=f"TikTok reklam metni en fazla {TIKTOK_AD_TEXT_LIMIT} karakter "
                                             f"(şu an {len(primary)})."))
        if text.caption_field:
            caption = (f.get(text.caption_field) or "") + " " + " ".join(text.hashtags)
            for p in text.platforms:
                limit = PLATFORM_CAPTION_LIMITS.get(p)
                if limit and len(caption.strip()) > limit:
                    out.append(Violation(code="CAPTION_TOO_LONG", severity="error", field=text.caption_field,
                                         message=f"{p} için metin {len(caption.strip())} karakter (sınır {limit})."))
        return out

    def _hashtags(self, text: CreativeText) -> list[Violation]:
        out: list[Violation] = []
        n = len(text.hashtags)
        if n > self.brand.guardrails.max_hashtags:
            out.append(Violation(code="TOO_MANY_HASHTAGS", severity="warning", field="hashtags",
                                 message=f"{n} hashtag (marka sınırı {self.brand.guardrails.max_hashtags})."))
        for p in text.platforms:
            limit = PLATFORM_HASHTAG_LIMITS.get(p)
            if limit and n > limit:
                out.append(Violation(code="PLATFORM_HASHTAG_LIMIT", severity="error", field="hashtags",
                                     message=f"{p} en fazla {limit} hashtag kabul eder."))
        for tag in text.hashtags:
            if not re.fullmatch(r"#[\wçğıöşüÇĞİÖŞÜ]+", tag):
                out.append(Violation(code="INVALID_HASHTAG", severity="warning", field="hashtags",
                                     message="Hashtag '#' ile başlamalı, boşluk/noktalama içermemeli.", match=tag))
        for word, rx in self._banned:
            for tag in text.hashtags:
                if rx.search(fold(tag.lstrip("#"))):
                    out.append(Violation(code="BANNED_WORD", severity="error", field="hashtags",
                                         message=f"Yasaklı ifade: '{word}'", match=tag))
        return out

    def _disclaimers(self, text: CreativeText) -> list[Violation]:
        combined = fold(text.combined())
        return [
            Violation(code="MISSING_DISCLAIMER", severity="error", field="*",
                      message=f"Zorunlu ibare eksik: '{d}'")
            for d in self.brand.guardrails.required_disclaimers
            if fold(d) not in combined
        ]

    def _formality(self, text: CreativeText) -> list[Violation]:
        combined = fold(text.combined())
        if self.brand.voice.formality == "siz":
            m = re.search(r"(?<!\w)(sen|seni|sana|senin)(?!\w)", combined)
            if m:
                return [Violation(code="FORMALITY_MISMATCH", severity="warning", field="*",
                                  message="Marka 'siz' diye hitap ediyor, metinde 'sen' hitabı var.",
                                  match=m.group(0))]
        return []

    def _tone(self, text: CreativeText) -> tuple[ToneResult, list[Violation]]:
        assert self.llm is not None
        try:
            res = self.llm.generate(
                task="compliance.tone_review",
                system=build_system_prompt(self.brand),
                prompt=tone_review_prompt(text.combined(), self.brand),
                output_type=ToneReview,
            )
        except LLMError as exc:
            return ToneResult(issues=[str(exc)]), [Violation(
                code="TONE_REVIEW_UNAVAILABLE", severity="warning", field="*",
                message="Ton değerlendirmesi yapılamadı; insan kontrolü gerekli.")]
        r = res.output
        tone = ToneResult(score=r.score, on_brand=r.on_brand, issues=r.issues, reviewer=res.model)
        out: list[Violation] = []
        if r.score < self.min_tone_score or not r.on_brand:
            out.append(Violation(
                code="TONE_OFF_BRAND", severity="warning", field="*",
                message=f"Ton puanı {r.score}/10 (eşik {self.min_tone_score}): " + "; ".join(r.issues)))
        # LLM yalnızca uyarı üretebilir: kural tabanlı listelerin kaçırdığını insana gösterir.
        out += [Violation(code="LLM_POLICY_CONCERN", severity="warning", field="*", message=c)
                for c in r.policy_concerns if c.strip()]
        return tone, out


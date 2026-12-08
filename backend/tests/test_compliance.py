from __future__ import annotations

import pytest

from app.agents.creative.compliance import ComplianceChecker, CreativeText, fold
from app.agents.creative.schemas import ToneReview
from tests.fakes import FailingLLM, ScriptedLLM, example_brand

CLEAN_AD = {
    "hook": "Sabah kahven hazır olsun",
    "headline": "Her sabah taze kahve",
    "primary_text": "Çekirdekler haftada bir kavrulur, kapına iki günde gelir. Aboneliğini istediğin an durdur.",
    "description": "Ücretsiz kargo",
}


def _ad(**overrides: str) -> CreativeText:
    return CreativeText(fields={**CLEAN_AD, **overrides}, platforms=["instagram", "facebook"],
                        required_fields=("headline", "primary_text"))


def _codes(report) -> set[str]:  # type: ignore[no-untyped-def]
    return {v.code for v in report.violations}


@pytest.fixture
def checker() -> ComplianceChecker:
    return ComplianceChecker(example_brand(), llm=None)


def test_fold_preserves_length_and_handles_turkish_case() -> None:
    for s in ["GARANTİLİ IŞIK", "İstanbul'da ışık", "Çok Şık Ürün"]:
        assert len(fold(s)) == len(s)
    assert fold("GARANTİLİ IŞIK") == "garantili isik"


def test_clean_ad_passes(checker: ComplianceChecker) -> None:
    report = checker.check(_ad())
    assert report.status == "passed", report.violations


@pytest.mark.parametrize("text", ["Garantili sonuç", "GARANTİSİ var", "Ürün garanti altında"])
def test_banned_word_with_turkish_suffix_and_case(checker: ComplianceChecker, text: str) -> None:
    report = checker.check(_ad(primary_text=text))
    assert report.status == "failed"
    v = next(v for v in report.violations if v.code == "BANNED_WORD")
    assert v.field == "primary_text"
    assert v.match and v.match.lower().startswith("garant")


def test_banned_symbol_word(checker: ComplianceChecker) -> None:
    assert "BANNED_WORD" in _codes(checker.check(_ad(headline="%100 doğal")))


def test_banned_word_not_matched_inside_other_words() -> None:
    checker = ComplianceChecker(example_brand(banned_words=["kel"]), llm=None)
    assert checker.check(_ad(primary_text="Doğru kelimeyi seç")).status == "passed"
    assert checker.check(_ad(primary_text="Kel kalmaktan korkma")).status == "failed"
    assert checker.check(_ad(primary_text="Keller için özel seri")).status == "failed"


@pytest.mark.parametrize("text", ["Kilolu musun?", "Borçlu musunuz? Çözüm burada", "DEPRESYONDA MISIN"])
def test_personal_attribute_questions_fail(checker: ComplianceChecker, text: str) -> None:
    report = checker.check(_ad(hook=text))
    assert "PERSONAL_ATTRIBUTE" in _codes(report)
    assert report.status == "failed"


def test_reframed_attribute_is_fine(checker: ComplianceChecker) -> None:
    assert checker.check(_ad(hook="Formda kalmak isteyenler için")).status == "passed"


@pytest.mark.parametrize("text", ["10 günde 5 kilo ver", "Kesin sonuç alırsın", "Mucizevi formül",
                                  "Garantili kazanç fırsatı"])
def test_prohibited_claims(checker: ComplianceChecker, text: str) -> None:
    report = checker.check(_ad(primary_text=text))
    assert report.status == "failed"
    assert {"PROHIBITED_CLAIM", "BANNED_WORD"} & _codes(report)


@pytest.mark.parametrize("text", ["Türkiye'nin en iyi kahvesi", "Önce/sonra farkı", "Son 3 adet kaldı",
                                  "Risksiz deneme"])
def test_claims_needing_evidence_go_to_review(checker: ComplianceChecker, text: str) -> None:
    report = checker.check(_ad(primary_text=text))
    assert report.status == "needs_review"
    assert "CLAIM_NEEDS_EVIDENCE" in _codes(report)


def test_style_warnings(checker: ComplianceChecker) -> None:
    report = checker.check(_ad(primary_text="HEMEN ŞİMDİ SİPARİŞ VER!!"))
    assert {"EXCESSIVE_CAPS", "EXCESSIVE_PUNCTUATION"} <= _codes(report)
    assert report.status == "needs_review"


def test_links(checker: ComplianceChecker) -> None:
    assert checker.check(_ad(primary_text="Detay: https://example.com/urun?x=1")).status == "passed"
    assert "URL_SHORTENER" in _codes(checker.check(_ad(primary_text="Tıkla: https://bit.ly/abc")))
    r = checker.check(_ad(primary_text="Bak: https://rakip.com"))
    assert "EXTERNAL_LINK" in _codes(r) and r.status == "needs_review"


def test_length_limits(checker: ComplianceChecker) -> None:
    r = checker.check(_ad(headline="x" * 41))
    assert "HEADLINE_TOO_LONG" in _codes(r) and r.status == "failed"
    r = checker.check(_ad(primary_text="a " * 300))
    assert "PRIMARY_TEXT_TOO_LONG" in _codes(r)
    r = checker.check(_ad(primary_text="Kısa ama " + "uzun " * 30))
    assert "PRIMARY_TEXT_FOLDED" in _codes(r) and r.status == "passed"  # yalnızca bilgi


def test_tiktok_ad_text_limit(checker: ComplianceChecker) -> None:
    text = CreativeText(fields={**CLEAN_AD, "primary_text": "k" * 120}, platforms=["tiktok"],
                        required_fields=("headline", "primary_text"))
    assert "TIKTOK_AD_TEXT_TOO_LONG" in _codes(checker.check(text))


def test_missing_required_field(checker: ComplianceChecker) -> None:
    r = checker.check(_ad(headline=""))
    assert "MISSING_FIELD" in _codes(r) and r.status == "failed"


def test_hashtag_rules() -> None:
    checker = ComplianceChecker(example_brand(max_hashtags=40), llm=None)
    organic = CreativeText(fields={"primary_text": "Merhaba"}, hashtags=[f"#etiket{i}" for i in range(31)],
                           is_ad=False, platforms=["instagram"], caption_field="primary_text")
    assert "PLATFORM_HASHTAG_LIMIT" in _codes(checker.check(organic))
    organic.hashtags = ["#iyi", "kötü etiket", "#garantili"]
    codes = _codes(checker.check(organic))
    assert {"INVALID_HASHTAG", "BANNED_WORD"} <= codes


def test_caption_limit_for_x(checker: ComplianceChecker) -> None:
    post = CreativeText(fields={"primary_text": "a" * 300}, is_ad=False, platforms=["x"], caption_field="primary_text")
    assert "CAPTION_TOO_LONG" in _codes(checker.check(post))


def test_required_disclaimer() -> None:
    checker = ComplianceChecker(example_brand(required_disclaimers=["Kampanya stoklarla sınırlıdır."]), llm=None)
    assert "MISSING_DISCLAIMER" in _codes(checker.check(_ad()))
    ok = _ad(description="Kampanya stoklarla sınırlıdır.")
    assert checker.check(ok).status == "passed"


def test_restricted_category_forces_review() -> None:
    checker = ComplianceChecker(example_brand(restricted_categories=["sağlık"]), llm=None)
    assert checker.check(_ad()).status == "needs_review"


def test_formality_mismatch() -> None:
    brand = example_brand()
    brand = brand.model_copy(update={"voice": brand.voice.model_copy(update={"formality": "siz"})})
    checker = ComplianceChecker(brand, llm=None)
    assert "FORMALITY_MISMATCH" in _codes(checker.check(_ad(primary_text="Bu fırsat sana özel")))


def test_brand_banned_pattern() -> None:
    checker = ComplianceChecker(example_brand(), llm=None)
    assert "BANNED_PATTERN" in _codes(checker.check(_ad(primary_text="Siz de kilolu olabilirsiniz")))


def test_tone_review_low_score_needs_review() -> None:
    brand = example_brand()
    llm = ScriptedLLM(brand).script(ToneReview, ToneReview(score=3, on_brand=False, issues=["Çok resmi"]))
    report = ComplianceChecker(brand, llm, min_tone_score=6).check(_ad())
    assert report.status == "needs_review"
    assert report.tone and report.tone.score == 3
    assert "TONE_OFF_BRAND" in _codes(report)


def test_tone_review_good_score_passes() -> None:
    brand = example_brand()
    llm = ScriptedLLM(brand).script(ToneReview, ToneReview(score=9, on_brand=True, issues=[]))
    assert ComplianceChecker(brand, llm).check(_ad()).status == "passed"


def test_tone_review_failure_is_not_silent_pass() -> None:
    report = ComplianceChecker(example_brand(), FailingLLM()).check(_ad())  # type: ignore[arg-type]
    assert report.status == "needs_review"
    assert "TONE_REVIEW_UNAVAILABLE" in _codes(report)


def test_tone_review_skipped_when_rule_errors_exist() -> None:
    brand = example_brand()
    llm = ScriptedLLM(brand)
    ComplianceChecker(brand, llm).check(_ad(headline="Garantili"))
    assert llm.calls == []


def test_llm_policy_concern_becomes_warning() -> None:
    brand = example_brand()
    llm = ScriptedLLM(brand).script(ToneReview, ToneReview(
        score=9, on_brand=True, issues=[], policy_concerns=["'Uykusuz musun?' kişisel durumu ima ediyor"]))
    report = ComplianceChecker(brand, llm).check(_ad(hook="Uykusuz musun?"))
    assert report.status == "needs_review"
    assert "LLM_POLICY_CONCERN" in _codes(report)

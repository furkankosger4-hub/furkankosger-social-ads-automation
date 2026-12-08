"""İçerik üretimi için prompt'lar.

Sistem prompt'u yalnızca marka rehberinden türetilir (istek başına değişmez),
böylece tekrar eden çağrılarda önbellekten okunabilir. Talebe özgü her şey
kullanıcı mesajındadır.
"""

from __future__ import annotations

import json

from app.agents.creative.schemas import CreativeBrief
from app.core.brand import BrandConfig

ANGLE_GUIDE = {
    "pain_point": "Acı Noktası — kitlenin yaşadığı somut sorunu tanı, çözümü göster. Kişiyi suçlama/etiketleme.",
    "social_proof": "Sosyal Kanıt — yorumlar, kullanıcı sayısı, puan, basın. Rakamı yalnızca brief/rehberde varsa kullan.",
    "urgency_offer": "Aciliyet/Teklif — net teklif ve gerçek bir süre sınırı. Uydurma son tarih veya stok kıtlığı yok.",
}


def build_system_prompt(brand: BrandConfig) -> str:
    b, a, v, g = brand.brand, brand.audience, brand.voice, brand.guardrails
    offers = [o.model_dump(mode="json") for o in brand.offers]
    return f"""Sen {b.name} markası için çalışan kıdemli bir performans pazarlaması metin yazarısın.
Türkçe ({b.language}) yazarsın. Çıktıların doğrudan reklam ve sosyal medya hesaplarında, bir insan
onayından sonra yayınlanacak; bu yüzden yayınlanabilir kalitede ve politika uyumlu olmalı.

# Marka
- Ad: {b.name}
- İş modeli: {b.business_model}
- Değer önerisi: {b.value_proposition}
- Web sitesi: {b.website_url}

# Hedef kitle
- Demografi: {a.demographics}
- Konumlar: {", ".join(a.locations) or "-"}
- İlgi alanları: {", ".join(a.interests) or "-"}
- Acı noktaları: {"; ".join(a.pain_points) or "-"}

# Ses ve ton
- Ton: {", ".join(v.tone)}
- Hitap: "{v.formality}" ile hitap et, tüm metinde tutarlı kal.
- Emoji: {v.emoji_policy}
- Yap: {"; ".join(v.do) or "-"}
- Yapma: {"; ".join(v.dont) or "-"}

# Geçerli teklifler (yalnızca bunları kullan, yeni indirim/kod uydurma)
{json.dumps(offers, ensure_ascii=False)}

# Kesin kurallar
- Şu kelimeleri ve türevlerini kullanma: {", ".join(g.banned_words) or "-"}
- Başlık en fazla {g.max_headline_chars} karakter; ana metin en fazla {g.max_primary_text_chars} karakter;
  en fazla {g.max_hashtags} hashtag.
- Zorunlu yasal ibareler (varsa metne aynen ekle): {"; ".join(g.required_disclaimers) or "yok"}
- Meta ve TikTok reklam politikaları: Okuyucunun kişisel özelliklerini (sağlık durumu, kilo,
  finansal durum, din, etnik köken, cinsel yönelim vb.) ima eden veya soran ifadeler kullanma
  ("Kilolu musun?" yerine "Formda kalmak isteyenler için"). Kesin sonuç, garanti, gerçek dışı
  önce/sonra vaadi, sahte aciliyet, kanıtlanamayan istatistik yok.
- Brief'te veya rehberde olmayan rakam, ödül, müşteri sayısı ya da yorum uydurma; gerekirse
  rakamsız sosyal kanıt kullan.
- Tümü büyük harf, art arda ünlem (!!) ve tıklama tuzağı (clickbait) kullanma.
- Görsel/video üretim prompt'larını İngilizce yaz (araçlar İngilizce ile daha iyi çalışır),
  ekranda görünecek metin ve seslendirmeyi Türkçe yaz.
"""


def _brief_block(brief: CreativeBrief, brand: BrandConfig) -> str:
    offer = next((o for o in brand.offers if o.id == brief.offer_id), None)
    lines = [
        f"Tema: {brief.theme}",
        f"Kampanya hedefi: {brief.objective}",
        f"Platformlar: {', '.join(brief.platforms)}",
    ]
    if brief.product_focus:
        lines.append(f"Ürün/hizmet odağı: {brief.product_focus}")
    if brief.audience_segment:
        lines.append(f"Kitle segmenti: {brief.audience_segment}")
    if offer:
        lines.append(f"Kullanılacak teklif: {offer.description}" + (f" (kod: {offer.code})" if offer.code else ""))
    if brief.notes:
        lines.append(f"Ek notlar: {brief.notes}")
    return "\n".join(lines)


def ad_copy_prompt(brief: CreativeBrief, brand: BrandConfig) -> str:
    angles = "\n".join(f"- {k}: {v}" for k, v in ANGLE_GUIDE.items())
    return f"""{_brief_block(brief, brand)}

Bu kampanya için A/B testine girecek reklam metni varyasyonları yaz. Her biri farklı bir psikolojik
açıdan olmak üzere TAM OLARAK 3 varyasyon üret, her açıdan bir tane:
{angles}

Her varyasyon için: hook (ilk satır / ilk 2 saniye), headline, primary_text, description (kısa),
cta (listeden en uygun kod) ve rationale (bu açının bu kitlede neden işleyeceğine dair 1 cümle iç not).
Varyasyonlar birbirinin kelime değişimi olmasın; gerçekten farklı açılar test edilsin."""


def repair_prompt(variant_json: str, angle: str, violations: list[dict[str, str]]) -> str:
    issues = "\n".join(f"- [{v['code']}] {v['field']}: {v['message']}" for v in violations)
    return f"""Aşağıdaki reklam varyasyonu marka/politika denetiminden geçemedi (angle={angle}).

Varyasyon:
{variant_json}

İhlaller:
{issues}

Aynı açıyı ({angle}) ve ana fikri koruyarak ihlalleri gideren düzeltilmiş varyasyonu yaz.
"changes" alanında neyi neden değiştirdiğini kısa maddelerle belirt."""


def reel_prompt(brief: CreativeBrief, brand: BrandConfig) -> str:
    return f"""{_brief_block(brief, brand)}

Instagram Reels / TikTok / YouTube Shorts için 15-30 saniyelik dikey (9:16) video senaryosu yaz.
- İlk 3 saniyede güçlü bir hook (ekranda yazı + seslendirme).
- Sahneleri zaman aralığıyla ver (visual, voiceover, on_screen_text).
- Son sahnede net CTA.
- Açıklama (caption) ve hashtag'ler.
- media_prompts: avatar videosu için HeyGen, seslendirme için ElevenLabs, gerekiyorsa
  B-roll/kapak için Flux prompt'ları (süre ve en-boy oranıyla)."""


def carousel_prompt(brief: CreativeBrief, brand: BrandConfig) -> str:
    return f"""{_brief_block(brief, brand)}

Instagram/LinkedIn carousel gönderisi yaz: 4-8 slayt. İlk slayt kaydırmayı durduran bir hook,
son slayt CTA olsun. Her slayt için headline, body (en fazla 2 kısa cümle) ve visual_brief.
Ayrıca caption, hashtag'ler ve kapak/slayt görselleri için Flux prompt'ları (4:5) ver."""


def static_prompt(brief: CreativeBrief, brand: BrandConfig) -> str:
    return f"""{_brief_block(brief, brand)}

Tek görselli statik reklam/gönderi için tasarım brief'i yaz: konsept, görsel üstü başlık
(en fazla 5 kelime; Meta görselde az metin önerir), görsel tanımı, kompozisyon, renk notları,
caption, hashtag'ler ve ana görsel için Flux/Midjourney prompt'u (1:1 ve 4:5)."""


def text_post_prompt(brief: CreativeBrief, brand: BrandConfig, platform: str) -> str:
    limits = {"x": "en fazla 280 karakter", "linkedin": "en fazla 1300 karakter, profesyonel ton",
              "facebook": "en fazla 500 karakter"}
    return f"""{_brief_block(brief, brand)}

{platform} için metin tabanlı gönderi yaz ({limits.get(platform, "kısa ve net")}).
Gövde metni, en fazla 3 hashtag ve CTA ver."""


def tone_review_prompt(text: str, brand: BrandConfig) -> str:
    return f"""Aşağıdaki metni markanın ses ve ton rehberine uygunluk açısından değerlendir.
0-10 puan ver (10 = tamamen markaya uygun), on_brand alanını işaretle ve ton/hitap/marka kişiliği
sorunlarını "issues" alanında listele.

Ayrıca "policy_concerns" alanında, kural tabanlı filtrenin kaçırmış olabileceği reklam politikası
risklerini listele: okuyucunun kişisel özelliklerini (sağlık, uyku, kilo, finansal durum, ruh hâli,
din, etnik köken vb.) ima eden veya soran ifadeler; kanıtlanamayan iddialar; yanıltıcı aciliyet.
Risk yoksa boş liste döndür.

Metin:
\"\"\"{text}\"\"\""""

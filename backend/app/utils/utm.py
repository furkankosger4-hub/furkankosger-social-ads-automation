"""UTM parametresi üretimi.

Şema:
- utm_source   : platform (facebook / instagram / tiktok / google)
- utm_medium   : paid_social (reklam) / social (organik)
- utm_campaign : <kampanya-slug>-<kısa id>
- utm_term     : <reklam seti slug>
- utm_content  : <varyasyon>-<açı>-<kreatif kısa id>  (A/B testini analitikte ayırt eder)

Ayrıca platformun dinamik makroları ile ``url_tags`` üretilir (Meta: {{ad.id}}, TikTok: __CID__),
böylece analitikte reklam kimliği de görülür.
"""

from __future__ import annotations

import re
import unicodedata
import uuid
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

SOURCE = {"meta": "facebook", "facebook": "facebook", "instagram": "instagram", "tiktok": "tiktok",
          "google": "google", "linkedin": "linkedin", "x": "x", "youtube": "youtube"}
DYNAMIC_TAGS = {
    "meta": {"ad_id": "{{ad.id}}", "adset_id": "{{adset.id}}", "campaign_id": "{{campaign.id}}",
             "placement": "{{placement}}"},
    "tiktok": {"ad_id": "__CID__", "adset_id": "__AID__", "campaign_id": "__CAMPAIGN_ID__"},
}
_TR = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU")


class UtmError(ValueError):
    """Hedef URL veya UTM parametreleri güvenli/uyumlu değil."""


def slugify(text: str, max_len: int = 40) -> str:
    text = unicodedata.normalize("NFKD", text.translate(_TR)).encode("ascii", "ignore").decode()
    text = re.sub(r"[^a-zA-Z0-9]+", "-", text).strip("-").lower()
    return text[:max_len].rstrip("-") or "na"


def short_id(value: uuid.UUID | str) -> str:
    return str(value).replace("-", "")[:8]


def build_utm(*, platform: str, campaign_name: str, campaign_id: uuid.UUID | str, ad_set_name: str | None = None,
              variant_label: str | None = None, angle: str | None = None,
              creative_id: uuid.UUID | str | None = None, paid: bool = True) -> dict[str, str]:
    if platform not in SOURCE:
        raise UtmError(f"Bilinmeyen platform: {platform}")
    params = {
        "utm_source": SOURCE[platform],
        "utm_medium": "paid_social" if paid else "social",
        "utm_campaign": f"{slugify(campaign_name)}-{short_id(campaign_id)}",
    }
    if ad_set_name:
        params["utm_term"] = slugify(ad_set_name)
    content = [p for p in (variant_label and variant_label.lower(), angle and slugify(angle),
                           creative_id and short_id(creative_id)) if p]
    if content:
        params["utm_content"] = "-".join(content)
    return params


def url_tags(platform: str, utm: dict[str, str]) -> str:
    """Platform makrolarıyla birlikte url_tags dizesi (Meta 'url_tags' alanı / TikTok URL eki)."""
    tags = dict(utm)
    tags.update(DYNAMIC_TAGS.get(platform, {}))
    # Makrolardaki süslü parantezler kodlanmamalı.
    return "&".join(f"{k}={v}" for k, v in tags.items())


def apply_utm(url: str, utm: dict[str, str], *, allowed_hosts: set[str] | None = None,
              override: bool = False) -> str:
    parsed = urlparse(url)
    if parsed.scheme != "https":
        raise UtmError(f"Hedef URL https olmalı: {url}")
    host = (parsed.hostname or "").removeprefix("www.")
    if allowed_hosts is not None and not any(host == h or host.endswith("." + h) for h in allowed_hosts):
        raise UtmError(f"Hedef URL marka alan adında değil: {host}")
    query = dict(parse_qsl(parsed.query, keep_blank_values=True))
    for k, v in utm.items():
        if k in query and not override and query[k] != v:
            raise UtmError(f"URL'de zaten farklı bir {k} var: {query[k]}")
        query[k] = v
    return urlunparse(parsed._replace(query=urlencode(query)))

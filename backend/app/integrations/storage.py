"""Kreatif varlık depolama: S3 uyumlu (AWS S3 / Cloudflare R2) veya yerel dizin.

Instagram Graph API ve TikTok Content Posting API medyayı herkese açık bir
HTTPS URL'den çeker; bu nedenle S3/R2 için ``STORAGE_PUBLIC_BASE_URL`` (public
bucket / custom domain) önerilir. Ayarlı değilse 7 günlük imzalı URL üretilir.
DRY_RUN modunda veya S3 ayarları eksikse yerel dizine yazılır.
"""

from __future__ import annotations

import hashlib
import mimetypes
import re
import uuid
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from sqlalchemy.orm import Session

from app.core.config import REPO_ROOT, Settings
from app.db.models import Creative

PRESIGNED_TTL_SECONDS = 7 * 24 * 3600
MAX_ASSET_BYTES = 500 * 1024 * 1024
ALLOWED_CONTENT_TYPES = {
    "image/jpeg", "image/png", "image/webp", "video/mp4", "video/quicktime", "audio/mpeg", "audio/wav",
}


@dataclass
class StoredObject:
    key: str
    url: str
    content_type: str
    size: int
    sha256: str
    backend: str


class StorageClient(Protocol):
    backend: str

    def put_bytes(self, key: str, data: bytes, content_type: str) -> StoredObject: ...


def _safe_filename(name: str) -> str:
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", Path(name).name).strip("-.") or "asset"
    return stem[:100]


def build_key(creative_id: uuid.UUID, filename: str, data: bytes, now: datetime | None = None) -> str:
    now = now or datetime.now(UTC)
    digest = hashlib.sha256(data).hexdigest()[:12]
    return f"creatives/{now:%Y/%m}/{creative_id}/{digest}-{_safe_filename(filename)}"


class LocalStorage:
    backend = "local"

    def __init__(self, root: str | Path) -> None:
        root = Path(root)
        self.root = (root if root.is_absolute() else REPO_ROOT / root).resolve()

    def put_bytes(self, key: str, data: bytes, content_type: str) -> StoredObject:
        path = (self.root / key).resolve()
        if self.root not in path.parents:
            raise ValueError(f"Geçersiz depolama anahtarı: {key}")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return StoredObject(key=key, url=path.as_uri(), content_type=content_type, size=len(data),
                            sha256=hashlib.sha256(data).hexdigest(), backend=self.backend)


class S3Storage:
    backend = "s3"

    def __init__(self, settings: Settings, client: Any | None = None) -> None:
        self.bucket = settings.storage_bucket
        self.public_base_url = settings.storage_public_base_url.rstrip("/")
        if client is None:
            import boto3
            from botocore.config import Config

            client = boto3.client(
                "s3",
                endpoint_url=settings.storage_endpoint_url or None,
                aws_access_key_id=settings.storage_access_key_id.get_secret_value(),
                aws_secret_access_key=settings.storage_secret_access_key.get_secret_value(),
                region_name=settings.storage_region,
                config=Config(retries={"max_attempts": max(settings.http_max_retries, 1), "mode": "adaptive"}),
            )
        self.client = client

    def put_bytes(self, key: str, data: bytes, content_type: str) -> StoredObject:
        sha = hashlib.sha256(data).hexdigest()
        self.client.put_object(Bucket=self.bucket, Key=key, Body=data, ContentType=content_type,
                               Metadata={"sha256": sha})
        if self.public_base_url:
            url = f"{self.public_base_url}/{key}"
        else:
            url = self.client.generate_presigned_url(
                "get_object", Params={"Bucket": self.bucket, "Key": key}, ExpiresIn=PRESIGNED_TTL_SECONDS
            )
        return StoredObject(key=key, url=url, content_type=content_type, size=len(data), sha256=sha,
                            backend=self.backend)


def get_storage(settings: Settings) -> StorageClient:
    s3_ready = bool(settings.storage_endpoint_url or settings.storage_region not in ("", "auto")) and bool(
        settings.storage_access_key_id.get_secret_value() and settings.storage_secret_access_key.get_secret_value()
    )
    if settings.dry_run or not s3_ready:
        return LocalStorage(settings.local_storage_dir)
    return S3Storage(settings)


def attach_asset(
    session: Session,
    storage: StorageClient,
    creative: Creative,
    *,
    filename: str,
    data: bytes,
    content_type: str | None = None,
    role: str = "primary",
    source: str | None = None,
) -> StoredObject:
    """Üretilen dosyayı depolar ve kreatifin ``assets`` listesine ekler."""
    ctype = content_type or mimetypes.guess_type(filename)[0] or "application/octet-stream"
    if ctype not in ALLOWED_CONTENT_TYPES:
        raise ValueError(f"Desteklenmeyen içerik tipi: {ctype}")
    if not data:
        raise ValueError("Boş dosya yüklenemez.")
    if len(data) > MAX_ASSET_BYTES:
        raise ValueError("Dosya boyutu sınırı aşıldı.")
    obj = storage.put_bytes(build_key(creative.id, filename, data), data, ctype)
    entry = {**asdict(obj), "role": role, "source": source, "uploaded_at": datetime.now(UTC).isoformat()}
    creative.assets = [*(creative.assets or []), entry]
    session.flush()
    return obj


def public_media(assets: list[dict[str, Any]] | None, kind: str | None = None) -> list[dict[str, Any]]:
    """Platformların çekebileceği (herkese açık https) medya varlıkları; ``kind``: "image" | "video".

    Yerel depolama (file://) varlıkları platformlara verilemez; bu yüzden DRY_RUN dışında R2/S3 gerekir.
    """
    out = []
    for a in assets or []:
        url = str(a.get("url", ""))
        ctype = str(a.get("content_type", ""))
        if not url.startswith("https://"):
            continue
        if kind and not ctype.startswith(kind):
            continue
        out.append(a)
    return out

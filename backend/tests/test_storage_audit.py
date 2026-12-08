from __future__ import annotations

import uuid
from pathlib import Path

import boto3
import pytest
from botocore.stub import ANY, Stubber
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.enums import CreativeAngle, CreativeType
from app.db.models import Creative
from app.integrations.storage import LocalStorage, S3Storage, attach_asset, build_key, get_storage
from app.safety.audit import MASK, mask_secrets

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 32


def test_build_key_is_safe_and_content_addressed() -> None:
    cid = uuid.uuid4()
    k1 = build_key(cid, "../../etc/passwd kapak görseli.png", PNG)
    assert k1.startswith("creatives/") and str(cid) in k1
    assert ".." not in k1 and " " not in k1
    assert build_key(cid, "a.png", PNG).split("/")[-1][:12] == build_key(cid, "b.png", PNG).split("/")[-1][:12]


def test_local_storage_writes_and_blocks_traversal(tmp_path: Path) -> None:
    st = LocalStorage(tmp_path)
    obj = st.put_bytes("creatives/x/a.png", PNG, "image/png")
    assert (tmp_path / "creatives/x/a.png").read_bytes() == PNG
    assert obj.size == len(PNG) and obj.url.startswith("file://")
    with pytest.raises(ValueError):
        st.put_bytes("../escape.png", PNG, "image/png")


def test_s3_storage_public_url_and_presigned() -> None:
    client = boto3.client("s3", region_name="auto", endpoint_url="https://acc.r2.cloudflarestorage.com",
                          aws_access_key_id="a", aws_secret_access_key="b")
    settings = Settings(_env_file=None, storage_bucket="bkt", storage_public_base_url="https://cdn.example.com/")
    with Stubber(client) as stub:
        stub.add_response("put_object", {}, {"Bucket": "bkt", "Key": "k/a.png", "Body": ANY,
                                             "ContentType": "image/png", "Metadata": ANY})
        obj = S3Storage(settings, client=client).put_bytes("k/a.png", PNG, "image/png")
    assert obj.url == "https://cdn.example.com/k/a.png"

    settings = Settings(_env_file=None, storage_bucket="bkt")
    with Stubber(client) as stub:
        stub.add_response("put_object", {}, None)
        obj = S3Storage(settings, client=client).put_bytes("k/b.png", PNG, "image/png")
    assert "X-Amz-Signature" in obj.url and "k/b.png" in obj.url


def test_get_storage_uses_local_in_dry_run() -> None:
    s = Settings(_env_file=None, storage_endpoint_url="https://x", storage_access_key_id="a",
                 storage_secret_access_key="b")
    assert isinstance(get_storage(s), LocalStorage)


def test_attach_asset(db: Session, tmp_path: Path) -> None:
    c = Creative(creative_type=CreativeType.STATIC_IMAGE, angle=CreativeAngle.OTHER, variant_label="A",
                 generated_by="t")
    db.add(c)
    db.flush()
    obj = attach_asset(db, LocalStorage(tmp_path), c, filename="kapak.png", data=PNG, source="flux")
    db.refresh(c)
    assert c.assets[0]["key"] == obj.key and c.assets[0]["source"] == "flux"
    with pytest.raises(ValueError):
        attach_asset(db, LocalStorage(tmp_path), c, filename="x.exe", data=b"MZ", content_type="application/x-msdownload")
    with pytest.raises(ValueError):
        attach_asset(db, LocalStorage(tmp_path), c, filename="bos.png", data=b"")


def test_mask_secrets() -> None:
    data = {"access_token": "EAAB123", "nested": {"api_key": "sk-1", "ok": "görünür"},
            "headers": [{"Authorization": "Bearer abc.def"}], "note": "Bearer zzz123 kullanıldı",
            "client_secret": "", "spend": 10}
    m = mask_secrets(data)
    assert m["access_token"] == MASK and m["nested"]["api_key"] == MASK
    assert m["nested"]["ok"] == "görünür" and m["spend"] == 10
    assert m["headers"][0]["Authorization"] == MASK
    assert m["note"] == f"Bearer {MASK} kullanıldı"
    assert m["client_secret"] == ""

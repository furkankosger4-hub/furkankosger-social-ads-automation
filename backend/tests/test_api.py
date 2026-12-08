from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.api import deps
from app.api.main import create_app
from app.core.config import Settings
from tests.fakes import example_brand

TOKEN = "t" * 40
AUTH = {"Authorization": f"Bearer {TOKEN}"}
GEN_BODY = {"format": "ad_copy", "brief": {"theme": "Kış kampanyası", "platforms": ["instagram"]}}


@pytest.fixture
def client(db: Session) -> Iterator[TestClient]:
    app = create_app()
    settings = Settings(_env_file=None, api_admin_token=TOKEN, llm_mode="mock")

    def db_override() -> Iterator[Session]:
        yield db

    app.dependency_overrides[deps.settings_dep] = lambda: settings
    app.dependency_overrides[deps.db_dep] = db_override
    app.dependency_overrides[deps.brand_dep] = lambda: example_brand()
    with TestClient(app) as c:
        yield c


def test_health_is_public(client: TestClient) -> None:
    r = client.get("/health")
    assert r.status_code == 200 and r.json()["dry_run"] is True


def test_auth_required(client: TestClient) -> None:
    assert client.get("/approvals").status_code == 401
    assert client.get("/approvals", headers={"Authorization": "Bearer yanlis"}).status_code == 401


def test_api_disabled_without_token(db: Session) -> None:
    app = create_app()
    app.dependency_overrides[deps.settings_dep] = lambda: Settings(_env_file=None)
    with TestClient(app) as c:
        assert c.get("/approvals", headers=AUTH).status_code == 503


def test_generate_list_and_decide(client: TestClient) -> None:
    r = client.post("/creatives/generate", json=GEN_BODY, headers=AUTH)
    assert r.status_code == 201, r.text
    body = r.json()
    assert len(body["creatives"]) == 3 and len(body["approval_ids"]) == 3 and body["model"] == "mock-llm"

    pending = client.get("/approvals", headers=AUTH).json()
    assert {p["id"] for p in pending} >= set(body["approval_ids"])

    aid = body["approval_ids"][0]
    r = client.post(f"/approvals/{aid}/decision", json={"decision": "approve", "reviewer": "ayse"}, headers=AUTH)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "executed" and r.json()["decided_by"] == "api:ayse"

    r = client.post(f"/approvals/{aid}/decision", json={"decision": "reject", "reviewer": "x"}, headers=AUTH)
    assert r.status_code == 409

    cid = body["creatives"][0]["id"]
    assert client.get(f"/creatives/{cid}", headers=AUTH).json()["status"] == "approved"


def test_edit_rejected_returns_422_with_violations(client: TestClient) -> None:
    aid = client.post("/creatives/generate", json=GEN_BODY, headers=AUTH).json()["approval_ids"][1]
    r = client.post(f"/approvals/{aid}/decision", headers=AUTH, json={
        "decision": "edit", "reviewer": "ayse", "edited_payload": {"changes": {"headline": "Mucize ürün"}}})
    assert r.status_code == 422
    assert r.json()["detail"]["violations"][0]["code"] in {"PROHIBITED_CLAIM", "BANNED_WORD"}
    assert client.get(f"/approvals/{aid}", headers=AUTH).json()["status"] == "pending"


def test_text_post_requires_platform(client: TestClient) -> None:
    r = client.post("/creatives/generate", headers=AUTH,
                    json={"format": "text_post", "brief": {"theme": "Duyuru"}})
    assert r.status_code == 422


def test_unknown_ids(client: TestClient) -> None:
    import uuid
    u = uuid.uuid4()
    assert client.get(f"/approvals/{u}", headers=AUTH).status_code == 404
    assert client.post(f"/approvals/{u}/decision", headers=AUTH,
                       json={"decision": "approve", "reviewer": "a"}).status_code == 404


def test_campaign_launch_via_approval_api(client: TestClient) -> None:
    from app.integrations.ads.factory import reset_simulators

    reset_simulators()
    gen = client.post("/creatives/generate", json={"format": "ad_copy", "brief": {
        "theme": "Kış", "platforms": ["instagram", "facebook"]}}, headers=AUTH).json()
    for aid in gen["approval_ids"]:
        client.post(f"/approvals/{aid}/decision", json={"decision": "approve", "reviewer": "ayse"}, headers=AUTH)
    body = {"platform": "meta", "name": "API Kampanyası", "creative_ids": [c["id"] for c in gen["creatives"]],
            "ad_sets": [{"name": "Geniş", "daily_budget": "400"}, {"name": "Dar", "daily_budget": "300"}]}
    bad = client.post("/campaigns", json={**body, "landing_url": "https://baska-site.com"}, headers=AUTH)
    assert bad.status_code == 422 and "alan adında" in str(bad.json()["detail"]["problems"])

    r = client.post("/campaigns", json=body, headers=AUTH)
    assert r.status_code == 201, r.text
    c = r.json()
    assert c["status"] == "paused" and c["push"] == "simulated" and c["launch"]["outcome"] == "queued_for_approval"
    assert float(client.get("/hard-cap", headers=AUTH).json()["projected_daily"]) == 0

    r = client.post(f"/approvals/{c['launch']['approval_id']}/decision",
                    json={"decision": "approve", "reviewer": "ayse"}, headers=AUTH)
    assert r.json()["status"] == "executed", r.text
    assert client.get(f"/campaigns/{c['id']}", headers=AUTH).json()["status"] == "active"
    assert float(client.get("/hard-cap", headers=AUTH).json()["projected_daily"]) == 700

    run = client.post("/optimizer/run", headers=AUTH).json()
    assert run["triggers"] == [] and run["evaluated"]["kill_switch_no_conversion"] == 2
    assert [x["name"] for x in client.get("/rules", headers=AUTH).json()][0] == "kill_switch_no_conversion"

    set_id = c["ad_sets"][0]["id"]
    p = client.post(f"/entities/{set_id}/pause", json={"level": "ad_set", "reason": "Manuel test"}, headers=AUTH)
    assert p.json()["outcome"] == "simulated"
    assert float(client.get("/hard-cap", headers=AUTH).json()["projected_daily"]) in (300, 400)

"""Panel kimlik doğrulaması (oturum çerezi, CSRF, giriş sınırlama) ve panel uç noktaları."""

from __future__ import annotations

import time
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api import deps
from app.api.auth import hash_password, issue_session, read_session, throttle, verify_password
from app.api.main import create_app
from app.core.config import Settings
from app.db.enums import AuditOutcome
from app.db.models import AuditLog
from app.runtime import build_stack
from tests.fakes import example_brand

EMAIL = "yonetici@example.com"
PASSWORD = "cok-gizli-sifre-123"
HASH = hash_password(PASSWORD)
TOKEN = "t" * 40


def make_settings(**kw: Any) -> Settings:
    base: dict[str, Any] = dict(_env_file=None, secret_key="s" * 48, dashboard_admin_email=EMAIL,
                                dashboard_admin_password_hash=HASH, api_admin_token=TOKEN, llm_mode="mock",
                                compliance_llm_tone_review=False)
    base.update(kw)
    return Settings(**base)


@pytest.fixture
def ctx(db: Session) -> Iterator[tuple[TestClient, Session, Settings]]:
    throttle._fails.clear()  # noqa: SLF001
    settings = make_settings()
    app = create_app()

    def db_override() -> Iterator[Session]:
        yield db

    app.dependency_overrides[deps.settings_dep] = lambda: settings
    app.dependency_overrides[deps.db_dep] = db_override
    app.dependency_overrides[deps.brand_dep] = lambda: example_brand()
    with TestClient(app) as c:
        yield c, db, settings


def login(c: TestClient) -> str:
    r = c.post("/auth/login", json={"email": EMAIL, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return r.json()["csrf"]


def pending(db: Session, settings: Settings) -> Any:
    from app.agents.creative.schemas import CreativeBrief

    res = build_stack(db, settings, brand=example_brand()).generator.generate_ad_copy(CreativeBrief(theme="Kış"))
    return res.approvals[0]


def test_password_hashing() -> None:
    assert verify_password(PASSWORD, HASH) and not verify_password("yanlis", HASH)
    assert not verify_password(PASSWORD, "duz-metin")
    with pytest.raises(ValueError):
        hash_password("kisa")


def test_session_token_tamper_and_expiry() -> None:
    s = make_settings()
    token, csrf = issue_session(s, EMAIL)
    p = read_session(s, token)
    assert p is not None and p.subject == EMAIL and p.csrf == csrf
    body, sig = token.split(".")
    assert read_session(s, body + "." + sig[:-2] + "AA") is None
    assert read_session(s, token, now=time.time() + 9 * 3600) is None
    assert read_session(make_settings(secret_key="x" * 48), token) is None          # anahtar döndürüldü
    assert read_session(make_settings(dashboard_admin_email="baska@x.com"), token) is None


def test_login_flow_cookie_flags_and_me(ctx: tuple[TestClient, Session, Settings]) -> None:
    c, db, _ = ctx
    assert c.get("/auth/me").status_code == 401
    r = c.post("/auth/login", json={"email": EMAIL.upper(), "password": PASSWORD})
    assert r.status_code == 200
    cookie = r.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=strict" in cookie and "sa_session=" in cookie
    me = c.get("/auth/me").json()
    assert me["subject"] == EMAIL and me["kind"] == "session" and me["dry_run"] is True
    assert c.post("/auth/logout", headers={"X-CSRF-Token": r.json()["csrf"]}).status_code == 200
    log = db.execute(select(AuditLog).where(AuditLog.action == "auth.login")).scalars().all()
    assert [a.outcome for a in log] == [AuditOutcome.SUCCESS]


def test_login_failures_throttled_and_audited(ctx: tuple[TestClient, Session, Settings]) -> None:
    c, db, _ = ctx
    for _ in range(5):
        assert c.post("/auth/login", json={"email": EMAIL, "password": "yanlis"}).status_code == 401
    assert c.post("/auth/login", json={"email": EMAIL, "password": PASSWORD}).status_code == 429
    blocked = db.execute(select(AuditLog).where(AuditLog.action == "auth.login")).scalars().all()
    assert len(blocked) == 5 and all(a.outcome == AuditOutcome.BLOCKED for a in blocked)


def test_login_disabled_without_config(db: Session) -> None:
    app = create_app()
    app.dependency_overrides[deps.settings_dep] = lambda: Settings(_env_file=None)
    app.dependency_overrides[deps.db_dep] = lambda: iter([db])
    with TestClient(app) as c:
        assert c.post("/auth/login", json={"email": "a@b.c", "password": "x"}).status_code == 503


def test_csrf_required_for_cookie_writes(ctx: tuple[TestClient, Session, Settings]) -> None:
    c, db, settings = ctx
    csrf = login(c)
    req = pending(db, settings)
    url = f"/approvals/{req.id}/decision"
    assert c.post(url, json={"decision": "reject"}).status_code == 403
    assert c.post(url, json={"decision": "reject"}, headers={"X-CSRF-Token": "yanlis"}).status_code == 403
    r = c.post(url, json={"decision": "reject", "reviewer": "sahte-isim"}, headers={"X-CSRF-Token": csrf})
    assert r.status_code == 200 and r.json()["decided_by"] == f"dashboard:{EMAIL}"  # kimlik oturumdan
    assert c.get("/approvals").status_code == 200  # okuma CSRF istemez


def test_token_decisions_need_reviewer(ctx: tuple[TestClient, Session, Settings]) -> None:
    c, db, settings = ctx
    req = pending(db, settings)
    auth = {"Authorization": f"Bearer {TOKEN}"}
    assert c.post(f"/approvals/{req.id}/decision", json={"decision": "reject"}, headers=auth).status_code == 422
    r = c.post(f"/approvals/{req.id}/decision", json={"decision": "reject", "reviewer": "ci"}, headers=auth)
    assert r.json()["decided_by"] == "api:ci"


def test_dashboard_endpoints(ctx: tuple[TestClient, Session, Settings]) -> None:
    c, db, settings = ctx
    from app.ops_demo import run_ops_demo
    from app.llm.mock import MockLLMClient

    brand = example_brand()
    run_ops_demo(db, settings, brand, MockLLMClient(brand))
    login(c)
    ov = c.get("/dashboard/overview").json()
    assert ov["dry_run"] is True and ov["counts"]["pending_approvals"] >= 1 and "ROAS" in ov["report_text"]
    assert set(ov["today"]) >= {"spent", "projected_daily", "daily_cap", "emergency"}
    camps = c.get("/dashboard/campaigns").json()
    assert camps and camps[0]["ad_sets"][0]["kpis"]["spend"] >= 0
    assert any(e["status"] == "published" for e in c.get("/dashboard/calendar").json())
    esc = c.get("/dashboard/interactions", params={"status": "escalated"}).json()
    assert esc and all(i["status"] == "escalated" for i in esc)
    page = c.get("/dashboard/audit", params={"limit": 5}).json()
    assert len(page["items"]) == 5 and page["next_before_id"]
    nxt = c.get("/dashboard/audit", params={"limit": 5, "before_id": page["next_before_id"]}).json()
    assert nxt["items"][0]["id"] < page["items"][-1]["id"] + 1
    filtered = c.get("/dashboard/audit", params={"action": "community."}).json()["items"]
    assert filtered and all(a["action"].startswith("community.") for a in filtered)


def test_emergency_stop_requires_confirmation(ctx: tuple[TestClient, Session, Settings]) -> None:
    c, db, settings = ctx
    from app.llm.mock import MockLLMClient
    from app.ops_demo import run_ops_demo

    from app.integrations.ads.factory import reset_simulators

    reset_simulators()
    brand = example_brand()
    run_ops_demo(db, settings, brand, MockLLMClient(brand))
    csrf = login(c)
    h = {"X-CSRF-Token": csrf}
    assert c.post("/dashboard/emergency-stop", json={"confirm": "evet", "reason": "test amaçlı"},
                  headers=h).status_code == 422
    r = c.post("/dashboard/emergency-stop", json={"confirm": "DURDUR", "reason": "anormal harcama"}, headers=h)
    assert r.status_code == 200 and r.json()["paused"] >= 1
    camps = c.get("/dashboard/campaigns").json()
    assert all(x["status"] != "active" for x in camps)
    pauses = db.execute(select(AuditLog).where(AuditLog.action == "campaign.pause")).scalars().all()
    assert pauses and pauses[-1].actor_id == f"dashboard:{EMAIL}"


def test_unauthenticated_dashboard_rejected(ctx: tuple[TestClient, Session, Settings]) -> None:
    c, _, _ = ctx
    for path in ("/dashboard/overview", "/dashboard/audit", "/dashboard/campaigns"):
        assert c.get(path).status_code == 401


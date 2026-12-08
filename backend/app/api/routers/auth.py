"""Panel girişi: POST /auth/login, POST /auth/logout, GET /auth/me."""

from __future__ import annotations

import hmac
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.auth import COOKIE, SESSION_TTL_SECONDS, Principal, issue_session, throttle, verify_password
from app.api.deps import current_principal, db_dep, settings_dep
from app.core.config import Settings
from app.db.enums import ActorType, AuditOutcome
from app.safety.audit import record_audit

router = APIRouter(prefix="/auth", tags=["auth"])


class LoginIn(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=256)


def _client_key(request: Request) -> str:
    return request.client.host if request.client else "unknown"


@router.post("/login")
def login(body: LoginIn, request: Request, response: Response,
          settings: Annotated[Settings, Depends(settings_dep)],
          session: Annotated[Session, Depends(db_dep)]) -> dict[str, Any]:
    hashed = settings.dashboard_admin_password_hash.get_secret_value()
    if not settings.dashboard_admin_email or not hashed or len(settings.secret_key.get_secret_value()) < 32:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE,
                            "Panel girişi yapılandırılmamış (DASHBOARD_ADMIN_EMAIL, DASHBOARD_ADMIN_PASSWORD_HASH, "
                            "SECRET_KEY).")
    key = _client_key(request)
    if throttle.blocked(key):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Çok fazla başarısız deneme; 15 dk sonra tekrar deneyin.")
    email_ok = hmac.compare_digest(body.email.strip().lower().encode(),
                                   settings.dashboard_admin_email.strip().lower().encode())
    pw_ok = verify_password(body.password, hashed)  # e-posta yanlış olsa da çalışır (zamanlama farkı yok)
    if not (email_ok and pw_ok):
        throttle.fail(key)
        record_audit(session, actor_type=ActorType.HUMAN, actor_id=f"login:{key}", action="auth.login",
                     outcome=AuditOutcome.BLOCKED, dry_run=settings.dry_run, reason="Hatalı panel girişi")
        session.commit()
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "E-posta veya şifre hatalı")
    throttle.reset(key)
    token, csrf = issue_session(settings, settings.dashboard_admin_email)
    response.set_cookie(COOKIE, token, max_age=SESSION_TTL_SECONDS, httponly=True, samesite="strict",
                        secure=settings.app_env in ("production", "staging"), path="/")
    record_audit(session, actor_type=ActorType.HUMAN, actor_id=f"dashboard:{settings.dashboard_admin_email}",
                 action="auth.login", outcome=AuditOutcome.SUCCESS, dry_run=settings.dry_run,
                 reason="Panel girişi", inputs={"ip": key})
    return {"email": settings.dashboard_admin_email, "csrf": csrf, "dry_run": settings.dry_run}


@router.post("/logout")
def logout(response: Response, _: Annotated[Principal, Depends(current_principal)]) -> dict[str, bool]:
    response.delete_cookie(COOKIE, path="/")
    return {"ok": True}


@router.get("/me")
def me(principal: Annotated[Principal, Depends(current_principal)],
       settings: Annotated[Settings, Depends(settings_dep)]) -> dict[str, Any]:
    return {"subject": principal.subject, "kind": principal.kind, "csrf": principal.csrf,
            "dry_run": settings.dry_run, "env": settings.app_env, "currency": settings.currency}

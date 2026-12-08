"""FastAPI bağımlılıkları: ayarlar, DB oturumu, kimlik doğrulama, servisler."""

from __future__ import annotations

import hmac
from collections.abc import Iterator
from functools import lru_cache
from pathlib import Path
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.agents.creative.compliance import ComplianceChecker
from app.api.auth import COOKIE, SAFE_METHODS, Principal, read_session
from app.agents.creative.generator import CreativeGenerator
from app.core.brand import BrandConfig, load_brand_config
from app.core.config import REPO_ROOT, Settings, get_settings
from app.db.session import get_sessionmaker
from app.llm.client import LLMClient, get_llm_client
from app.safety.approvals import ApprovalService
from app.runtime import Stack, build_stack
from app.safety.gateway import ActionGateway

_bearer = HTTPBearer(auto_error=False)


def settings_dep() -> Settings:
    return get_settings()


@lru_cache
def _brand_cached(path: str) -> BrandConfig:
    return load_brand_config(path)


def brand_dep(settings: Annotated[Settings, Depends(settings_dep)]) -> BrandConfig:
    p = Path(settings.brand_config_path)
    return _brand_cached(str(p if p.is_absolute() else REPO_ROOT / p))


def db_dep(settings: Annotated[Settings, Depends(settings_dep)]) -> Iterator[Session]:
    session = get_sessionmaker(settings.database_url)()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def current_principal(
    request: Request,
    settings: Annotated[Settings, Depends(settings_dep)],
    creds: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> Principal:
    """Bearer API token veya panel oturum çerezi. Çerezle yapılan durum değiştiren isteklerde CSRF zorunlu."""
    if creds is not None:
        expected = settings.api_admin_token.get_secret_value()
        if not expected:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "API_ADMIN_TOKEN ayarlı değil; API kapalı.")
        if not hmac.compare_digest(creds.credentials.encode(), expected.encode()):
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Geçersiz kimlik bilgisi",
                                headers={"WWW-Authenticate": "Bearer"})
        return Principal("token", "api_admin")
    cookie = request.cookies.get(COOKIE)
    principal = read_session(settings, cookie) if cookie else None
    if principal is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Oturum açılmamış",
                            headers={"WWW-Authenticate": "Bearer"})
    if request.method not in SAFE_METHODS:
        sent = request.headers.get("X-CSRF-Token", "")
        if not principal.csrf or not hmac.compare_digest(sent.encode(), principal.csrf.encode()):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "CSRF doğrulaması başarısız")
    return principal


def require_admin(principal: Annotated[Principal, Depends(current_principal)]) -> str:
    return principal.actor


def llm_dep(settings: Annotated[Settings, Depends(settings_dep)],
            brand: Annotated[BrandConfig, Depends(brand_dep)]) -> LLMClient:
    return get_llm_client(settings, brand)


def checker_dep(settings: Annotated[Settings, Depends(settings_dep)],
                brand: Annotated[BrandConfig, Depends(brand_dep)],
                llm: Annotated[LLMClient, Depends(llm_dep)]) -> ComplianceChecker:
    return ComplianceChecker(brand, llm, tone_review=settings.compliance_llm_tone_review,
                             min_tone_score=settings.compliance_min_tone_score)


def stack_dep(session: Annotated[Session, Depends(db_dep)],
              settings: Annotated[Settings, Depends(settings_dep)],
              brand: Annotated[BrandConfig, Depends(brand_dep)],
              llm: Annotated[LLMClient, Depends(llm_dep)]) -> Stack:
    """Tüm onay işleyicileri kayıtlı servis yığını (istek başına bir kez kurulur)."""
    return build_stack(session, settings, brand=brand, llm=llm)


def approvals_dep(stack: Annotated[Stack, Depends(stack_dep)]) -> ApprovalService:
    return stack.approvals


def gateway_dep(stack: Annotated[Stack, Depends(stack_dep)]) -> ActionGateway:
    return stack.gateway


def generator_dep(stack: Annotated[Stack, Depends(stack_dep)]) -> CreativeGenerator:
    return stack.generator

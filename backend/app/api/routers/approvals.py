from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.auth import Principal
from app.api.deps import approvals_dep, current_principal, db_dep, require_admin
from app.api.schemas import ApprovalOut, DecisionIn
from app.db.enums import ApprovalStatus
from app.db.models import ApprovalRequest
from app.safety.approvals import (
    ApprovalAlreadyDecidedError,
    ApprovalEditRejectedError,
    ApprovalExpiredError,
    ApprovalNotFoundError,
    ApprovalService,
)

router = APIRouter(prefix="/approvals", tags=["approvals"], dependencies=[Depends(require_admin)])


@router.get("", response_model=list[ApprovalOut])
def list_approvals(
    session: Annotated[Session, Depends(db_dep)],
    approval_status: Annotated[ApprovalStatus, Query(alias="status")] = ApprovalStatus.PENDING,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> list[ApprovalRequest]:
    return list(session.execute(
        select(ApprovalRequest).where(ApprovalRequest.status == approval_status)
        .order_by(ApprovalRequest.created_at.desc()).limit(limit)
    ).scalars())


@router.get("/{approval_id}", response_model=ApprovalOut)
def get_approval(approval_id: uuid.UUID, session: Annotated[Session, Depends(db_dep)]) -> ApprovalRequest:
    req = session.get(ApprovalRequest, approval_id)
    if req is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Onay talebi bulunamadı")
    return req


@router.post("/{approval_id}/decision", response_model=ApprovalOut)
def decide(
    approval_id: uuid.UUID,
    body: DecisionIn,
    session: Annotated[Session, Depends(db_dep)],
    approvals: Annotated[ApprovalService, Depends(approvals_dep)],
    principal: Annotated[Principal, Depends(current_principal)],
) -> ApprovalRequest:
    if principal.kind == "session":
        actor, channel = principal.actor, "dashboard"
    elif body.reviewer:
        actor, channel = f"api:{body.reviewer}", "dashboard"  # kanal kısıtı: REST de panel kanalı sayılır
    else:
        raise HTTPException(422, "API token ile karar verirken 'reviewer' zorunlu.")
    try:
        return approvals.decide(
            approval_id, body.decision, actor=actor, channel=channel,
            note=body.note, edited_payload=body.edited_payload,
        )
    except ApprovalNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Onay talebi bulunamadı") from exc
    except ApprovalAlreadyDecidedError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    except ApprovalExpiredError as exc:
        session.commit()  # 'expired' durumunu ve audit kaydını kalıcı yap
        raise HTTPException(status.HTTP_410_GONE, str(exc)) from exc
    except ApprovalEditRejectedError as exc:
        raise HTTPException(422,
                            {"message": str(exc), **exc.details}) from exc

"""Employer talent requests: public intake and the ops queue.

`POST /talent-requests` is unauthenticated -- employers have no account -- so it
is rate-limited by IP, length-limited by its schema and carries a honeypot. A
honeypot hit answers exactly like a real submission (201, `received`) but stores
and sends nothing, so a bot learns nothing from the response.

The ops side (`/ops/talent-requests`) is behind `talent_requests.read` / `.write`
(ops admin and super admin). A request holds an outside person's contact details,
so it is not readable with `talent.read`, which reviewers and company accounts
also hold.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session

from app.api.v1.domains.ops.schemas import AuditLogOut
from app.api.v1.domains.talent_requests.schemas import (
    RequestStatus,
    TalentRequestCountsOut,
    TalentRequestDetailOut,
    TalentRequestIn,
    TalentRequestListOut,
    TalentRequestOut,
    TalentRequestPatchIn,
    TalentRequestReceivedOut,
)
from app.core import ratelimit
from app.core.authz import require_permission
from app.db.session import get_db
from app.models.identity import User
from app.models.talent_requests import STATUSES, TalentRequest
from app.services.talent_requests import intake

router = APIRouter(tags=["talent-requests"])

# Per IP. A real employer sends one or two; the limit exists to stop the form
# from being used to flood the team inbox.
SUBMIT_LIMIT = 8
SUBMIT_WINDOW_SECONDS = 3600


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("X-Forwarded-For")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


@router.post("/talent-requests", status_code=201, response_model=TalentRequestReceivedOut)
def submit_talent_request(
    payload: TalentRequestIn,
    request: Request,
    db: Session = Depends(get_db),
) -> TalentRequestReceivedOut:
    """Store an employer's request and email the team. No account needed."""
    ratelimit.check(
        f"talent-request:{_client_ip(request)}",
        limit=SUBMIT_LIMIT,
        window_seconds=SUBMIT_WINDOW_SECONDS,
    )
    if payload.website and payload.website.strip():
        # Same shape as success; nothing stored, nothing mailed.
        return TalentRequestReceivedOut(id=0)

    row = intake.create(
        db,
        company=payload.company,
        contact_name=payload.contact_name,
        email=payload.email,
        phone=payload.phone,
        role=payload.role,
        skills=payload.skills,
        headcount=payload.headcount,
        timeline=payload.timeline,
        budget=payload.budget,
        details=payload.details,
    )
    db.commit()
    return TalentRequestReceivedOut(id=row.id)


@router.get("/ops/talent-requests", response_model=TalentRequestListOut)
def list_talent_requests(
    status: RequestStatus | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=500),
    _staff: User = Depends(require_permission("talent_requests.read")),
    db: Session = Depends(get_db),
) -> TalentRequestListOut:
    """Newest first. `counts` covers every request, not just this page."""
    rows = intake.list_requests(db, status=status, limit=limit)
    return TalentRequestListOut(
        requests=[TalentRequestOut(**intake.as_payload(row)) for row in rows],
        counts=TalentRequestCountsOut(**intake.status_counts(db)),
    )


@router.get("/ops/talent-requests/{request_id}", response_model=TalentRequestDetailOut)
def get_talent_request(
    request_id: int,
    _staff: User = Depends(require_permission("talent_requests.read")),
    db: Session = Depends(get_db),
) -> TalentRequestDetailOut:
    return _detail(db, intake.get(db, request_id))


@router.patch("/ops/talent-requests/{request_id}", response_model=TalentRequestDetailOut)
def update_talent_request(
    request_id: int,
    payload: TalentRequestPatchIn,
    actor: User = Depends(require_permission("talent_requests.write")),
    db: Session = Depends(get_db),
) -> TalentRequestDetailOut:
    """Move the status and/or replace the internal notes. Each change is audited."""
    row = intake.get(db, request_id)
    intake.update(
        db,
        actor,
        row,
        status=payload.status,
        notes=payload.notes,
        notes_set="notes" in payload.model_fields_set,
    )
    db.commit()
    return _detail(db, row)


def _detail(db: Session, row: TalentRequest) -> TalentRequestDetailOut:
    return TalentRequestDetailOut(
        request=TalentRequestOut(**intake.as_payload(row)),
        allowed_statuses=[
            status for status in STATUSES if status in intake.TRANSITIONS.get(row.status, ())
        ],
        history=[
            AuditLogOut(
                id=entry.id,
                actor_user_id=entry.actor_user_id,
                actor_role_code=entry.actor_role_code,
                action=entry.action,
                target_type=entry.target_type,
                target_id=entry.target_id,
                reason=entry.reason,
                context=entry.context,
                request_id=entry.request_id,
                created_at=entry.created_at,
            )
            for entry in intake.history(db, row)
        ],
    )


__all__ = ["router"]

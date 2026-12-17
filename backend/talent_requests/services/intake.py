"""Talent request intake and the ops workflow (model: talent_requests.models).

A request is saved first and announced second, in the same transaction: the alert
is a durable `send_email` job, so a mail outage delays the email but never loses
the request, and a failed insert never sends an alert about nothing. The alert
goes to `TALENT_REQUEST_NOTIFY_EMAIL` with the employer's address as Reply-To, so
answering the alert answers the employer.

Staff changes (status, notes) are audited in the same transaction as the change.
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import ApiError
from app.worker.jobs import enqueue
from identity.models import User
from operations.access_models import AuditLog
from operations.services import audit
from talent_requests.models import (
    STATUS_CLOSED,
    STATUS_CONTACTED,
    STATUS_NEW,
    STATUS_QUALIFIED,
    STATUSES,
    TalentRequest,
)

TARGET_TYPE = "talent_request"

# Forward through the funnel, with two deliberate exceptions: anything can be
# closed (a lead that goes quiet), and a closed request can be reopened as
# contacted when the employer comes back. Nothing returns to "new": that state
# means "nobody has looked yet", and once somebody has, it is no longer true.
TRANSITIONS: dict[str, frozenset[str]] = {
    STATUS_NEW: frozenset({STATUS_CONTACTED, STATUS_QUALIFIED, STATUS_CLOSED}),
    STATUS_CONTACTED: frozenset({STATUS_QUALIFIED, STATUS_CLOSED}),
    STATUS_QUALIFIED: frozenset({STATUS_CLOSED}),
    STATUS_CLOSED: frozenset({STATUS_CONTACTED}),
}

HEADCOUNT_LABELS = {"1": "1 person", "2-5": "2-5 people", "6-15": "6-15 people", "16+": "16 or more"}
TIMELINE_LABELS = {
    "asap": "As soon as possible",
    "2_weeks": "Within 2 weeks",
    "1_month": "Within a month",
    "1_3_months": "In 1-3 months",
    "exploring": "Just exploring",
}
BUDGET_LABELS = {
    "lt_300": "Under $300",
    "300_600": "$300-$600",
    "600_1200": "$600-$1,200",
    "1200_2500": "$1,200-$2,500",
    "gt_2500": "Over $2,500",
    "discuss": "Prefer to discuss",
}


def _blank_to_none(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip()
    return value or None


def create(
    db: Session,
    *,
    company: str,
    contact_name: str,
    email: str,
    role: str,
    details: str,
    phone: str | None = None,
    skills: str | None = None,
    headcount: str | None = None,
    timeline: str | None = None,
    budget: str | None = None,
) -> TalentRequest:
    """Store one request and enqueue the team alert. The caller commits."""
    normalised = email.strip().lower()
    local, _, domain = normalised.partition("@")
    if not local or "." not in domain or " " in normalised:
        raise ApiError(400, "invalid_email", "Enter an email address we can reply to.")

    row = TalentRequest(
        company=company.strip(),
        contact_name=contact_name.strip(),
        email=normalised,
        phone=_blank_to_none(phone),
        role=role.strip(),
        skills=_blank_to_none(skills),
        headcount=headcount,
        timeline=timeline,
        budget=budget,
        details=details.strip(),
        status=STATUS_NEW,
    )
    db.add(row)
    db.flush()

    audit.record(
        db,
        action="talent_request.received",
        target_type=TARGET_TYPE,
        target_id=row.id,
        context={"source": "web_hire"},
    )
    enqueue(
        db,
        "send_email",
        {
            "to": get_settings().TALENT_REQUEST_NOTIFY_EMAIL or "hello@nelavista.com",
            "reply_to": row.email,
            "subject": alert_subject(row),
            "body": alert_body(row),
        },
        # One alert per request, however often the job is retried.
        key=f"talent-request-alert:{row.id}",
    )
    db.flush()
    return row


def alert_subject(row: TalentRequest) -> str:
    return f"New talent request: {row.company} ({row.role})"


def alert_rows(row: TalentRequest) -> list[tuple[str, str]]:
    """The labelled fields of the alert, blanks dropped."""
    pairs: list[tuple[str, str | None]] = [
        ("Company", row.company),
        ("Contact", row.contact_name),
        ("Email", row.email),
        ("Phone", row.phone),
        ("Role / talent needed", row.role),
        ("Skills", row.skills),
        ("Number of people", HEADCOUNT_LABELS.get(row.headcount or "")),
        ("Start", TIMELINE_LABELS.get(row.timeline or "")),
        ("Budget / person / month", BUDGET_LABELS.get(row.budget or "")),
        ("Details", row.details),
    ]
    return [(label, value) for label, value in pairs if value]


def alert_body(row: TalentRequest) -> str:
    """Plain text: the worker sends text only, and the content is user input, so
    there is no HTML to escape or to get wrong."""
    lines = "\n".join(f"{label}: {value}" for label, value in alert_rows(row))
    return (
        "A new talent request came in through nelavista.com/hire.\n\n"
        f"{lines}\n\n"
        f"Reply to {row.contact_name} at {row.email}.\n"
        f"Request #{row.id} is in the ops console under Talent requests.\n"
    )


def get(db: Session, request_id: int) -> TalentRequest:
    row = db.get(TalentRequest, request_id)
    if row is None:
        raise ApiError(404, "talent_request_not_found", "That talent request does not exist.")
    return row


def list_requests(
    db: Session, *, status: str | None = None, limit: int = 200
) -> list[TalentRequest]:
    stmt = select(TalentRequest).order_by(TalentRequest.id.desc()).limit(limit)
    if status:
        if status not in STATUSES:
            raise ApiError(400, "invalid_status", "Use new, contacted, qualified or closed.")
        stmt = stmt.where(TalentRequest.status == status)
    return list(db.scalars(stmt).all())


def status_counts(db: Session) -> dict[str, int]:
    rows = db.execute(
        select(TalentRequest.status, func.count(TalentRequest.id)).group_by(TalentRequest.status)
    ).all()
    found = {status: int(count) for status, count in rows}
    return {status: found.get(status, 0) for status in STATUSES}


def history(db: Session, row: TalentRequest) -> list[AuditLog]:
    return list(
        db.scalars(
            select(AuditLog)
            .where(AuditLog.target_type == TARGET_TYPE, AuditLog.target_id == str(row.id))
            .order_by(AuditLog.id)
        ).all()
    )


def update(
    db: Session,
    actor: User,
    row: TalentRequest,
    *,
    status: str | None = None,
    notes: str | None = None,
    notes_set: bool = False,
) -> TalentRequest:
    """Apply a status move and/or a notes edit, auditing each one that changes."""
    role_code = actor.role.code if actor.role else None

    if status is not None and status != row.status:
        if status not in STATUSES:
            raise ApiError(400, "invalid_status", "Use new, contacted, qualified or closed.")
        if status not in TRANSITIONS.get(row.status, frozenset()):
            raise ApiError(
                409,
                "talent_request_transition_invalid",
                f"A {row.status} request cannot move to {status}.",
                details={"from": row.status, "to": status},
            )
        previous = row.status
        row.status = status
        audit.record(
            db,
            action="talent_request.status_changed",
            actor_user_id=actor.id,
            actor_role_code=role_code,
            target_type=TARGET_TYPE,
            target_id=row.id,
            context={"from": previous, "to": status},
        )

    if notes_set:
        cleaned = _blank_to_none(notes)
        if cleaned != row.notes:
            row.notes = cleaned
            # The note itself stays on the request; the trail records that it
            # changed and who changed it, not a second copy of internal text.
            audit.record(
                db,
                action="talent_request.notes_updated",
                actor_user_id=actor.id,
                actor_role_code=role_code,
                target_type=TARGET_TYPE,
                target_id=row.id,
                context={"length": len(cleaned or "")},
            )

    db.flush()
    return row


def as_payload(row: TalentRequest) -> dict[str, Any]:
    return {
        "id": row.id,
        "company": row.company,
        "contact_name": row.contact_name,
        "email": row.email,
        "phone": row.phone,
        "role": row.role,
        "skills": row.skills,
        "headcount": row.headcount,
        "timeline": row.timeline,
        "budget": row.budget,
        "details": row.details,
        "status": row.status,
        "notes": row.notes,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


__all__ = [
    "TRANSITIONS",
    "alert_body",
    "alert_rows",
    "alert_subject",
    "as_payload",
    "create",
    "get",
    "history",
    "list_requests",
    "status_counts",
    "update",
]

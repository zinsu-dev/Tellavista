"""Employer talent requests: the intake behind the public /hire pages.

An organisation describes the people it needs and Nelavista's team works the
request by hand (curated matching), so this is a lead record with a status, not
a self-service job post. No account is needed to submit one, and nothing about
any student is exposed to the employer by submitting it: introductions happen
later, through the scoped, expiring share links students control.

The status moves forward through a small, explicit table (see
`talent_requests.services.intake.TRANSITIONS`) and every staff change is
written to the audit log in the same transaction.

Kept apart from `talent` (the student-owned profile and share links) on purpose:
an employer lead and a student's evidence have different owners and different
privacy rules, and sharing a module is how those rules start to blur.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.model_base import Base

STATUS_NEW = "new"
STATUS_CONTACTED = "contacted"
STATUS_QUALIFIED = "qualified"
STATUS_CLOSED = "closed"
STATUSES: tuple[str, ...] = (STATUS_NEW, STATUS_CONTACTED, STATUS_QUALIFIED, STATUS_CLOSED)

# The public form offers these as fixed choices; free text would make the queue
# impossible to sort and the email harder to read. Labels live in the service.
HEADCOUNTS: tuple[str, ...] = ("1", "2-5", "6-15", "16+")
TIMELINES: tuple[str, ...] = ("asap", "2_weeks", "1_month", "1_3_months", "exploring")
BUDGETS: tuple[str, ...] = (
    "lt_300",
    "300_600",
    "600_1200",
    "1200_2500",
    "gt_2500",
    "discuss",
)


class TalentRequest(Base):
    """One organisation's request for talent, submitted from /hire/request."""

    __tablename__ = "talent_requests"

    id: Mapped[int] = mapped_column(primary_key=True)
    company: Mapped[str] = mapped_column(String(150), nullable=False)
    contact_name: Mapped[str] = mapped_column(String(120), nullable=False)
    # Stored lower-cased; indexed so ops can find every request from one address.
    email: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    phone: Mapped[str | None] = mapped_column(String(40))
    role: Mapped[str] = mapped_column(String(200), nullable=False)
    skills: Mapped[str | None] = mapped_column(String(500))
    headcount: Mapped[str | None] = mapped_column(String(20))
    timeline: Mapped[str | None] = mapped_column(String(30))
    budget: Mapped[str | None] = mapped_column(String(30))
    details: Mapped[str] = mapped_column(Text, nullable=False)

    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default=STATUS_NEW, server_default=STATUS_NEW, index=True
    )
    # Internal only: never returned by the public endpoint.
    notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

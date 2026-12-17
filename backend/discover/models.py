"""Discover: verified student opportunities (scholarships, fellowships, competitions...).

Deliberately separate from `Opportunity` in `matching.py`. That model is managed and
external *work* (requirements, matching, the fee switch). These are third-party
programmes a student applies to on the organisation's own site, so nothing here moves
money and nothing claims Nelavista knows the outcome of an application.

Trust rules this schema exists to enforce (see `app/services/discover/catalog.py`):

* Every row records where it came from (`source_url`) and the official application
  route (`application_url`). Neither is guessed; ops pastes them from the official page,
  and only http/https links are stored.
* A row reaches students only when it is published AND verified AND not archived.
  Publishing is refused server-side otherwise.
* Open / closing soon / closed is always computed from dates (plus the manual close),
  never typed, so an expired programme cannot keep showing as open.
* "I applied" is the student's own record (`source = self_reported`), never a claim
  that the organisation received anything.
"""
from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.model_base import Base, TimestampMixin
from operations.access_models import JSONPayload

VERIFICATION_UNVERIFIED = "unverified"
VERIFICATION_VERIFIED = "verified"
VERIFICATION_REJECTED = "rejected"
VERIFICATION_STATUSES: tuple[str, ...] = (
    VERIFICATION_UNVERIFIED,
    VERIFICATION_VERIFIED,
    VERIFICATION_REJECTED,
)

REPORT_REASONS: tuple[str, ...] = ("expired", "broken_link", "wrong_info", "scam", "other")


class StudentOpportunity(Base, TimestampMixin):
    """One third-party programme a student can apply to on the organiser's site."""

    __tablename__ = "student_opportunities"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    slug: Mapped[str] = mapped_column(String(160), nullable=False, unique=True, index=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    organization: Mapped[str] = mapped_column(String(150), nullable=False)
    summary: Mapped[str | None] = mapped_column(String(300))
    description: Mapped[str | None] = mapped_column(Text)
    eligibility: Mapped[str | None] = mapped_column(Text)
    benefits: Mapped[str | None] = mapped_column(Text)
    requirements: Mapped[str | None] = mapped_column(Text)
    # One step per line.
    application_steps: Mapped[str | None] = mapped_column(Text)
    # The short "Eligible:" line on a card.
    eligible_summary: Mapped[str | None] = mapped_column(String(150))

    category: Mapped[str] = mapped_column(
        String(40), default="other", server_default="other", nullable=False, index=True
    )
    # Extra category keys beyond `category`; the primary one is never repeated here.
    extra_categories: Mapped[list | None] = mapped_column(JSONPayload)
    # Discipline keys; ["all"] or empty means every discipline.
    disciplines: Mapped[list | None] = mapped_column(JSONPayload)
    # Level keys; empty means every level.
    levels: Mapped[list | None] = mapped_column(JSONPayload)
    # Free search keywords (AI, LASU, finance...).
    tags: Mapped[list | None] = mapped_column(JSONPayload)
    location_scope: Mapped[str] = mapped_column(
        String(20), default="nigeria", server_default="nigeria", nullable=False
    )
    location: Mapped[str | None] = mapped_column(String(150))
    delivery_format: Mapped[str | None] = mapped_column(String(20))

    opens_at: Mapped[date | None] = mapped_column(Date)
    deadline: Mapped[date | None] = mapped_column(Date, index=True)
    is_rolling: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", nullable=False
    )
    deadline_note: Mapped[str | None] = mapped_column(String(200))
    manually_closed: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", nullable=False
    )

    application_url: Mapped[str | None] = mapped_column(String(500))
    official_website: Mapped[str | None] = mapped_column(String(500))
    source_url: Mapped[str | None] = mapped_column(String(500))
    # A real, signed partnership only; `partner_note` records the agreement.
    is_partner: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", nullable=False
    )
    partner_note: Mapped[str | None] = mapped_column(String(300))

    verification_status: Mapped[str] = mapped_column(
        String(20),
        default=VERIFICATION_UNVERIFIED,
        server_default=VERIFICATION_UNVERIFIED,
        nullable=False,
    )
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    verified_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Ops-only: what was checked, where, and when to look again.
    verification_notes: Mapped[str | None] = mapped_column(Text)

    is_published: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", nullable=False, index=True
    )
    featured: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", nullable=False
    )
    is_archived: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", nullable=False
    )
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))

    @property
    def categories(self) -> list[str]:
        extra = [c for c in (self.extra_categories or []) if c != self.category]
        return [self.category, *extra]

    @property
    def is_verified(self) -> bool:
        return self.verification_status == VERIFICATION_VERIFIED


class StudentOpportunitySave(Base):
    """A student's bookmark. Unique per student and opportunity, so saving is idempotent."""

    __tablename__ = "student_opportunity_saves"
    __table_args__ = (
        UniqueConstraint("user_id", "opportunity_id", name="uq_student_opportunity_save"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    opportunity_id: Mapped[int] = mapped_column(
        ForeignKey("student_opportunities.id", ondelete="CASCADE"), nullable=False, index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    opportunity: Mapped[StudentOpportunity] = relationship()


class StudentOpportunityApplication(Base):
    """A student's own record that they applied on the organiser's site.

    `source` is always `self_reported` today: it is never shown as confirmed by the
    organisation. `partner` is reserved for a future integration that reports back.
    """

    __tablename__ = "student_opportunity_applications"
    __table_args__ = (
        UniqueConstraint("user_id", "opportunity_id", name="uq_student_opportunity_application"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    opportunity_id: Mapped[int] = mapped_column(
        ForeignKey("student_opportunities.id", ondelete="CASCADE"), nullable=False, index=True
    )
    source: Mapped[str] = mapped_column(
        String(20), default="self_reported", server_default="self_reported", nullable=False
    )
    applied_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    opportunity: Mapped[StudentOpportunity] = relationship()


class StudentOpportunityReport(Base):
    """A student flagging a listing: expired, broken link, wrong details, scam."""

    __tablename__ = "student_opportunity_reports"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    opportunity_id: Mapped[int] = mapped_column(
        ForeignKey("student_opportunities.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    reason: Mapped[str] = mapped_column(String(30), nullable=False)
    details: Mapped[str | None] = mapped_column(Text)
    resolved: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", nullable=False, index=True
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    resolution_note: Mapped[str | None] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    opportunity: Mapped[StudentOpportunity] = relationship()

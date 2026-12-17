"""Gigs: paid work that someone else offers and pays for.

A gig is a listing from a provider -- an external board whose terms allow its
listings to be shown here (synced by a worker job), a partner such as
Naijalancers whose gigs ops adds by hand after checking them, or a gig ops adds
directly. The student applies on the provider's own page and the provider pays.
Nelavista never handles the money, which is what separates a gig from managed
Work (`work.models` / `money.models`): nothing here touches the ledger.

* `GigProvider` -- where listings come from, the terms basis for showing them,
  the adapter that fetches them and the sync health (last run, failures).
* `GigSyncRun` -- one sync attempt and its counts, so a failing feed is visible.
* `Gig` -- one normalised listing. `locked_fields` are fields ops edited on a
  synced gig; the next sync leaves them alone. `duplicate_of_id` hides a second
  copy of the same job from another provider behind the first one.
* `GigSave`, `GigApplication` -- one student's saved list and their own "I
  applied" record (self-reported: the application happens on the provider's
  site, so Nelavista cannot know the outcome).
* `GigEvent` -- views, saves and apply-outs, for the demand numbers ops uses.

Pay amounts are whole currency units (naira, dollars), exactly as providers
state them -- not minor units like the ledger -- because they are display-only.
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

ORIGIN_EXTERNAL = "external"
ORIGIN_MANUAL = "manual"
ORIGIN_PARTNER = "partner"
ORIGINS: tuple[str, ...] = (ORIGIN_EXTERNAL, ORIGIN_MANUAL, ORIGIN_PARTNER)

PROVIDER_KINDS: tuple[str, ...] = ("api", "manual", "partner")
AUTH_METHODS: tuple[str, ...] = ("none", "bearer", "api_key_header", "query_param")

SOURCE_OPEN = "OPEN"
SOURCE_CLOSED = "CLOSED"
SOURCE_UNKNOWN = "UNKNOWN"
SOURCE_STATUSES: tuple[str, ...] = (SOURCE_OPEN, SOURCE_CLOSED, SOURCE_UNKNOWN)


class GigProvider(Base, TimestampMixin):
    __tablename__ = "gig_providers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    slug: Mapped[str] = mapped_column(String(60), nullable=False, unique=True, index=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    kind: Mapped[str] = mapped_column(String(20), default="api", server_default="api", nullable=False)
    adapter: Mapped[str] = mapped_column(
        String(40), default="manual", server_default="manual", nullable=False
    )
    api_base_url: Mapped[str | None] = mapped_column(String(500))
    auth_method: Mapped[str] = mapped_column(
        String(20), default="none", server_default="none", nullable=False
    )
    auth_param: Mapped[str | None] = mapped_column(String(60))
    # The NAME of an environment variable holding the key. The key itself is never
    # stored in the database or returned by the API.
    credentials_env: Mapped[str | None] = mapped_column(String(80))
    config: Mapped[dict | None] = mapped_column(JSONPayload)
    website_url: Mapped[str | None] = mapped_column(String(500))
    terms_url: Mapped[str | None] = mapped_column(String(500))
    redistribution_basis: Mapped[str | None] = mapped_column(Text)
    redistribution_confirmed: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", nullable=False
    )
    attribution_text: Mapped[str | None] = mapped_column(String(200))
    enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", nullable=False)
    auto_publish: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", nullable=False
    )
    sync_frequency_minutes: Mapped[int] = mapped_column(
        Integer, default=360, server_default="360", nullable=False
    )
    stale_after_hours: Mapped[int] = mapped_column(Integer, default=72, server_default="72", nullable=False)
    last_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_status: Mapped[str | None] = mapped_column(String(20))
    last_error: Mapped[str | None] = mapped_column(Text)
    consecutive_failures: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )


class GigSyncRun(Base):
    __tablename__ = "gig_sync_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    provider_id: Mapped[int] = mapped_column(
        ForeignKey("gig_providers.id", ondelete="CASCADE"), nullable=False, index=True
    )
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(
        String(20), default="running", server_default="running", nullable=False
    )
    triggered_by: Mapped[str | None] = mapped_column(String(60))
    fetched: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    created: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    updated: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    closed: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    skipped: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    duplicates: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    errors: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    error: Mapped[str | None] = mapped_column(Text)
    notes: Mapped[str | None] = mapped_column(Text)

    provider: Mapped[GigProvider] = relationship()


class Gig(Base, TimestampMixin):
    __tablename__ = "gigs"
    __table_args__ = (UniqueConstraint("provider_id", "source_gig_id", name="uq_gig_provider_source"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    slug: Mapped[str] = mapped_column(String(180), nullable=False, unique=True, index=True)
    provider_id: Mapped[int] = mapped_column(
        ForeignKey("gig_providers.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    source_gig_id: Mapped[str | None] = mapped_column(String(120))
    origin: Mapped[str] = mapped_column(
        String(20), default=ORIGIN_EXTERNAL, server_default=ORIGIN_EXTERNAL, nullable=False
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    organization: Mapped[str] = mapped_column(String(150), nullable=False)
    organization_logo_url: Mapped[str | None] = mapped_column(String(500))
    summary: Mapped[str | None] = mapped_column(String(300))
    description: Mapped[str | None] = mapped_column(Text)
    requirements: Mapped[str | None] = mapped_column(Text)
    eligibility: Mapped[str | None] = mapped_column(Text)
    category: Mapped[str] = mapped_column(
        String(40), default="other", server_default="other", nullable=False, index=True
    )
    skills: Mapped[list | None] = mapped_column(JSONPayload)
    # Whole currency units as the provider states them (display only).
    pay_min: Mapped[int | None] = mapped_column(Integer)
    pay_max: Mapped[int | None] = mapped_column(Integer)
    currency: Mapped[str | None] = mapped_column(String(10))
    pay_type: Mapped[str] = mapped_column(
        String(20), default="not_stated", server_default="not_stated", nullable=False
    )
    pay_text: Mapped[str | None] = mapped_column(String(120))
    work_type: Mapped[str | None] = mapped_column(String(20))
    location_type: Mapped[str] = mapped_column(
        String(20), default="remote", server_default="remote", nullable=False
    )
    location: Mapped[str | None] = mapped_column(String(200))
    application_url: Mapped[str | None] = mapped_column(String(500))
    source_url: Mapped[str | None] = mapped_column(String(500))
    # Where a manual/partner gig came from when there is no public listing URL
    # (a contact, an agreement reference).
    external_reference: Mapped[str | None] = mapped_column(String(200))
    posted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deadline: Mapped[date | None] = mapped_column(Date)
    source_status: Mapped[str] = mapped_column(
        String(20), default=SOURCE_UNKNOWN, server_default=SOURCE_UNKNOWN, nullable=False
    )
    status_override: Mapped[str | None] = mapped_column(String(20))
    last_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    dedupe_key: Mapped[str | None] = mapped_column(String(64), index=True)
    duplicate_of_id: Mapped[int | None] = mapped_column(
        ForeignKey("gigs.id", ondelete="SET NULL"), index=True
    )
    locked_fields: Mapped[list | None] = mapped_column(JSONPayload)
    raw: Mapped[dict | None] = mapped_column(JSONPayload)
    is_published: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", nullable=False, index=True
    )
    featured: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", nullable=False)
    is_archived: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", nullable=False
    )
    removed_reason: Mapped[str | None] = mapped_column(String(200))
    verified_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    provider: Mapped[GigProvider] = relationship(lazy="joined")

    @property
    def skill_list(self) -> list[str]:
        return [str(s) for s in (self.skills or []) if s]

    @property
    def locked(self) -> set[str]:
        return {str(f) for f in (self.locked_fields or [])}


class GigSave(Base):
    __tablename__ = "gig_saves"
    __table_args__ = (UniqueConstraint("user_id", "gig_id", name="uq_gig_save"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    gig_id: Mapped[int] = mapped_column(ForeignKey("gigs.id", ondelete="CASCADE"), nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class GigApplication(Base):
    """The student's own "I applied" record. Self-reported by design."""

    __tablename__ = "gig_applications"
    __table_args__ = (UniqueConstraint("user_id", "gig_id", name="uq_gig_application"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    gig_id: Mapped[int] = mapped_column(ForeignKey("gigs.id", ondelete="CASCADE"), nullable=False, index=True)
    source: Mapped[str] = mapped_column(
        String(20), default="self_reported", server_default="self_reported", nullable=False
    )
    applied_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class GigEvent(Base):
    __tablename__ = "gig_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    gig_id: Mapped[int] = mapped_column(ForeignKey("gigs.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)
    event_type: Mapped[str] = mapped_column(String(30), nullable=False, index=True)
    channel: Mapped[str | None] = mapped_column(String(30))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )

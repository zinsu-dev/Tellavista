"""gigs: providers, sync runs, listings, saves, self-reported applications, events

Revision ID: 20261215_1100
Revises: 20261215_1000
Create Date: 2026-12-15

Paid gigs that a provider offers and pays for (V1 `a7d2f9c41e83`). Purely
additive: six new tables, nothing existing changes. Managed Work and the ledger
are untouched -- Nelavista never handles a gig's money.

The built-in providers are inserted here so every environment has them, not only
databases that ran the local seed:

* `nelavista` -- gigs ops adds directly (manual, enabled);
* `naijalancers` -- a partner whose gigs ops adds after checking them with
  Naijalancers (manual, enabled; no page is scraped);
* `jobicy` -- a public API, created DISABLED: someone must read its terms,
  record the basis and confirm before it is ever synced.
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "20261215_1100"
down_revision: str | None = "20261215_1000"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSONPayload = sa.JSON().with_variant(JSONB, "postgresql")


def _timestamps() -> list[sa.Column]:
    return [
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    ]


def upgrade() -> None:
    providers = op.create_table(
        "gig_providers",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("slug", sa.String(length=60), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("kind", sa.String(length=20), nullable=False, server_default="api"),
        sa.Column("adapter", sa.String(length=40), nullable=False, server_default="manual"),
        sa.Column("api_base_url", sa.String(length=500), nullable=True),
        sa.Column("auth_method", sa.String(length=20), nullable=False, server_default="none"),
        sa.Column("auth_param", sa.String(length=60), nullable=True),
        sa.Column("credentials_env", sa.String(length=80), nullable=True),
        sa.Column("config", JSONPayload, nullable=True),
        sa.Column("website_url", sa.String(length=500), nullable=True),
        sa.Column("terms_url", sa.String(length=500), nullable=True),
        sa.Column("redistribution_basis", sa.Text(), nullable=True),
        sa.Column("redistribution_confirmed", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("attribution_text", sa.String(length=200), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("auto_publish", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("sync_frequency_minutes", sa.Integer(), nullable=False, server_default="360"),
        sa.Column("stale_after_hours", sa.Integer(), nullable=False, server_default="72"),
        sa.Column("last_sync_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_success_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_status", sa.String(length=20), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("consecutive_failures", sa.Integer(), nullable=False, server_default="0"),
        *_timestamps(),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_gig_providers_slug", "gig_providers", ["slug"], unique=True)

    op.create_table(
        "gig_sync_runs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("provider_id", sa.Integer(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="running"),
        sa.Column("triggered_by", sa.String(length=60), nullable=True),
        sa.Column("fetched", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("updated", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("closed", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("skipped", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("duplicates", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("errors", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(["provider_id"], ["gig_providers.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_gig_sync_runs_provider_id", "gig_sync_runs", ["provider_id"])
    op.create_index("ix_gig_sync_runs_started_at", "gig_sync_runs", ["started_at"])

    op.create_table(
        "gigs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("slug", sa.String(length=180), nullable=False),
        sa.Column("provider_id", sa.Integer(), nullable=False),
        sa.Column("source_gig_id", sa.String(length=120), nullable=True),
        sa.Column("origin", sa.String(length=20), nullable=False, server_default="external"),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("organization", sa.String(length=150), nullable=False),
        sa.Column("organization_logo_url", sa.String(length=500), nullable=True),
        sa.Column("summary", sa.String(length=300), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("requirements", sa.Text(), nullable=True),
        sa.Column("eligibility", sa.Text(), nullable=True),
        sa.Column("category", sa.String(length=40), nullable=False, server_default="other"),
        sa.Column("skills", JSONPayload, nullable=True),
        sa.Column("pay_min", sa.Integer(), nullable=True),
        sa.Column("pay_max", sa.Integer(), nullable=True),
        sa.Column("currency", sa.String(length=10), nullable=True),
        sa.Column("pay_type", sa.String(length=20), nullable=False, server_default="not_stated"),
        sa.Column("pay_text", sa.String(length=120), nullable=True),
        sa.Column("work_type", sa.String(length=20), nullable=True),
        sa.Column("location_type", sa.String(length=20), nullable=False, server_default="remote"),
        sa.Column("location", sa.String(length=200), nullable=True),
        sa.Column("application_url", sa.String(length=500), nullable=True),
        sa.Column("source_url", sa.String(length=500), nullable=True),
        sa.Column("external_reference", sa.String(length=200), nullable=True),
        sa.Column("posted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deadline", sa.Date(), nullable=True),
        sa.Column("source_status", sa.String(length=20), nullable=False, server_default="UNKNOWN"),
        sa.Column("status_override", sa.String(length=20), nullable=True),
        sa.Column("last_verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("dedupe_key", sa.String(length=64), nullable=True),
        sa.Column("duplicate_of_id", sa.Integer(), nullable=True),
        sa.Column("locked_fields", JSONPayload, nullable=True),
        sa.Column("raw", JSONPayload, nullable=True),
        sa.Column("is_published", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("featured", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("is_archived", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("removed_reason", sa.String(length=200), nullable=True),
        sa.Column("verified_by", sa.Integer(), nullable=True),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        *_timestamps(),
        sa.ForeignKeyConstraint(["provider_id"], ["gig_providers.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["duplicate_of_id"], ["gigs.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["verified_by"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("provider_id", "source_gig_id", name="uq_gig_provider_source"),
    )
    op.create_index("ix_gigs_slug", "gigs", ["slug"], unique=True)
    op.create_index("ix_gigs_provider_id", "gigs", ["provider_id"])
    op.create_index("ix_gigs_category", "gigs", ["category"])
    op.create_index("ix_gigs_dedupe_key", "gigs", ["dedupe_key"])
    op.create_index("ix_gigs_duplicate_of_id", "gigs", ["duplicate_of_id"])
    op.create_index("ix_gigs_is_published", "gigs", ["is_published"])

    op.create_table(
        "gig_saves",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("gig_id", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["gig_id"], ["gigs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "gig_id", name="uq_gig_save"),
    )
    op.create_index("ix_gig_saves_user_id", "gig_saves", ["user_id"])
    op.create_index("ix_gig_saves_gig_id", "gig_saves", ["gig_id"])

    op.create_table(
        "gig_applications",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("gig_id", sa.Integer(), nullable=False),
        sa.Column("source", sa.String(length=20), nullable=False, server_default="self_reported"),
        sa.Column("applied_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["gig_id"], ["gigs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "gig_id", name="uq_gig_application"),
    )
    op.create_index("ix_gig_applications_user_id", "gig_applications", ["user_id"])
    op.create_index("ix_gig_applications_gig_id", "gig_applications", ["gig_id"])

    op.create_table(
        "gig_events",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("gig_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=True),
        sa.Column("event_type", sa.String(length=30), nullable=False),
        sa.Column("channel", sa.String(length=30), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["gig_id"], ["gigs.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_gig_events_gig_id", "gig_events", ["gig_id"])
    op.create_index("ix_gig_events_user_id", "gig_events", ["user_id"])
    op.create_index("ix_gig_events_event_type", "gig_events", ["event_type"])
    op.create_index("ix_gig_events_created_at", "gig_events", ["created_at"])

    # Built-in providers. A migration must not import app code (it would change
    # under an old revision), so the rows are frozen here; test_gigs.py checks
    # they match app/seed/gig_providers.py, which seeds model-built databases.
    keys = sorted({key for row in DEFAULT_PROVIDERS for key in row})
    op.bulk_insert(providers, [{key: row.get(key) for key in keys} for row in DEFAULT_PROVIDERS])


_MANUAL_RECHECK_HOURS = 14 * 24

DEFAULT_PROVIDERS: tuple[dict, ...] = (
    {
        "slug": "nelavista",
        "name": "Nelavista",
        "kind": "manual",
        "adapter": "manual",
        "auth_method": "none",
        "enabled": True,
        "redistribution_confirmed": True,
        "attribution_text": "Nelavista",
        "redistribution_basis": (
            "Gigs added by Nelavista ops after checking them directly with the organisation that pays."
        ),
        "auto_publish": False,
        "sync_frequency_minutes": 0,
        "stale_after_hours": _MANUAL_RECHECK_HOURS,
        "consecutive_failures": 0,
    },
    {
        "slug": "naijalancers",
        "name": "Naijalancers",
        "kind": "partner",
        "adapter": "manual",
        "auth_method": "none",
        "website_url": "https://naijalancers.com",
        "enabled": True,
        "redistribution_confirmed": True,
        "attribution_text": "Naijalancers",
        "redistribution_basis": (
            "Naijalancers is a Nelavista partner. Gigs are added by Nelavista ops only after checking the "
            "listing with Naijalancers, and every gig keeps its Naijalancers attribution and official "
            "listing URL. No page is scraped; there is no sync until Naijalancers provides an official "
            "API or feed."
        ),
        "auto_publish": False,
        "sync_frequency_minutes": 0,
        "stale_after_hours": _MANUAL_RECHECK_HOURS,
        "consecutive_failures": 0,
    },
    {
        "slug": "jobicy",
        "name": "Jobicy",
        "kind": "api",
        "adapter": "jobicy",
        "auth_method": "none",
        "api_base_url": "https://jobicy.com/api/jobs",
        "website_url": "https://jobicy.com",
        "terms_url": "https://jobicy.com/jobs-rss-feed",
        "enabled": False,
        "redistribution_confirmed": False,
        "attribution_text": "Jobicy",
        "redistribution_basis": (
            "Jobicy's public API documentation has a Fair Use section: listings may be used in your own "
            "products without individual permission, data may be stored, cached and redistributed, as "
            "long as Jobicy is clearly credited as the source and the canonical Jobicy job URL is kept. "
            "Automated polling no more than once per hour. Re-read the terms before enabling: "
            "https://jobicy.com/jobs-rss-feed"
        ),
        "auto_publish": False,
        "sync_frequency_minutes": 180,
        "stale_after_hours": 72,
        "consecutive_failures": 0,
    },
)


def downgrade() -> None:
    op.drop_table("gig_events")
    op.drop_table("gig_applications")
    op.drop_table("gig_saves")
    op.drop_table("gigs")
    op.drop_table("gig_sync_runs")
    op.drop_table("gig_providers")

"""student opportunities (Discover)

Revision ID: 20261215_1000
Revises: 20261126_1400
Create Date: 2026-12-15

Verified third-party programmes students apply to on the organiser's own site
(scholarships, fellowships, competitions, internships...), ported from V1's
`student_opportunities`. Four new tables, no change to any existing table: the
managed `opportunities` table is untouched.

* `student_opportunities` -- the listing, its verification trail and publish state.
* `student_opportunity_saves` -- a student's bookmarks (unique per student).
* `student_opportunity_applications` -- a student's own "I applied" (self-reported).
* `student_opportunity_reports` -- students flagging expired or wrong listings.
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "20261215_1000"
down_revision: str | None = "20261126_1400"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_JSON = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def _timestamps() -> list[sa.Column]:
    return [
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    ]


def upgrade() -> None:
    op.create_table(
        "student_opportunities",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("slug", sa.String(length=160), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("organization", sa.String(length=150), nullable=False),
        sa.Column("summary", sa.String(length=300), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("eligibility", sa.Text(), nullable=True),
        sa.Column("benefits", sa.Text(), nullable=True),
        sa.Column("requirements", sa.Text(), nullable=True),
        sa.Column("application_steps", sa.Text(), nullable=True),
        sa.Column("eligible_summary", sa.String(length=150), nullable=True),
        sa.Column("category", sa.String(length=40), nullable=False, server_default="other"),
        sa.Column("extra_categories", _JSON, nullable=True),
        sa.Column("disciplines", _JSON, nullable=True),
        sa.Column("levels", _JSON, nullable=True),
        sa.Column("tags", _JSON, nullable=True),
        sa.Column(
            "location_scope", sa.String(length=20), nullable=False, server_default="nigeria"
        ),
        sa.Column("location", sa.String(length=150), nullable=True),
        sa.Column("delivery_format", sa.String(length=20), nullable=True),
        sa.Column("opens_at", sa.Date(), nullable=True),
        sa.Column("deadline", sa.Date(), nullable=True),
        sa.Column("is_rolling", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("deadline_note", sa.String(length=200), nullable=True),
        sa.Column("manually_closed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("application_url", sa.String(length=500), nullable=True),
        sa.Column("official_website", sa.String(length=500), nullable=True),
        sa.Column("source_url", sa.String(length=500), nullable=True),
        sa.Column("is_partner", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("partner_note", sa.String(length=300), nullable=True),
        sa.Column(
            "verification_status",
            sa.String(length=20),
            nullable=False,
            server_default="unverified",
        ),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("verified_by", sa.Integer(), nullable=True),
        sa.Column("last_checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("verification_notes", sa.Text(), nullable=True),
        sa.Column("is_published", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("featured", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("is_archived", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", sa.Integer(), nullable=True),
        *_timestamps(),
        sa.ForeignKeyConstraint(["verified_by"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_student_opportunities_slug", "student_opportunities", ["slug"], unique=True
    )
    op.create_index("ix_student_opportunities_category", "student_opportunities", ["category"])
    op.create_index("ix_student_opportunities_deadline", "student_opportunities", ["deadline"])
    op.create_index(
        "ix_student_opportunities_is_published", "student_opportunities", ["is_published"]
    )

    op.create_table(
        "student_opportunity_saves",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("opportunity_id", sa.Integer(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["opportunity_id"], ["student_opportunities.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "opportunity_id", name="uq_student_opportunity_save"),
    )
    op.create_index(
        "ix_student_opportunity_saves_user_id", "student_opportunity_saves", ["user_id"]
    )
    op.create_index(
        "ix_student_opportunity_saves_opportunity_id",
        "student_opportunity_saves",
        ["opportunity_id"],
    )

    op.create_table(
        "student_opportunity_applications",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("opportunity_id", sa.Integer(), nullable=False),
        sa.Column(
            "source", sa.String(length=20), nullable=False, server_default="self_reported"
        ),
        sa.Column(
            "applied_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["opportunity_id"], ["student_opportunities.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "user_id", "opportunity_id", name="uq_student_opportunity_application"
        ),
    )
    op.create_index(
        "ix_student_opportunity_applications_user_id",
        "student_opportunity_applications",
        ["user_id"],
    )
    op.create_index(
        "ix_student_opportunity_applications_opportunity_id",
        "student_opportunity_applications",
        ["opportunity_id"],
    )

    op.create_table(
        "student_opportunity_reports",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("opportunity_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=True),
        sa.Column("reason", sa.String(length=30), nullable=False),
        sa.Column("details", sa.Text(), nullable=True),
        sa.Column("resolved", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolved_by", sa.Integer(), nullable=True),
        sa.Column("resolution_note", sa.String(length=500), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["opportunity_id"], ["student_opportunities.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["resolved_by"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_student_opportunity_reports_opportunity_id",
        "student_opportunity_reports",
        ["opportunity_id"],
    )
    op.create_index(
        "ix_student_opportunity_reports_resolved", "student_opportunity_reports", ["resolved"]
    )


def downgrade() -> None:
    op.drop_index(
        "ix_student_opportunity_reports_resolved", table_name="student_opportunity_reports"
    )
    op.drop_index(
        "ix_student_opportunity_reports_opportunity_id", table_name="student_opportunity_reports"
    )
    op.drop_table("student_opportunity_reports")
    op.drop_index(
        "ix_student_opportunity_applications_opportunity_id",
        table_name="student_opportunity_applications",
    )
    op.drop_index(
        "ix_student_opportunity_applications_user_id",
        table_name="student_opportunity_applications",
    )
    op.drop_table("student_opportunity_applications")
    op.drop_index(
        "ix_student_opportunity_saves_opportunity_id", table_name="student_opportunity_saves"
    )
    op.drop_index("ix_student_opportunity_saves_user_id", table_name="student_opportunity_saves")
    op.drop_table("student_opportunity_saves")
    op.drop_index("ix_student_opportunities_is_published", table_name="student_opportunities")
    op.drop_index("ix_student_opportunities_deadline", table_name="student_opportunities")
    op.drop_index("ix_student_opportunities_category", table_name="student_opportunities")
    op.drop_index("ix_student_opportunities_slug", table_name="student_opportunities")
    op.drop_table("student_opportunities")

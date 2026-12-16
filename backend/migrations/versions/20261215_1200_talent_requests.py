"""talent requests

Revision ID: 20261215_1200
Revises: 20261215_1100
Create Date: 2026-12-15

`talent_requests` holds employer intake from the public /hire pages: who asked,
what they need, and where ops has got to with it (new -> contacted -> qualified ->
closed). A new table only, so this is a safe online migration.
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261215_1200"
down_revision: str | None = "20261215_1100"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "talent_requests",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("company", sa.String(length=150), nullable=False),
        sa.Column("contact_name", sa.String(length=120), nullable=False),
        sa.Column("email", sa.String(length=255), nullable=False),
        sa.Column("phone", sa.String(length=40), nullable=True),
        sa.Column("role", sa.String(length=200), nullable=False),
        sa.Column("skills", sa.String(length=500), nullable=True),
        sa.Column("headcount", sa.String(length=20), nullable=True),
        sa.Column("timeline", sa.String(length=30), nullable=True),
        sa.Column("budget", sa.String(length=30), nullable=True),
        sa.Column("details", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="new"),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_talent_requests_email", "talent_requests", ["email"], unique=False)
    op.create_index("ix_talent_requests_status", "talent_requests", ["status"], unique=False)
    op.create_index(
        "ix_talent_requests_created_at", "talent_requests", ["created_at"], unique=False
    )


def downgrade() -> None:
    op.drop_index("ix_talent_requests_created_at", table_name="talent_requests")
    op.drop_index("ix_talent_requests_status", table_name="talent_requests")
    op.drop_index("ix_talent_requests_email", table_name="talent_requests")
    op.drop_table("talent_requests")

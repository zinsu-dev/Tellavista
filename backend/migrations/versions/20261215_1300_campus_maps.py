"""multi-university campus maps

Revision ID: 20261215_1300
Revises: 20261215_1200
Create Date: 2026-12-15

Ports V1's multi-university campus map. Expand-only:

* `universities.short_name` — the name students use ("LASU"), shown in the picker.
* `campus_info.category` — the campus-map category of a map point. Existing rows
  stay null and are categorised from their kind and title when read, so nothing
  already published changes.
* `campus_maps` — one row per university: map centre, opening zoom and optional
  bounds, in micro-degrees like `campus_info`.
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261215_1300"
down_revision: str | None = "20261215_1200"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("universities", sa.Column("short_name", sa.String(length=40), nullable=True))
    op.add_column("campus_info", sa.Column("category", sa.String(length=30), nullable=True))
    op.create_table(
        "campus_maps",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "university_id",
            sa.Integer(),
            sa.ForeignKey("universities.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("center_lat_micro", sa.Integer(), nullable=False),
        sa.Column("center_lng_micro", sa.Integer(), nullable=False),
        sa.Column("zoom", sa.Integer(), nullable=False, server_default="16"),
        sa.Column("south_micro", sa.Integer(), nullable=True),
        sa.Column("west_micro", sa.Integer(), nullable=True),
        sa.Column("north_micro", sa.Integer(), nullable=True),
        sa.Column("east_micro", sa.Integer(), nullable=True),
        sa.Column(
            "updated_by",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("university_id", name="uq_campus_maps_university_id"),
    )


def downgrade() -> None:
    op.drop_table("campus_maps")
    op.drop_column("campus_info", "category")
    op.drop_column("universities", "short_name")

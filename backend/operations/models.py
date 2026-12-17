"""Operations import receipts and reconciliation state."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.model_base import Base
from operations.access_models import JSONPayload

IMPORT_PENDING = "pending"
IMPORT_RUNNING = "running"
IMPORT_DONE = "done"
IMPORT_FAILED = "failed"
IMPORT_STATUSES: tuple[str, ...] = (IMPORT_PENDING, IMPORT_RUNNING, IMPORT_DONE, IMPORT_FAILED)

IMPORT_DRY_RUN = "dry_run"
IMPORT_APPLY = "apply"
IMPORT_MODES: tuple[str, ...] = (IMPORT_DRY_RUN, IMPORT_APPLY)


class ImportRun(Base):
    """One import attempt with its reconciliation report."""

    __tablename__ = "import_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    mode: Mapped[str] = mapped_column(String(10), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), default=IMPORT_PENDING, server_default=IMPORT_PENDING, nullable=False
    )
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # {"users": {"read": 10, "created": 8, "updated": 2, ...}, ...}
    counts: Mapped[dict | None] = mapped_column(JSONPayload)
    # {"users": "sha256:..."} — a checksum of what V2 saw, comparable to V1's export.
    checksums: Mapped[dict | None] = mapped_column(JSONPayload)
    errors: Mapped[list | None] = mapped_column(JSONPayload)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))

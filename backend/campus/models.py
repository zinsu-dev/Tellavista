"""Campus points, map views, and university coverage waitlist."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.model_base import Base, TimestampMixin


class CampusInfo(Base, TimestampMixin):
    """A campus map point or a piece of university-specific information."""

    __tablename__ = "campus_info"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    university_id: Mapped[int] = mapped_column(
        ForeignKey("universities.id", ondelete="CASCADE"), nullable=False, index=True
    )
    kind: Mapped[str] = mapped_column(
        String(30), default="info", server_default="info", nullable=False
    )
    title: Mapped[str] = mapped_column(String(160), nullable=False)
    body: Mapped[str] = mapped_column(Text, default="", server_default="", nullable=False)
    # Coordinates are stored as micro-degrees (integer) for the same reason money
    # is integer: no floating point in persisted data.
    latitude_micro: Mapped[int | None] = mapped_column(Integer)
    longitude_micro: Mapped[int | None] = mapped_column(Integer)
    # Campus-map category key (faculty, library, hostel, ...). Null on rows written
    # before the multi-university map: those are categorised from kind and title.
    category: Mapped[str | None] = mapped_column(String(30))
    is_published: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default="true", nullable=False
    )


class CampusMap(Base, TimestampMixin):
    """One university's campus map view. Micro-degrees, like `CampusInfo`.

    Bounds are all four edges or none: with none, the map fits the university's
    located points.
    """

    __tablename__ = "campus_maps"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    university_id: Mapped[int] = mapped_column(
        ForeignKey("universities.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    center_lat_micro: Mapped[int] = mapped_column(Integer, nullable=False)
    center_lng_micro: Mapped[int] = mapped_column(Integer, nullable=False)
    zoom: Mapped[int] = mapped_column(Integer, default=16, server_default="16", nullable=False)
    south_micro: Mapped[int | None] = mapped_column(Integer)
    west_micro: Mapped[int | None] = mapped_column(Integer)
    north_micro: Mapped[int | None] = mapped_column(Integer)
    east_micro: Mapped[int | None] = mapped_column(Integer)
    updated_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class UniversityWaitlist(Base):
    """A student waiting for their university to be covered."""

    __tablename__ = "university_waitlist"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    university_name: Mapped[str] = mapped_column(String(200), nullable=False, index=True)
    email: Mapped[str | None] = mapped_column(String(255))
    note: Mapped[str | None] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )

    __table_args__ = (
        UniqueConstraint("user_id", "university_name", name="uq_waitlist_user_university"),
    )

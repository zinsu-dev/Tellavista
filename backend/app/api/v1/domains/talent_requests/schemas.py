"""Contracts for employer talent requests.

The public answer is deliberately tiny (`id`, `status`): the employer already
knows what they sent, and nothing about the queue or other requests leaks back.
"""
from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.api.v1.domains.ops.schemas import AuditLogOut

Headcount = Literal["1", "2-5", "6-15", "16+"]
Timeline = Literal["asap", "2_weeks", "1_month", "1_3_months", "exploring"]
Budget = Literal["lt_300", "300_600", "600_1200", "1200_2500", "gt_2500", "discuss"]
RequestStatus = Literal["new", "contacted", "qualified", "closed"]


class TalentRequestIn(BaseModel):
    company: str = Field(min_length=2, max_length=150)
    contact_name: str = Field(min_length=2, max_length=120)
    email: str = Field(min_length=3, max_length=255)
    phone: str | None = Field(default=None, max_length=40)
    role: str = Field(min_length=2, max_length=200)
    skills: str | None = Field(default=None, max_length=500)
    headcount: Headcount | None = None
    timeline: Timeline | None = None
    budget: Budget | None = None
    details: str = Field(min_length=10, max_length=4000)
    # Honeypot. Hidden from people on the form; anything here means a bot.
    website: str | None = Field(default=None, max_length=300)

    @field_validator("headcount", "timeline", "budget", "phone", "skills", mode="before")
    @classmethod
    def _empty_is_none(cls, value: object) -> object:
        # An unselected <select> posts "", which means "not given", not a bad value.
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("company", "contact_name", "role", "details", mode="after")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if len(value.strip()) < 2:
            raise ValueError("This field is required.")
        return value


class TalentRequestReceivedOut(BaseModel):
    id: int
    status: Literal["received"] = "received"


class TalentRequestOut(BaseModel):
    id: int
    company: str
    contact_name: str
    email: str
    phone: str | None = None
    role: str
    skills: str | None = None
    headcount: str | None = None
    timeline: str | None = None
    budget: str | None = None
    details: str
    status: str
    notes: str | None = None
    created_at: datetime
    updated_at: datetime


class TalentRequestCountsOut(BaseModel):
    new: int = 0
    contacted: int = 0
    qualified: int = 0
    closed: int = 0


class TalentRequestListOut(BaseModel):
    requests: list[TalentRequestOut]
    counts: TalentRequestCountsOut


class TalentRequestDetailOut(BaseModel):
    request: TalentRequestOut
    # The moves this request may make next, so the console offers only those.
    allowed_statuses: list[str]
    history: list[AuditLogOut]


class TalentRequestPatchIn(BaseModel):
    status: RequestStatus | None = None
    notes: str | None = Field(default=None, max_length=4000)

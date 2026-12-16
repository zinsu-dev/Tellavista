"""Response contracts for gigs.

The student shapes (`GigCardOut`, `GigDetailOut`, `GigListOut`, `GigMineOut`) are a
fixed contract the mobile app is built against: fields may be added, never
renamed or removed. Everything shown is plain text (provider HTML is stripped on
the way in) and every link is an absolute http(s) URL.
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class GigProviderRefOut(BaseModel):
    """Who lists the gig. The provider (or the organisation behind it) pays, not Nelavista."""

    slug: str
    name: str
    attribution_text: str | None = None


class GigCardOut(BaseModel):
    id: int
    slug: str
    title: str
    organization: str
    organization_logo_url: str | None = None
    summary: str | None = None
    category: str
    skills: list[str]
    pay_min: int | None = Field(
        default=None,
        description=(
            "Lowest stated pay in WHOLE currency units (e.g. naira, dollars) as the provider states it -- "
            "not minor units. Null when not stated. Display only: Nelavista does not pay gigs."
        ),
    )
    pay_max: int | None = Field(
        default=None, description="Highest stated pay in WHOLE currency units. Null when not stated."
    )
    currency: str | None = Field(default=None, description="ISO 4217 code such as NGN or USD.")
    pay_type: str = Field(
        description="fixed | hourly | daily | weekly | monthly | yearly | per_task | not_stated"
    )
    pay_text: str | None = Field(default=None, description="The provider's own pay wording, if any.")
    work_type: str | None = Field(
        default=None, description="project | freelance | contract | part_time | full_time | internship"
    )
    location_type: str = Field(description="remote | onsite | hybrid")
    location: str | None = None
    deadline: date | None = None
    posted_at: datetime | None = None
    status: Literal["open", "closed"]
    featured: bool
    saved: bool
    applied: bool
    provider: GigProviderRefOut
    # Additive conveniences (not part of the original contract; safe to ignore).
    availability: str = Field(
        description=(
            "open | closing_soon | unknown | closed | expired. 'unknown' means nobody has confirmed "
            "the listing is still open recently: check the provider's page before applying."
        )
    )
    availability_label: str
    pay_label: str = Field(description="Ready-to-show pay, e.g. '₦100,000–₦150,000' or 'Pay not stated'.")


class GigDetailOut(GigCardOut):
    description: str | None = None
    requirements: str | None = None
    eligibility: str | None = None
    application_url: str | None = None
    source_url: str | None = None
    last_verified_at: datetime | None = None


class GigListOut(BaseModel):
    gigs: list[GigCardOut]
    categories: list[str] = Field(description="Category keys that have at least one listed gig.")
    category_labels: dict[str, str] = Field(default_factory=dict, description="Key -> display label.")


class GigSavedOut(BaseModel):
    saved: bool


class GigAppliedOut(BaseModel):
    applied: bool


class GigMineOut(BaseModel):
    saved: list[GigCardOut]
    applied: list[GigCardOut]


# --- ops ---------------------------------------------------------------------


class GigStatsOut(BaseModel):
    views: int = 0
    apply_clicks: int = 0
    saved: int = 0
    applied: int = 0


class OpsGigOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    slug: str
    provider_id: int
    provider_slug: str
    provider_name: str
    source_gig_id: str | None = None
    origin: str
    title: str
    organization: str
    organization_logo_url: str | None = None
    summary: str | None = None
    description: str | None = None
    requirements: str | None = None
    eligibility: str | None = None
    category: str
    skills: list[str]
    pay_min: int | None = None
    pay_max: int | None = None
    currency: str | None = None
    pay_type: str
    pay_text: str | None = None
    pay_label: str
    work_type: str | None = None
    location_type: str
    location: str | None = None
    application_url: str | None = None
    source_url: str | None = None
    external_reference: str | None = None
    posted_at: datetime | None = None
    deadline: date | None = None
    source_status: str
    status_override: str | None = None
    availability: str
    availability_label: str
    last_verified_at: datetime | None = None
    last_synced_at: datetime | None = None
    closed_at: datetime | None = None
    duplicate_of_id: int | None = None
    locked_fields: list[str]
    is_published: bool
    featured: bool
    is_archived: bool
    removed_reason: str | None = None
    published_at: datetime | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    publish_problems: list[str]
    stats: GigStatsOut


class OpsGigListOut(BaseModel):
    gigs: list[OpsGigOut]
    total: int


class OpsGigActionOut(BaseModel):
    gig: OpsGigOut
    message: str


class GigAdapterOut(BaseModel):
    key: str
    label: str
    description: str
    min_interval_minutes: int
    syncable: bool


class GigProviderOut(BaseModel):
    id: int
    slug: str
    name: str
    kind: str
    adapter: str
    api_base_url: str | None = None
    auth_method: str
    auth_param: str | None = None
    # The NAME of the environment variable; the key itself is never returned.
    credentials_env: str | None = None
    credentials_present: bool
    config: dict[str, Any] | None = None
    website_url: str | None = None
    terms_url: str | None = None
    redistribution_basis: str | None = None
    redistribution_confirmed: bool
    attribution_text: str | None = None
    enabled: bool
    auto_publish: bool
    sync_frequency_minutes: int
    stale_after_hours: int
    last_sync_at: datetime | None = None
    last_success_at: datetime | None = None
    last_status: str | None = None
    last_error: str | None = None
    consecutive_failures: int
    syncable: bool
    problems: list[str]
    gig_count: int


class GigProviderListOut(BaseModel):
    providers: list[GigProviderOut]
    adapters: list[GigAdapterOut]


class GigSyncRunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    provider_id: int
    started_at: datetime | None = None
    finished_at: datetime | None = None
    status: str
    triggered_by: str | None = None
    fetched: int
    created: int
    updated: int
    closed: int
    skipped: int
    duplicates: int
    errors: int
    error: str | None = None
    notes: str | None = None


class GigSyncRunListOut(BaseModel):
    runs: list[GigSyncRunOut]

"""Gigs: the student feed and the ops tools for gigs and their providers.

Students browse gigs, save them, follow the official link to apply on the
provider's own page and record "I applied" for themselves. The provider -- or the
organisation behind it -- pays; Nelavista never handles a gig's money, which is
what keeps this separate from managed Work and its ledger.

Everything a student sees comes from Nelavista's database: no student request
calls a provider. Ops endpoints sit behind `gigs.read` / `gigs.write` and every
write records an audit row in the same transaction.

Path order matters: `/gigs/mine` is declared before `/gigs/{slug}`.
"""
from __future__ import annotations

import os
import re
from datetime import date, datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.api.v1.domains.gigs.schemas import (
    GigAdapterOut,
    GigAppliedOut,
    GigCardOut,
    GigDetailOut,
    GigListOut,
    GigMineOut,
    GigProviderListOut,
    GigProviderOut,
    GigProviderRefOut,
    GigSavedOut,
    GigStatsOut,
    GigSyncRunListOut,
    GigSyncRunOut,
    OpsGigActionOut,
    OpsGigListOut,
    OpsGigOut,
)
from app.core.authz import require_permission
from app.core.errors import ApiError
from app.core.time import utcnow
from app.db.session import get_db
from app.models.gigs import AUTH_METHODS, PROVIDER_KINDS, Gig, GigProvider, GigSyncRun
from app.models.identity import User
from app.seed.gig_providers import nelavista_provider
from app.services import audit
from app.services.gigs import core, sync
from app.services.gigs.adapters import ADAPTERS

router = APIRouter(tags=["gigs"])


# --- presenters --------------------------------------------------------------


def _provider_ref(provider: GigProvider) -> GigProviderRefOut:
    return GigProviderRefOut(
        slug=provider.slug, name=provider.name, attribution_text=provider.attribution_text
    )


def _card_fields(gig: Gig, saved: set[int], applied: set[int], now: datetime) -> dict[str, Any]:
    status = core.compute_status(gig, now)
    closed = status["key"] in ("CLOSED", "EXPIRED")
    return {
        "id": gig.id,
        "slug": gig.slug,
        "title": gig.title,
        "organization": gig.organization,
        "organization_logo_url": gig.organization_logo_url,
        "summary": gig.summary,
        "category": gig.category,
        "skills": gig.skill_list,
        "pay_min": gig.pay_min,
        "pay_max": gig.pay_max,
        "currency": gig.currency,
        "pay_type": gig.pay_type,
        "pay_text": gig.pay_text,
        "work_type": gig.work_type,
        "location_type": gig.location_type,
        "location": gig.location,
        "deadline": gig.deadline,
        "posted_at": gig.posted_at or gig.published_at,
        "status": "closed" if closed else "open",
        "featured": gig.featured,
        "saved": gig.id in saved,
        "applied": gig.id in applied,
        "provider": _provider_ref(gig.provider),
        "availability": status["key"].lower(),
        "availability_label": status["label"],
        "pay_label": core.format_pay(gig),
    }


def _cards(db: Session, user: User, gigs: list[Gig]) -> list[GigCardOut]:
    now = utcnow()
    saved = core.saved_gig_ids(db, user.id)
    applied = core.applied_gig_ids(db, user.id)
    return [GigCardOut(**_card_fields(g, saved, applied, now)) for g in gigs]


def _detail(db: Session, user: User, gig: Gig) -> GigDetailOut:
    fields = _card_fields(gig, core.saved_gig_ids(db, user.id), core.applied_gig_ids(db, user.id), utcnow())
    return GigDetailOut(
        **fields,
        description=gig.description,
        requirements=gig.requirements,
        eligibility=gig.eligibility,
        application_url=core.safe_external_url(gig.application_url),
        source_url=core.safe_external_url(gig.source_url),
        last_verified_at=gig.last_verified_at,
    )


# --- student -----------------------------------------------------------------


@router.get("/gigs", response_model=GigListOut)
def list_gigs(
    category: str | None = Query(default=None, max_length=40),
    q: str | None = Query(default=None, max_length=100),
    location_type: Literal["remote", "onsite", "hybrid"] | None = Query(default=None),
    paid: bool = Query(default=False, description="Only gigs that state their pay."),
    saved: bool = Query(default=False, description="Only gigs you saved."),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> GigListOut:
    """Listed gigs: published, not archived, not closed, not duplicates; featured
    first, then newest. Paid by the provider or the organisation behind it."""
    gigs, categories = core.list_feed(
        db, user, category=category or None, q=q, location_type=location_type, paid=paid, saved=saved
    )
    return GigListOut(
        gigs=_cards(db, user, gigs), categories=categories, category_labels=dict(core.CATEGORY_LABELS)
    )


@router.get("/gigs/mine", response_model=GigMineOut)
def my_gigs(user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> GigMineOut:
    """Saved and self-reported applied gigs, newest first. Closed gigs stay (it is
    your history); a gig ops removed from the listing does not."""
    saved, applied = core.my_gigs(db, user)
    return GigMineOut(saved=_cards(db, user, saved), applied=_cards(db, user, applied))


@router.get("/gigs/{slug}", response_model=GigDetailOut)
def gig_detail(
    slug: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)
) -> GigDetailOut:
    gig = core.visible_by_slug(db, slug)
    if core.record_view(db, gig, user):
        db.commit()
    return _detail(db, user, gig)


@router.post("/gigs/{slug}/save", response_model=GigSavedOut)
def save_gig(slug: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> GigSavedOut:
    """Idempotent: saving twice keeps one save."""
    gig = core.visible_by_slug(db, slug)
    core.set_saved(db, gig, user, True)
    db.commit()
    return GigSavedOut(saved=True)


@router.delete("/gigs/{slug}/save", response_model=GigSavedOut)
def unsave_gig(
    slug: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)
) -> GigSavedOut:
    """Idempotent: removing a save that is not there is not an error."""
    gig = core.visible_by_slug(db, slug)
    core.set_saved(db, gig, user, False)
    db.commit()
    return GigSavedOut(saved=False)


@router.post("/gigs/{slug}/applied", response_model=GigAppliedOut)
def mark_applied(
    slug: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)
) -> GigAppliedOut:
    """Record that you applied on the provider's page (self-reported). Idempotent;
    each call records an apply-out event."""
    gig = core.visible_by_slug(db, slug)
    core.set_applied(db, gig, user, True)
    db.commit()
    return GigAppliedOut(applied=True)


@router.delete("/gigs/{slug}/applied", response_model=GigAppliedOut)
def unmark_applied(
    slug: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)
) -> GigAppliedOut:
    """Undo a mistaken "I applied". Idempotent."""
    gig = core.visible_by_slug(db, slug)
    core.set_applied(db, gig, user, False)
    db.commit()
    return GigAppliedOut(applied=False)


# --- ops: gigs ---------------------------------------------------------------


class GigWriteIn(BaseModel):
    provider_id: int | None = Field(
        default=None, description="A manual or partner provider. Defaults to Nelavista."
    )
    title: str = Field(min_length=2, max_length=200)
    organization: str = Field(min_length=1, max_length=150)
    organization_logo_url: str | None = Field(default=None, max_length=500)
    summary: str | None = Field(default=None, max_length=300)
    description: str | None = Field(default=None, max_length=20000)
    requirements: str | None = Field(default=None, max_length=20000)
    eligibility: str | None = Field(default=None, max_length=5000)
    category: str = Field(default="other", max_length=40)
    skills: list[str] = Field(default_factory=list, max_length=30)
    pay_min: int | None = Field(default=None, ge=0)
    pay_max: int | None = Field(default=None, ge=0)
    currency: str | None = Field(default="NGN", max_length=10)
    pay_type: str = Field(default="not_stated", max_length=20)
    pay_text: str | None = Field(default=None, max_length=120)
    work_type: str | None = Field(default=None, max_length=20)
    location_type: str = Field(default="remote", max_length=20)
    location: str | None = Field(default=None, max_length=200)
    deadline: date | None = None
    application_url: str | None = Field(default=None, max_length=500)
    source_url: str | None = Field(default=None, max_length=500)
    external_reference: str | None = Field(default=None, max_length=200)
    featured: bool = False


class GigPatchIn(BaseModel):
    title: str | None = Field(default=None, min_length=2, max_length=200)
    organization: str | None = Field(default=None, min_length=1, max_length=150)
    organization_logo_url: str | None = Field(default=None, max_length=500)
    summary: str | None = Field(default=None, max_length=300)
    description: str | None = Field(default=None, max_length=20000)
    requirements: str | None = Field(default=None, max_length=20000)
    eligibility: str | None = Field(default=None, max_length=5000)
    category: str | None = Field(default=None, max_length=40)
    skills: list[str] | None = Field(default=None, max_length=30)
    pay_min: int | None = Field(default=None, ge=0)
    pay_max: int | None = Field(default=None, ge=0)
    currency: str | None = Field(default=None, max_length=10)
    pay_type: str | None = Field(default=None, max_length=20)
    pay_text: str | None = Field(default=None, max_length=120)
    work_type: str | None = Field(default=None, max_length=20)
    location_type: str | None = Field(default=None, max_length=20)
    location: str | None = Field(default=None, max_length=200)
    deadline: date | None = None
    application_url: str | None = Field(default=None, max_length=500)
    source_url: str | None = Field(default=None, max_length=500)
    external_reference: str | None = Field(default=None, max_length=200)
    featured: bool | None = None
    unlock_fields: bool = Field(default=False, description="Let the next sync overwrite ops edits again.")


class ArchiveIn(BaseModel):
    reason: str | None = Field(default=None, max_length=200)


class StatusOverrideIn(BaseModel):
    status: Literal["OPEN", "CLOSED", "UNKNOWN"] | None = Field(
        default=None, description="Null clears the override so the source decides again."
    )


def _ops_gig(gig: Gig, stats: dict[str, int] | None = None) -> OpsGigOut:
    status = core.compute_status(gig)
    return OpsGigOut(
        id=gig.id, slug=gig.slug, provider_id=gig.provider_id, provider_slug=gig.provider.slug,
        provider_name=gig.provider.name, source_gig_id=gig.source_gig_id, origin=gig.origin,
        title=gig.title, organization=gig.organization, organization_logo_url=gig.organization_logo_url,
        summary=gig.summary, description=gig.description, requirements=gig.requirements,
        eligibility=gig.eligibility, category=gig.category, skills=gig.skill_list, pay_min=gig.pay_min,
        pay_max=gig.pay_max, currency=gig.currency, pay_type=gig.pay_type, pay_text=gig.pay_text,
        pay_label=core.format_pay(gig), work_type=gig.work_type, location_type=gig.location_type,
        location=gig.location, application_url=gig.application_url, source_url=gig.source_url,
        external_reference=gig.external_reference, posted_at=gig.posted_at, deadline=gig.deadline,
        source_status=gig.source_status, status_override=gig.status_override,
        availability=status["key"].lower(), availability_label=status["label"],
        last_verified_at=gig.last_verified_at, last_synced_at=gig.last_synced_at, closed_at=gig.closed_at,
        duplicate_of_id=gig.duplicate_of_id, locked_fields=sorted(gig.locked), is_published=gig.is_published,
        featured=gig.featured, is_archived=gig.is_archived, removed_reason=gig.removed_reason,
        published_at=gig.published_at, created_at=gig.created_at, updated_at=gig.updated_at,
        publish_problems=core.publish_problems(gig) if not gig.is_published else [],
        stats=GigStatsOut(**(stats or {})),
    )


def _ops_gig_with_stats(db: Session, gig: Gig) -> OpsGigOut:
    return _ops_gig(gig, core.gig_stats(db, [gig.id]).get(gig.id))


def _gig(db: Session, gig_id: int) -> Gig:
    gig = db.get(Gig, gig_id)
    if gig is None:
        raise ApiError(404, "gig_not_found", "That gig does not exist.")
    return gig


def _audit(db: Session, actor: User, action: str, target_type: str, target_id: int,
           context: dict[str, Any] | None = None, reason: str | None = None) -> None:
    audit.record(
        db,
        action=action,
        actor_user_id=actor.id,
        actor_role_code=actor.role.code if actor.role else None,
        target_type=target_type,
        target_id=target_id,
        reason=reason,
        context=context,
    )


@router.get("/ops/gigs", response_model=OpsGigListOut)
def ops_list_gigs(
    state: Literal["all", "published", "draft", "archived", "duplicates"] = Query(default="all"),
    provider_id: int | None = Query(default=None),
    q: str | None = Query(default=None, max_length=100),
    limit: int = Query(default=200, ge=1, le=500),
    _staff: User = Depends(require_permission("gigs.read")),
    db: Session = Depends(get_db),
) -> OpsGigListOut:
    """Every gig, including drafts, archived ones and hidden duplicates."""
    stmt = select(Gig)
    if state == "published":
        stmt = stmt.where(Gig.is_published.is_(True), Gig.is_archived.is_(False))
    elif state == "draft":
        stmt = stmt.where(Gig.is_published.is_(False), Gig.is_archived.is_(False),
                          Gig.duplicate_of_id.is_(None))
    elif state == "archived":
        stmt = stmt.where(Gig.is_archived.is_(True))
    elif state == "duplicates":
        stmt = stmt.where(Gig.duplicate_of_id.is_not(None))
    if provider_id is not None:
        stmt = stmt.where(Gig.provider_id == provider_id)
    if q and q.strip():
        like = f"%{q.strip()}%"
        stmt = stmt.where(or_(Gig.title.ilike(like), Gig.organization.ilike(like)))
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    gigs = list(db.scalars(stmt.order_by(Gig.id.desc()).limit(limit)).unique().all())
    stats = core.gig_stats(db, [g.id for g in gigs])
    return OpsGigListOut(gigs=[_ops_gig(g, stats.get(g.id)) for g in gigs], total=int(total))


@router.post("/ops/gigs", status_code=201, response_model=OpsGigOut)
def ops_create_gig(
    payload: GigWriteIn,
    actor: User = Depends(require_permission("gigs.write")),
    db: Session = Depends(get_db),
) -> OpsGigOut:
    """Add a gig by hand (Nelavista or a partner such as Naijalancers). It starts as a
    draft; publishing is a separate step with its own checks."""
    if payload.provider_id is None:
        provider = nelavista_provider(db)
    else:
        provider = db.get(GigProvider, payload.provider_id)
        if provider is None:
            raise ApiError(404, "gig_provider_not_found", "That provider does not exist.")
    if provider.adapter != "manual":
        raise ApiError(
            409,
            "gig_provider_synced",
            "Gigs from a synced provider come from its feed. Pick a manual or partner provider.",
        )
    gig = Gig(provider_id=provider.id, origin=core.origin_for(provider), created_by=actor.id,
              is_published=False, is_archived=False, featured=False, source_status="UNKNOWN")
    gig.provider = provider
    data = payload.model_dump(exclude={"provider_id"})
    core.apply_fields(db, gig, data)
    db.add(gig)
    db.flush()
    _audit(db, actor, "gig.created", "gig", gig.id, {"provider": provider.slug, "origin": gig.origin})
    db.commit()
    return _ops_gig_with_stats(db, gig)


@router.get("/ops/gigs/{gig_id}", response_model=OpsGigOut)
def ops_get_gig(
    gig_id: int,
    _staff: User = Depends(require_permission("gigs.read")),
    db: Session = Depends(get_db),
) -> OpsGigOut:
    return _ops_gig_with_stats(db, _gig(db, gig_id))


@router.patch("/ops/gigs/{gig_id}", response_model=OpsGigOut)
def ops_update_gig(
    gig_id: int,
    payload: GigPatchIn,
    actor: User = Depends(require_permission("gigs.write")),
    db: Session = Depends(get_db),
) -> OpsGigOut:
    """Edit a gig. On a synced gig every changed field is locked, so the next sync
    does not undo the edit (`unlock_fields` releases them)."""
    gig = _gig(db, gig_id)
    data = payload.model_dump(exclude_unset=True)
    was_published = gig.is_published
    core.apply_fields(db, gig, data)
    _audit(db, actor, "gig.updated", "gig", gig.id,
           {"fields": sorted(k for k in data if k != "unlock_fields"),
            "unpublished": was_published and not gig.is_published})
    db.commit()
    return _ops_gig_with_stats(db, gig)


def _action(db: Session, actor: User, gig_id: int, action: str, value: str | None = None,
            reason: str | None = None) -> OpsGigActionOut:
    gig = _gig(db, gig_id)
    message = core.admin_action(gig, action, actor, value)
    _audit(db, actor, f"gig.{action}", "gig", gig.id, {"value": value} if value else None, reason)
    db.commit()
    return OpsGigActionOut(gig=_ops_gig_with_stats(db, gig), message=message)


@router.post("/ops/gigs/{gig_id}/publish", response_model=OpsGigActionOut)
def ops_publish_gig(
    gig_id: int,
    actor: User = Depends(require_permission("gigs.write")),
    db: Session = Depends(get_db),
) -> OpsGigActionOut:
    return _action(db, actor, gig_id, "publish")


@router.post("/ops/gigs/{gig_id}/unpublish", response_model=OpsGigActionOut)
def ops_unpublish_gig(
    gig_id: int,
    actor: User = Depends(require_permission("gigs.write")),
    db: Session = Depends(get_db),
) -> OpsGigActionOut:
    return _action(db, actor, gig_id, "unpublish")


@router.post("/ops/gigs/{gig_id}/verify", response_model=OpsGigActionOut)
def ops_verify_gig(
    gig_id: int,
    actor: User = Depends(require_permission("gigs.write")),
    db: Session = Depends(get_db),
) -> OpsGigActionOut:
    """Ops checked the official listing and it is accepting applications."""
    return _action(db, actor, gig_id, "verify")


@router.post("/ops/gigs/{gig_id}/status", response_model=OpsGigActionOut)
def ops_override_status(
    gig_id: int,
    payload: StatusOverrideIn,
    actor: User = Depends(require_permission("gigs.write")),
    db: Session = Depends(get_db),
) -> OpsGigActionOut:
    return _action(db, actor, gig_id, "override", payload.status)


@router.post("/ops/gigs/{gig_id}/archive", response_model=OpsGigActionOut)
def ops_archive_gig(
    gig_id: int,
    payload: ArchiveIn | None = None,
    actor: User = Depends(require_permission("gigs.write")),
    db: Session = Depends(get_db),
) -> OpsGigActionOut:
    reason = payload.reason if payload else None
    return _action(db, actor, gig_id, "archive", reason, reason=reason)


@router.post("/ops/gigs/{gig_id}/unarchive", response_model=OpsGigActionOut)
def ops_unarchive_gig(
    gig_id: int,
    actor: User = Depends(require_permission("gigs.write")),
    db: Session = Depends(get_db),
) -> OpsGigActionOut:
    return _action(db, actor, gig_id, "unarchive")


@router.post("/ops/gigs/{gig_id}/not-duplicate", response_model=OpsGigActionOut)
def ops_not_duplicate(
    gig_id: int,
    actor: User = Depends(require_permission("gigs.write")),
    db: Session = Depends(get_db),
) -> OpsGigActionOut:
    return _action(db, actor, gig_id, "not_duplicate")


# --- ops: providers ----------------------------------------------------------

_ENV_NAME = re.compile(r"^[A-Z][A-Z0-9_]{1,79}$")
_SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{1,58}[a-z0-9]$")


class GigProviderIn(BaseModel):
    slug: str = Field(min_length=3, max_length=60)
    name: str = Field(min_length=2, max_length=120)
    kind: str = Field(default="api", max_length=20)
    adapter: str = Field(default="manual", max_length=40)
    api_base_url: str | None = Field(default=None, max_length=500)
    auth_method: str = Field(default="none", max_length=20)
    auth_param: str | None = Field(default=None, max_length=60)
    credentials_env: str | None = Field(default=None, max_length=80)
    config: dict[str, Any] | None = None
    website_url: str | None = Field(default=None, max_length=500)
    terms_url: str | None = Field(default=None, max_length=500)
    redistribution_basis: str | None = Field(default=None, max_length=5000)
    redistribution_confirmed: bool = False
    attribution_text: str | None = Field(default=None, max_length=200)
    enabled: bool = False
    auto_publish: bool = False
    sync_frequency_minutes: int = Field(default=360, ge=0, le=7 * 24 * 60)
    stale_after_hours: int = Field(default=72, ge=1, le=90 * 24)


class GigProviderPatchIn(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=120)
    kind: str | None = Field(default=None, max_length=20)
    adapter: str | None = Field(default=None, max_length=40)
    api_base_url: str | None = Field(default=None, max_length=500)
    auth_method: str | None = Field(default=None, max_length=20)
    auth_param: str | None = Field(default=None, max_length=60)
    credentials_env: str | None = Field(default=None, max_length=80)
    config: dict[str, Any] | None = None
    website_url: str | None = Field(default=None, max_length=500)
    terms_url: str | None = Field(default=None, max_length=500)
    redistribution_basis: str | None = Field(default=None, max_length=5000)
    redistribution_confirmed: bool | None = None
    attribution_text: str | None = Field(default=None, max_length=200)
    enabled: bool | None = None
    auto_publish: bool | None = None
    sync_frequency_minutes: int | None = Field(default=None, ge=0, le=7 * 24 * 60)
    stale_after_hours: int | None = Field(default=None, ge=1, le=90 * 24)


def _apply_provider(provider: GigProvider, data: dict[str, Any]) -> None:
    problems: list[str] = []
    if "kind" in data and data["kind"] not in PROVIDER_KINDS:
        problems.append(f"Kind must be one of: {', '.join(PROVIDER_KINDS)}.")
    if "adapter" in data and data["adapter"] not in ADAPTERS:
        problems.append(f"Adapter must be one of: {', '.join(ADAPTERS)}.")
    if "auth_method" in data and data["auth_method"] not in AUTH_METHODS:
        problems.append(f"Auth method must be one of: {', '.join(AUTH_METHODS)}.")
    if data.get("credentials_env") and not _ENV_NAME.match(data["credentials_env"]):
        problems.append("Credentials env must be an environment variable NAME (A-Z, 0-9, _), never the key.")
    for field in ("api_base_url", "website_url", "terms_url"):
        if field in data and data[field]:
            if not core.safe_external_url(data[field]):
                problems.append(f"{field.replace('_', ' ').capitalize()} must be a full http(s) link.")
    if problems:
        raise ApiError(422, "gig_provider_invalid", " ".join(problems), {"problems": problems})
    for key, value in data.items():
        if key in ("name", "attribution_text"):
            value = core.clean_line(value, 200 if key == "attribution_text" else 120)
        elif key in ("api_base_url", "website_url", "terms_url"):
            value = core.safe_external_url(value) if value else None
        elif key == "redistribution_basis":
            value = core.html_to_text(value, 5000)
        elif key in ("auth_param", "credentials_env"):
            value = (value or "").strip() or None
        setattr(provider, key, value)
    if not provider.name:
        raise ApiError(422, "gig_provider_invalid", "Add the provider's name.")
    # Terms-driven floor: a syncable provider is never polled faster than its adapter allows.
    if sync.is_syncable(provider):
        provider.sync_frequency_minutes = max(provider.sync_frequency_minutes or 0,
                                              sync.interval_floor(provider.adapter))
    if provider.enabled:
        problems = sync.provider_problems(provider)
        if problems:
            raise ApiError(409, "gig_provider_not_ready", "Not enabled: " + " ".join(problems),
                           {"problems": problems})


def _provider_out(db: Session, provider: GigProvider) -> GigProviderOut:
    gig_count = db.scalar(select(func.count(Gig.id)).where(Gig.provider_id == provider.id)) or 0
    env = (provider.credentials_env or "").strip()
    return GigProviderOut(
        id=provider.id, slug=provider.slug, name=provider.name, kind=provider.kind, adapter=provider.adapter,
        api_base_url=provider.api_base_url, auth_method=provider.auth_method, auth_param=provider.auth_param,
        credentials_env=provider.credentials_env, credentials_present=bool(env and os.environ.get(env)),
        config=provider.config, website_url=provider.website_url, terms_url=provider.terms_url,
        redistribution_basis=provider.redistribution_basis,
        redistribution_confirmed=provider.redistribution_confirmed,
        attribution_text=provider.attribution_text,
        enabled=provider.enabled, auto_publish=provider.auto_publish,
        sync_frequency_minutes=provider.sync_frequency_minutes, stale_after_hours=provider.stale_after_hours,
        last_sync_at=provider.last_sync_at, last_success_at=provider.last_success_at,
        last_status=provider.last_status, last_error=provider.last_error,
        consecutive_failures=provider.consecutive_failures, syncable=sync.is_syncable(provider),
        problems=sync.provider_problems(provider), gig_count=int(gig_count),
    )


def _provider(db: Session, provider_id: int) -> GigProvider:
    provider = db.get(GigProvider, provider_id)
    if provider is None:
        raise ApiError(404, "gig_provider_not_found", "That provider does not exist.")
    return provider


@router.get("/ops/gig-providers", response_model=GigProviderListOut)
def ops_list_providers(
    _staff: User = Depends(require_permission("gigs.read")),
    db: Session = Depends(get_db),
) -> GigProviderListOut:
    providers = db.scalars(select(GigProvider).order_by(GigProvider.id)).all()
    adapters = [
        GigAdapterOut(key=cls.key, label=cls.label, description=cls.description,
                      min_interval_minutes=cls.min_interval_minutes, syncable=cls.syncable)
        for cls in ADAPTERS.values()
    ]
    return GigProviderListOut(providers=[_provider_out(db, p) for p in providers], adapters=adapters)


@router.post("/ops/gig-providers", status_code=201, response_model=GigProviderOut)
def ops_create_provider(
    payload: GigProviderIn,
    actor: User = Depends(require_permission("gigs.write")),
    db: Session = Depends(get_db),
) -> GigProviderOut:
    slug = payload.slug.strip().lower()
    if not _SLUG.match(slug):
        raise ApiError(422, "gig_provider_invalid", "Slug: lower-case letters, digits and hyphens.")
    if db.scalar(select(GigProvider.id).where(GigProvider.slug == slug)) is not None:
        raise ApiError(409, "gig_provider_exists", "A provider with that slug already exists.")
    provider = GigProvider(slug=slug, consecutive_failures=0)
    _apply_provider(provider, payload.model_dump(exclude={"slug"}))
    db.add(provider)
    db.flush()
    _audit(db, actor, "gig_provider.created", "gig_provider", provider.id,
           {"slug": provider.slug, "adapter": provider.adapter, "enabled": provider.enabled})
    db.commit()
    return _provider_out(db, provider)


@router.patch("/ops/gig-providers/{provider_id}", response_model=GigProviderOut)
def ops_update_provider(
    provider_id: int,
    payload: GigProviderPatchIn,
    actor: User = Depends(require_permission("gigs.write")),
    db: Session = Depends(get_db),
) -> GigProviderOut:
    """Edit a provider. Enabling a synced provider requires the terms basis, the
    terms URL, the attribution and an explicit confirmation."""
    provider = _provider(db, provider_id)
    data = payload.model_dump(exclude_unset=True)
    _apply_provider(provider, data)
    _audit(db, actor, "gig_provider.updated", "gig_provider", provider.id,
           {"fields": sorted(data), "enabled": provider.enabled})
    db.commit()
    return _provider_out(db, provider)


@router.post("/ops/gig-providers/{provider_id}/sync", response_model=GigSyncRunOut)
def ops_sync_provider(
    provider_id: int,
    actor: User = Depends(require_permission("gigs.write")),
    db: Session = Depends(get_db),
) -> GigSyncRun:
    """Sync one provider now, ignoring its schedule (not its terms or enablement).
    The run is recorded either way; a provider failure is a failed run, not a 500."""
    provider = _provider(db, provider_id)
    if not sync.is_syncable(provider):
        raise ApiError(
            409, "gig_provider_not_syncable", "This provider is manual: ops adds its gigs by hand."
        )
    _audit(db, actor, "gig_provider.sync_requested", "gig_provider", provider.id, {"slug": provider.slug})
    db.flush()
    run = sync.sync_provider(db, provider, triggered_by=f"ops:{actor.id}")
    assert run is not None
    return run


@router.get("/ops/gig-sync-runs", response_model=GigSyncRunListOut)
def ops_list_sync_runs(
    provider_id: int | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    _staff: User = Depends(require_permission("gigs.read")),
    db: Session = Depends(get_db),
) -> GigSyncRunListOut:
    stmt = select(GigSyncRun).order_by(GigSyncRun.id.desc()).limit(limit)
    if provider_id is not None:
        stmt = stmt.where(GigSyncRun.provider_id == provider_id)
    return GigSyncRunListOut(runs=[GigSyncRunOut.model_validate(r) for r in db.scalars(stmt).all()])


__all__ = ["router"]

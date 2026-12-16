"""Synchronising external gig providers.

For each enabled provider that is due: fetch, normalise, create new gigs, update
existing ones, detect closed ones, record the run. Rules:

* A failed fetch changes no gig. The error is recorded on the provider and the run
  and the provider backs off. Gigs it can no longer confirm age into "Availability
  unknown" on their own (core.compute_status), so nothing is falsely shown open.
* A provider that suddenly returns zero gigs is suspect: nothing is closed.
* Absence from a fetch closes a gig only when the adapter says its feed is
  complete. Otherwise get_status() decides, and UNKNOWN never closes anything.
* Fields ops edited (Gig.locked_fields) are never overwritten by a sync.

Runs from two places: the worker job `gig_sync` (enqueued by the scheduler only
when GIG_SYNC_ENABLED is on) and the ops "Sync now" endpoint for one provider.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.time import as_utc, utcnow
from app.models.gigs import (
    ORIGIN_EXTERNAL,
    SOURCE_CLOSED,
    SOURCE_OPEN,
    SOURCE_UNKNOWN,
    Gig,
    GigProvider,
    GigSyncRun,
)
from app.services.gigs import core
from app.services.gigs.adapters import (
    ADAPTERS,
    NormalizedGig,
    ProviderAdapter,
    ProviderError,
    get_adapter,
    trim_raw,
)

logger = logging.getLogger(__name__)

MAX_BACKOFF_MINUTES = 24 * 60
SYNC_FIELDS: tuple[str, ...] = (
    "title", "organization", "organization_logo_url", "summary", "description", "requirements",
    "eligibility", "category", "skills", "pay_min", "pay_max", "currency", "pay_type", "pay_text",
    "work_type", "location_type", "location", "application_url", "source_url", "posted_at", "deadline",
    "external_reference",
)


# ---------------------------------------------------------------- providers


def provider_problems(provider: GigProvider) -> list[str]:
    """Why this provider cannot be enabled (empty = it can)."""
    problems = []
    if provider.adapter not in ADAPTERS:
        problems.append("Pick an adapter.")
    if provider.adapter != "manual":
        if not provider.redistribution_confirmed:
            problems.append("Confirm that the provider's terms permit showing their listings in Nelavista.")
        if not (provider.redistribution_basis or "").strip():
            problems.append("Record the terms basis (what the terms say and where).")
        if not provider.terms_url:
            problems.append("Add the terms / API documentation URL.")
        if not provider.api_base_url and provider.adapter != "jobicy":
            problems.append("Add the API / feed URL.")
        if not provider.attribution_text:
            problems.append('Add the attribution students will see (e.g. "Jobicy").')
    return problems


def interval_floor(adapter: str) -> int:
    cls = ADAPTERS.get(adapter)
    return cls.min_interval_minutes if cls else 60


def effective_interval(provider: GigProvider) -> timedelta:
    minutes = max(provider.sync_frequency_minutes or 0, interval_floor(provider.adapter))
    if provider.consecutive_failures:
        minutes = min(minutes * (2 ** min(provider.consecutive_failures - 1, 6)), MAX_BACKOFF_MINUTES)
    return timedelta(minutes=minutes)


def is_syncable(provider: GigProvider) -> bool:
    cls = ADAPTERS.get(provider.adapter)
    return bool(cls and cls.syncable)


def is_due(provider: GigProvider, now: datetime | None = None) -> bool:
    now = now or utcnow()
    if not provider.enabled or not provider.redistribution_confirmed or not is_syncable(provider):
        return False
    last = as_utc(provider.last_sync_at)
    return last is None or now - last >= effective_interval(provider)


# ---------------------------------------------------------------- upsert & dedupe


def find_duplicate(db: Session, gig: Gig) -> Gig | None:
    """Another live gig that is the same job: same title + organisation, or the same
    application URL. The first one seen stays; later copies hide behind it."""
    base = select(Gig).where(Gig.is_archived.is_(False), Gig.duplicate_of_id.is_(None))
    if gig.id:
        base = base.where(Gig.id != gig.id)
    if gig.dedupe_key:
        hit = db.scalar(base.where(Gig.dedupe_key == gig.dedupe_key).order_by(Gig.id).limit(1))
        if hit is not None:
            return hit
    canon = core.canonical_url(gig.application_url)
    if canon:
        host = canon.split("/")[2] if "//" in canon else ""
        if host:
            for cand in db.scalars(base.where(Gig.application_url.ilike(f"%{host}%")).limit(200)).all():
                if core.canonical_url(cand.application_url) == canon:
                    return cand
    return None


def _apply_source_status(gig: Gig, status: str, now: datetime) -> None:
    status = status if status in (SOURCE_OPEN, SOURCE_CLOSED, SOURCE_UNKNOWN) else SOURCE_UNKNOWN
    gig.source_status = status
    if status == SOURCE_OPEN:
        gig.last_verified_at = now
        gig.closed_at = None
    elif status == SOURCE_CLOSED:
        gig.closed_at = gig.closed_at or now


def upsert_gig(db: Session, provider: GigProvider, ng: NormalizedGig, now: datetime) -> str:
    """Create or update one gig. Returns 'created', 'updated' or 'duplicate'."""
    gig = db.scalar(select(Gig).where(Gig.provider_id == provider.id, Gig.source_gig_id == ng.source_gig_id))
    fields = ng.as_fields()
    fields["category"] = fields["category"] if fields.get("category") in core.CATEGORY_KEYS else "other"
    fields["pay_type"] = fields["pay_type"] if fields.get("pay_type") in core.PAY_TYPES else "not_stated"
    if fields.get("location_type") not in core.LOCATION_TYPES:
        fields["location_type"] = "remote"
    created = gig is None
    if gig is None:
        gig = Gig(provider_id=provider.id, source_gig_id=ng.source_gig_id, origin=ORIGIN_EXTERNAL,
                  is_published=False, featured=False, is_archived=False, source_status=SOURCE_UNKNOWN)
        locked: set[str] = set()
    else:
        locked = gig.locked
    for name in SYNC_FIELDS:
        if name in fields and name not in locked:
            setattr(gig, name, fields[name])
    if ng.raw is not None:
        gig.raw = trim_raw(ng.raw)
    gig.last_seen_at = now
    gig.last_synced_at = now
    _apply_source_status(gig, ng.status, now)
    gig.dedupe_key = core.dedupe_key_for(gig.title, gig.organization)

    result = "created" if created else "updated"
    if created:
        gig.slug = core.unique_slug(db, core.slugify(f"{gig.title} {gig.organization}"))
        db.add(gig)
        db.flush()
        db.refresh(gig)
    if "duplicate_of_id" not in locked and (created or gig.duplicate_of_id is None):
        dup = find_duplicate(db, gig)
        if dup is not None and dup.id < gig.id:
            gig.duplicate_of_id = dup.id
            gig.is_published = False
            result = "duplicate"
    if created and result == "created" and provider.auto_publish and not core.publish_problems(gig, now):
        gig.is_published = True
        gig.published_at = now
    return result


# ---------------------------------------------------------------- one provider


def sync_provider(
    db: Session,
    provider: GigProvider,
    *,
    triggered_by: str = "schedule",
    now: datetime | None = None,
    http: Any = None,
) -> GigSyncRun | None:
    """Synchronise one provider and commit. Returns the run, or None when the
    provider is not syncable (manual). Never raises for provider-side problems."""
    now = now or utcnow()
    if not is_syncable(provider):
        return None
    run = GigSyncRun(provider_id=provider.id, started_at=now, status="running",
                     triggered_by=(triggered_by or "")[:60],
                     fetched=0, created=0, updated=0, closed=0, skipped=0, duplicates=0, errors=0)
    db.add(run)
    if not provider.enabled or not provider.redistribution_confirmed:
        run.status = "failed"
        run.error = "Provider is disabled or its redistribution terms are not confirmed."
        run.finished_at = utcnow()
        db.commit()
        return run
    db.flush()

    adapter: ProviderAdapter
    try:
        adapter = get_adapter(provider, http=http)
        raws = adapter.fetch_gigs()
    except Exception as exc:  # noqa: BLE001 - keep all data, record the failure
        msg = str(exc) if isinstance(exc, ProviderError) else f"{exc.__class__.__name__}: {exc}"
        logger.warning("Gig sync failed for %s: %s", provider.slug, msg)
        run.status = "failed"
        run.error = msg[:2000]
        run.finished_at = utcnow()
        provider.last_sync_at = now
        provider.last_status = "failed"
        provider.last_error = msg[:2000]
        provider.consecutive_failures = (provider.consecutive_failures or 0) + 1
        db.commit()
        return run

    run.fetched = len(raws)
    seen: set[str] = set()
    notes: list[str] = []
    for raw in raws:
        try:
            ng = adapter.normalize_gig(raw)
        except Exception:  # noqa: BLE001 - one bad item must not stop the rest
            logger.exception("normalize_gig failed for %s", provider.slug)
            run.errors += 1
            continue
        if ng is None or not ng.source_gig_id:
            run.skipped += 1
            continue
        if ng.source_gig_id in seen:
            run.duplicates += 1
            continue
        seen.add(ng.source_gig_id)
        try:
            with db.begin_nested():
                result = upsert_gig(db, provider, ng, now)
        except Exception:  # noqa: BLE001
            logger.exception("upsert failed for %s/%s", provider.slug, ng.source_gig_id)
            run.errors += 1
            continue
        if result == "created":
            run.created += 1
        elif result == "updated":
            run.updated += 1
        else:
            run.created += 1
            run.duplicates += 1

    # Gigs this provider had that were not in this fetch.
    missing_stmt = select(Gig).where(
        Gig.provider_id == provider.id, Gig.is_archived.is_(False), Gig.source_status != SOURCE_CLOSED
    )
    if seen:
        missing_stmt = missing_stmt.where(Gig.source_gig_id.not_in(sorted(seen)))
    missing = list(db.scalars(missing_stmt).all())
    if missing and not raws:
        notes.append(f"Provider returned no gigs. Kept {len(missing)} existing gig(s) unchanged.")
    elif missing and adapter.absence_means_closed:
        for gig in missing:
            _apply_source_status(gig, SOURCE_CLOSED, now)
            gig.last_synced_at = now
            run.closed += 1
    elif missing:
        try:
            statuses = adapter.get_status([g.source_gig_id or "" for g in missing])
        except Exception as exc:  # noqa: BLE001
            statuses = {}
            notes.append(f"Status check failed: {exc.__class__.__name__}")
        for gig in missing:
            st = statuses.get(gig.source_gig_id or "", SOURCE_UNKNOWN)
            gig.last_synced_at = now
            if st == SOURCE_CLOSED:
                _apply_source_status(gig, SOURCE_CLOSED, now)
                run.closed += 1
            elif st == SOURCE_OPEN:
                _apply_source_status(gig, SOURCE_OPEN, now)
            # UNKNOWN: leave it. It ages into "Availability unknown" by itself.

    run.status = "partial" if run.errors else "success"
    run.notes = " ".join(notes)[:2000] or None
    run.finished_at = utcnow()
    provider.last_sync_at = now
    provider.last_success_at = now
    provider.last_status = run.status
    provider.last_error = None if not run.errors else f"{run.errors} item(s) failed to import."
    provider.consecutive_failures = 0
    db.commit()
    logger.info(
        "Gig sync %s: fetched=%s created=%s updated=%s closed=%s skipped=%s dup=%s errors=%s",
        provider.slug, run.fetched, run.created, run.updated, run.closed, run.skipped, run.duplicates,
        run.errors,
    )
    return run


def sync_due_providers(
    db: Session,
    *,
    now: datetime | None = None,
    triggered_by: str = "schedule",
    http: Any = None,
    force: bool = False,
) -> list[GigSyncRun]:
    """Sync every provider that is due. One provider failing never stops the others."""
    now = now or utcnow()
    runs: list[GigSyncRun] = []
    for provider in db.scalars(select(GigProvider).order_by(GigProvider.id)).all():
        ready = force and provider.enabled and provider.redistribution_confirmed and is_syncable(provider)
        if not ready and not is_due(provider, now):
            continue
        try:
            run = sync_provider(db, provider, triggered_by=triggered_by, now=now, http=http)
            if run is not None:
                runs.append(run)
        except Exception:  # noqa: BLE001
            logger.exception("Unexpected error syncing provider %s", provider.slug)
            db.rollback()
    return runs

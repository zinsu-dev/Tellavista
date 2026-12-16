"""Discover rules: taxonomy, deadline status, visibility, search, per-student state,
reports, and the ops create/edit/verify/publish guards.

Routes stay thin; every rule lives here so the student feed, the detail page, "mine",
the archive, the ops console and the seed cannot disagree. Ported from V1's
`student_opportunity_service.py` (final state).

The listings are third-party programmes. Nelavista is not a partner of these
organisations unless `StudentOpportunity.is_partner` says so (set by ops for a real,
signed partnership). Nothing here claims an application was submitted or accepted:
"I applied" is the student's own record.
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from datetime import UTC, date, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.errors import ApiError
from app.core.time import as_utc, utcnow
from app.models.discover import (
    REPORT_REASONS,
    VERIFICATION_REJECTED,
    VERIFICATION_UNVERIFIED,
    VERIFICATION_VERIFIED,
    StudentOpportunity,
    StudentOpportunityApplication,
    StudentOpportunityReport,
    StudentOpportunitySave,
)
from app.models.identity import User
from app.services import audit

# ---------------------------------------------------------------- taxonomy

CATEGORIES: tuple[str, ...] = (
    "scholarship",
    "fellowship",
    "competition",
    "hackathon",
    "internship",
    "campus_ambassador",
    "bootcamp",
    "training",
    "leadership",
    "entrepreneurship",
    "volunteering",
    "exchange",
    "grant",
    "challenge",
    "other",
)
DISCIPLINES: tuple[str, ...] = (
    "all",
    "computer_science",
    "engineering",
    "mathematics",
    "statistics",
    "accounting",
    "finance",
    "economics",
    "business",
    "marketing",
    "social_sciences",
    "sciences",
    "health",
    "law",
    "arts_humanities",
    "education",
    "agriculture",
)
LEVELS: tuple[str, ...] = (
    "100",
    "200",
    "300",
    "400",
    "500",
    "final_year",
    "postgraduate",
    "graduate",
)
LOCATION_SCOPES: tuple[str, ...] = ("nigeria", "africa", "global", "local")
DELIVERY_FORMATS: tuple[str, ...] = ("online", "in_person", "hybrid")

STATUS_UPCOMING = "upcoming"
STATUS_OPEN = "open"
STATUS_CLOSING_SOON = "closing_soon"
STATUS_CLOSED = "closed"

CLOSING_SOON_DAYS = 7
RECHECK_AFTER_DAYS = 14

OPS_ACTIONS: tuple[str, ...] = (
    "verify",
    "mark_checked",
    "unverify",
    "reject",
    "publish",
    "unpublish",
    "close",
    "reopen",
    "feature",
    "unfeature",
    "archive",
    "unarchive",
)

# Nigeria is UTC+1 all year (no DST). The deadline day itself still counts as open.
WAT = timedelta(hours=1)

_TEXT_FIELDS: dict[str, int | None] = {
    "summary": 300,
    "eligible_summary": 150,
    "description": None,
    "eligibility": None,
    "benefits": None,
    "requirements": None,
    "application_steps": None,
    "verification_notes": None,
    "location": 150,
    "deadline_note": 200,
    "partner_note": 300,
}
_URL_FIELDS: tuple[str, ...] = ("application_url", "official_website", "source_url")


# ---------------------------------------------------------------- dates & status


def today_wat() -> date:
    return (datetime.now(UTC) + WAT).date()


def compute_status(opp: StudentOpportunity, today: date | None = None) -> str:
    """upcoming | open | closing_soon | closed, purely from dates plus the manual close
    and archive, so a programme can never keep showing as open after its deadline."""
    today = today or today_wat()
    if opp.manually_closed or opp.is_archived:
        return STATUS_CLOSED
    if opp.opens_at and today < opp.opens_at:
        return STATUS_UPCOMING
    if opp.deadline:
        days_left = (opp.deadline - today).days
        if days_left < 0:
            return STATUS_CLOSED
        if days_left <= CLOSING_SOON_DAYS:
            return STATUS_CLOSING_SOON
    return STATUS_OPEN


def public_status(opp: StudentOpportunity, today: date | None = None) -> str:
    """The student contract only knows open | closing_soon | closed. An upcoming
    listing never reaches the feed, but its detail page still reads as open."""
    status = compute_status(opp, today)
    return STATUS_OPEN if status == STATUS_UPCOMING else status


def is_active(opp: StudentOpportunity, today: date | None = None) -> bool:
    return compute_status(opp, today) in (STATUS_OPEN, STATUS_CLOSING_SOON)


def needs_recheck(opp: StudentOpportunity, now: datetime | None = None) -> bool:
    checked = as_utc(opp.last_checked_at)
    if checked is None:
        return True
    return (now or utcnow()) - checked > timedelta(days=RECHECK_AFTER_DAYS)


# ---------------------------------------------------------------- links


def safe_external_url(raw: str | None) -> str | None:
    """A full http(s) link with a host, or None. Anything else (javascript:, data:,
    ftp:, relative paths, whitespace tricks) is refused rather than stored."""
    value = (raw or "").strip()
    if not value or len(value) > 500:
        return None
    if any(ch.isspace() or ord(ch) < 32 for ch in value):
        return None
    try:
        parts = urlsplit(value)
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https") or not parts.netloc:
        return None
    if parts.username or parts.password:
        return None
    return value


# ---------------------------------------------------------------- visibility


def visible_stmt():
    """What students may ever see: published, verified, not archived."""
    return select(StudentOpportunity).where(
        StudentOpportunity.is_published.is_(True),
        StudentOpportunity.is_archived.is_(False),
        StudentOpportunity.verification_status == VERIFICATION_VERIFIED,
    )


def can_view(opp: StudentOpportunity) -> bool:
    return bool(opp.is_published and not opp.is_archived and opp.is_verified)


def get_visible(db: Session, slug: str) -> StudentOpportunity:
    opp = db.scalar(visible_stmt().where(StudentOpportunity.slug == slug))
    if opp is None:
        raise ApiError(404, "discover_not_found", "That opportunity is not available.")
    return opp


# ---------------------------------------------------------------- search & sort


def _haystack(opp: StudentOpportunity) -> str:
    parts: list[str | None] = [
        opp.title,
        opp.organization,
        opp.summary,
        opp.description,
        opp.eligibility,
        opp.benefits,
        opp.eligible_summary,
        opp.location,
        opp.location_scope,
    ]
    parts += opp.categories
    parts += list(opp.disciplines or [])
    parts += list(opp.tags or [])
    return " ".join(p for p in parts if p).lower().replace("_", " ")


def matches_search(opp: StudentOpportunity, q: str | None) -> bool:
    terms = [t for t in re.split(r"\s+", (q or "").lower().strip()) if t]
    if not terms:
        return True
    hay = _haystack(opp)
    # "scholarships" still finds "scholarship".
    return all(t in hay or (t.endswith("s") and t[:-1] in hay) for t in terms)


def _sort_key(opp: StudentOpportunity) -> tuple:
    """Featured first, then the nearest deadline; open-ended listings last."""
    return (not opp.featured, opp.deadline or date.max, opp.title.lower())


def _categories_present(rows: Iterable[StudentOpportunity]) -> list[str]:
    present: set[str] = set()
    for row in rows:
        present.update(row.categories)
    return [c for c in CATEGORIES if c in present]


# ---------------------------------------------------------------- per-student state


def user_state(
    db: Session, user: User, ids: Iterable[int] | None = None
) -> tuple[set[int], set[int]]:
    """(saved ids, applied ids) for one student, optionally limited to `ids`."""
    saves = select(StudentOpportunitySave.opportunity_id).where(
        StudentOpportunitySave.user_id == user.id
    )
    applied = select(StudentOpportunityApplication.opportunity_id).where(
        StudentOpportunityApplication.user_id == user.id
    )
    if ids is not None:
        wanted = list(ids)
        if not wanted:
            return set(), set()
        saves = saves.where(StudentOpportunitySave.opportunity_id.in_(wanted))
        applied = applied.where(StudentOpportunityApplication.opportunity_id.in_(wanted))
    return set(db.scalars(saves).all()), set(db.scalars(applied).all())


def list_discover(
    db: Session,
    user: User,
    *,
    category: str | None = None,
    q: str | None = None,
    status: str | None = None,
    verified: bool | None = None,
    saved: bool | None = None,
    today: date | None = None,
) -> tuple[list[StudentOpportunity], list[str]]:
    """The live feed: visible and open or closing soon. Returns (rows, categories),
    where categories are the ones present in the unfiltered feed, in taxonomy order,
    so a filter chip never leads to an empty list."""
    today = today or today_wat()
    active = [o for o in db.scalars(visible_stmt()).all() if is_active(o, today)]
    categories = _categories_present(active)
    rows = active
    if category:
        rows = [o for o in rows if category in o.categories]
    if status in (STATUS_OPEN, STATUS_CLOSING_SOON):
        rows = [o for o in rows if compute_status(o, today) == status]
    if verified:
        rows = [o for o in rows if o.is_verified]
    if saved:
        saved_ids, _ = user_state(db, user, [o.id for o in rows])
        rows = [o for o in rows if o.id in saved_ids]
    if q:
        rows = [o for o in rows if matches_search(o, q)]
    rows.sort(key=_sort_key)
    return rows, categories


def list_archive(
    db: Session,
    *,
    category: str | None = None,
    q: str | None = None,
    today: date | None = None,
) -> tuple[list[StudentOpportunity], list[str]]:
    """Closed listings that are still published: past deadlines and manual closes.
    Newest deadline first, since the archive is read as "what did I miss lately"."""
    today = today or today_wat()
    closed = [
        o for o in db.scalars(visible_stmt()).all() if compute_status(o, today) == STATUS_CLOSED
    ]
    categories = _categories_present(closed)
    rows = closed
    if category:
        rows = [o for o in rows if category in o.categories]
    if q:
        rows = [o for o in rows if matches_search(o, q)]
    rows.sort(key=lambda o: (o.deadline or date.min, o.title.lower()), reverse=True)
    return rows, categories


def set_saved(db: Session, user: User, opp: StudentOpportunity, saved: bool) -> bool:
    existing = db.scalar(
        select(StudentOpportunitySave).where(
            StudentOpportunitySave.user_id == user.id,
            StudentOpportunitySave.opportunity_id == opp.id,
        )
    )
    if saved and existing is None:
        db.add(StudentOpportunitySave(user_id=user.id, opportunity_id=opp.id))
        db.flush()
    elif not saved and existing is not None:
        db.delete(existing)
        db.flush()
    return saved


def mark_applied(db: Session, user: User, opp: StudentOpportunity) -> bool:
    existing = db.scalar(
        select(StudentOpportunityApplication).where(
            StudentOpportunityApplication.user_id == user.id,
            StudentOpportunityApplication.opportunity_id == opp.id,
        )
    )
    if existing is None:
        db.add(
            StudentOpportunityApplication(
                user_id=user.id, opportunity_id=opp.id, source="self_reported"
            )
        )
        db.flush()
    return True


def mine(db: Session, user: User) -> tuple[list[StudentOpportunity], list[StudentOpportunity]]:
    """(saved, applied), newest first. Both keep showing an item after it closes
    (it is the student's own history) but never one ops has unpublished."""
    saves = db.scalars(
        select(StudentOpportunitySave)
        .where(StudentOpportunitySave.user_id == user.id)
        .order_by(StudentOpportunitySave.created_at.desc(), StudentOpportunitySave.id.desc())
    ).all()
    applications = db.scalars(
        select(StudentOpportunityApplication)
        .where(StudentOpportunityApplication.user_id == user.id)
        .order_by(
            StudentOpportunityApplication.applied_at.desc(),
            StudentOpportunityApplication.id.desc(),
        )
    ).all()
    saved = [s.opportunity for s in saves if can_view(s.opportunity)]
    applied = [a.opportunity for a in applications if can_view(a.opportunity)]
    return saved, applied


def create_report(
    db: Session, user: User, opp: StudentOpportunity, *, reason: str, details: str | None
) -> StudentOpportunityReport:
    if reason not in REPORT_REASONS:
        raise ApiError(422, "discover_report_reason", "Pick a reason for the report.")
    row = StudentOpportunityReport(
        opportunity_id=opp.id,
        user_id=user.id,
        reason=reason,
        details=_clean(details, 1000),
    )
    db.add(row)
    db.flush()
    return row


# ---------------------------------------------------------------- serialisation


def card(
    opp: StudentOpportunity,
    saved_ids: set[int],
    applied_ids: set[int],
    today: date | None = None,
) -> dict[str, Any]:
    return {
        "id": opp.id,
        "slug": opp.slug,
        "title": opp.title,
        "organization": opp.organization,
        "summary": opp.summary,
        "category": opp.category,
        "location_scope": opp.location_scope,
        "location": opp.location,
        "delivery_format": opp.delivery_format,
        "deadline": opp.deadline,
        "is_rolling": opp.is_rolling,
        "deadline_note": opp.deadline_note,
        "status": public_status(opp, today),
        "verification_status": opp.verification_status,
        "is_partner": opp.is_partner,
        "featured": opp.featured,
        "saved": opp.id in saved_ids,
        "applied": opp.id in applied_ids,
    }


def detail(
    opp: StudentOpportunity,
    saved_ids: set[int],
    applied_ids: set[int],
    today: date | None = None,
) -> dict[str, Any]:
    return {
        **card(opp, saved_ids, applied_ids, today),
        "description": opp.description,
        "eligibility": opp.eligibility,
        "benefits": opp.benefits,
        "requirements": opp.requirements,
        "application_steps": opp.application_steps,
        "eligible_summary": opp.eligible_summary,
        # Re-checked on the way out: a row stored before the http(s) rule, or edited
        # directly in the database, still never hands a student a javascript: link.
        "application_url": safe_external_url(opp.application_url),
        "official_website": safe_external_url(opp.official_website),
        "source_url": safe_external_url(opp.source_url),
        "partner_note": opp.partner_note if opp.is_partner else None,
        "tags": list(opp.tags or []),
        "levels": list(opp.levels or []),
        "disciplines": list(opp.disciplines or []),
        "verified_at": opp.verified_at,
        "last_checked_at": opp.last_checked_at,
    }


# ---------------------------------------------------------------- ops: validation


def _clean(value: Any, max_len: int | None = None) -> str | None:
    text = ("" if value is None else str(value)).strip()
    if max_len:
        text = text[:max_len]
    return text or None


def _parse_list(value: Any, allowed: Iterable[str] | None = None, max_items: int = 20) -> list[str]:
    items = value if isinstance(value, list | tuple) else re.split(r"[,\n]", value or "")
    allowed_set = set(allowed) if allowed is not None else None
    out: list[str] = []
    for raw in items:
        item = str(raw).strip()[:40]
        if not item or (allowed_set is not None and item not in allowed_set):
            continue
        if item not in out:
            out.append(item)
    return out[:max_items]


def _parse_date(value: Any, label: str, errors: list[str]) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, date):
        return value
    try:
        return datetime.strptime(str(value).strip(), "%Y-%m-%d").date()
    except ValueError:
        errors.append(f"{label} must be a date (YYYY-MM-DD).")
        return None


def slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return slug[:150] or "opportunity"


def unique_slug(db: Session, base: str, exclude_id: int | None = None) -> str:
    slug, n = base, 2
    while True:
        stmt = select(StudentOpportunity.id).where(StudentOpportunity.slug == slug)
        if exclude_id is not None:
            stmt = stmt.where(StudentOpportunity.id != exclude_id)
        if db.scalar(stmt) is None:
            return slug
        slug = f"{base}-{n}"
        n += 1


def apply_fields(
    db: Session, opp: StudentOpportunity, data: Mapping[str, Any], *, partial: bool = False
) -> list[str]:
    """Copy `data` onto `opp`. Returns error strings (empty = valid).

    With `partial`, only keys present in `data` change; the whole row is still
    re-validated, so an edit cannot leave a live listing in a state publishing would
    have refused (it is unpublished instead)."""
    errors: list[str] = []

    def has(key: str) -> bool:
        return not partial or key in data

    if has("title"):
        opp.title = _clean(data.get("title"), 200) or ""
    if has("organization"):
        opp.organization = _clean(data.get("organization"), 150) or ""
    if not opp.title:
        errors.append("Title is required.")
    if not opp.organization:
        errors.append("Organisation is required.")
    for field, max_len in _TEXT_FIELDS.items():
        if has(field):
            setattr(opp, field, _clean(data.get(field), max_len))

    if has("category"):
        category = data.get("category") or "other"
        if category not in CATEGORIES:
            errors.append(f"Unknown category: {category}.")
            category = "other"
        opp.category = category
    if has("categories"):
        opp.extra_categories = [
            c for c in _parse_list(data.get("categories"), CATEGORIES) if c != opp.category
        ]
    if has("disciplines"):
        opp.disciplines = _parse_list(data.get("disciplines"), DISCIPLINES)
    if has("levels"):
        opp.levels = _parse_list(data.get("levels"), LEVELS)
    if has("tags"):
        opp.tags = _parse_list(data.get("tags"), None, 30)
    if has("location_scope"):
        scope = data.get("location_scope") or "nigeria"
        if scope not in LOCATION_SCOPES:
            errors.append(f"Unknown location scope: {scope}.")
            scope = "nigeria"
        opp.location_scope = scope
    if has("delivery_format"):
        fmt = data.get("delivery_format") or None
        if fmt is not None and fmt not in DELIVERY_FORMATS:
            errors.append(f"Unknown delivery format: {fmt}.")
            fmt = None
        opp.delivery_format = fmt

    if has("opens_at"):
        opp.opens_at = _parse_date(data.get("opens_at"), "Opening date", errors)
    if has("deadline"):
        opp.deadline = _parse_date(data.get("deadline"), "Deadline", errors)
    if has("is_rolling"):
        opp.is_rolling = bool(data.get("is_rolling"))
    if opp.opens_at and opp.deadline and opp.opens_at > opp.deadline:
        errors.append("Opening date is after the deadline.")

    for field in _URL_FIELDS:
        if not has(field):
            continue
        raw = (data.get(field) or "").strip()
        clean = safe_external_url(raw)
        if raw and not clean:
            errors.append(f"{field.replace('_', ' ').capitalize()} must be a full http(s) link.")
        setattr(opp, field, clean)

    if has("is_partner"):
        opp.is_partner = bool(data.get("is_partner"))
    if opp.is_partner and not opp.partner_note:
        errors.append("Record the partnership (agreement reference or contact) in the partner note.")
    if has("featured"):
        opp.featured = bool(data.get("featured"))

    if has("slug") and data.get("slug"):
        opp.slug = unique_slug(db, slugify(str(data["slug"])), exclude_id=opp.id)
    if not opp.slug:
        opp.slug = unique_slug(db, slugify(f"{opp.organization} {opp.title}"), exclude_id=opp.id)

    # Edits to a verified listing keep it verified (ops is making them), but a
    # published listing that no longer passes the publish checks is unpublished,
    # never left live.
    if opp.is_published and publish_problems(opp):
        opp.is_published = False
    return errors


def publish_problems(opp: StudentOpportunity, today: date | None = None) -> list[str]:
    """Why this listing cannot be shown to students yet (empty = publishable)."""
    problems: list[str] = []
    if opp.verification_status != VERIFICATION_VERIFIED:
        problems.append("Mark it verified after checking the official source.")
    if not opp.source_url:
        problems.append("Add the source URL you verified it from.")
    if not opp.application_url:
        problems.append("Add the official application URL.")
    if not opp.deadline and not opp.is_rolling:
        problems.append(
            'Set the deadline, or tick "No closing date published" if the official page gives none.'
        )
    if compute_status(opp, today) == STATUS_CLOSED:
        problems.append("It is closed. Closed programmes are never published as open.")
    if opp.is_archived:
        problems.append("It is archived.")
    return problems


def verify_problems(opp: StudentOpportunity) -> list[str]:
    problems: list[str] = []
    if not opp.source_url:
        problems.append("Add the source URL first. Nothing is marked verified without its source.")
    if not opp.application_url:
        problems.append("Add the official application URL first.")
    return problems


# ---------------------------------------------------------------- ops: writes


def _audit(db: Session, actor: User, action: str, opp: StudentOpportunity, **context: Any) -> None:
    audit.record(
        db,
        action=f"discover.{action}",
        actor_user_id=actor.id,
        actor_role_code=actor.role.code if actor.role else None,
        target_type="student_opportunity",
        target_id=opp.id,
        context={"slug": opp.slug, **context} if context else {"slug": opp.slug},
    )


def _invalid(errors: list[str]) -> ApiError:
    return ApiError(422, "discover_invalid", " ".join(errors), details={"errors": errors})


def create(db: Session, actor: User, data: Mapping[str, Any]) -> StudentOpportunity:
    """A new listing always starts as an unverified, unpublished draft."""
    opp = StudentOpportunity(
        slug="",
        title="",
        organization="",
        verification_status=VERIFICATION_UNVERIFIED,
        is_published=False,
        is_archived=False,
        manually_closed=False,
        featured=False,
        is_rolling=False,
        is_partner=False,
        created_by=actor.id,
    )
    errors = apply_fields(db, opp, data)
    if errors:
        raise _invalid(errors)
    db.add(opp)
    db.flush()
    _audit(db, actor, "created", opp)
    return opp


def update(
    db: Session, actor: User, opp: StudentOpportunity, data: Mapping[str, Any]
) -> StudentOpportunity:
    was_published = opp.is_published
    # A savepoint, so nothing of a refused edit lingers in the session and is
    # flushed later by an unrelated write in the same request.
    savepoint = db.begin_nested()
    errors = apply_fields(db, opp, data, partial=True)
    if errors:
        savepoint.rollback()
        db.refresh(opp)
        raise _invalid(errors)
    db.flush()
    savepoint.commit()
    _audit(
        db,
        actor,
        "updated",
        opp,
        fields=sorted(data.keys()),
        unpublished=bool(was_published and not opp.is_published),
    )
    return opp


def apply_action(
    db: Session, actor: User, opp: StudentOpportunity, action: str
) -> tuple[StudentOpportunity, str]:
    """One ops action; returns (row, message) or raises a 409 with the reasons."""
    now = utcnow()
    message: str
    if action == "verify":
        problems = verify_problems(opp)
        if problems:
            raise ApiError(409, "discover_cannot_verify", " ".join(problems), {"errors": problems})
        opp.verification_status = VERIFICATION_VERIFIED
        opp.verified_at = now
        opp.verified_by = actor.id
        opp.last_checked_at = now
        message = "Marked verified."
    elif action == "mark_checked":
        if opp.verification_status != VERIFICATION_VERIFIED:
            raise ApiError(409, "discover_not_verified", "Verify it first.")
        opp.last_checked_at = now
        message = "Re-check recorded."
    elif action == "unverify":
        opp.verification_status = VERIFICATION_UNVERIFIED
        opp.verified_at = None
        opp.is_published = False
        message = "Marked unverified and unpublished."
    elif action == "reject":
        opp.verification_status = VERIFICATION_REJECTED
        opp.is_published = False
        message = "Rejected and unpublished."
    elif action == "publish":
        problems = publish_problems(opp)
        if problems:
            raise ApiError(
                409, "discover_cannot_publish", "Not published: " + " ".join(problems),
                {"errors": problems},
            )
        opp.is_published = True
        opp.published_at = opp.published_at or now
        message = "Published."
    elif action == "unpublish":
        opp.is_published = False
        message = "Unpublished."
    elif action == "close":
        opp.manually_closed = True
        message = "Marked closed. It has left the open feed and shows in the archive."
    elif action == "reopen":
        opp.manually_closed = False
        message = "Reopened."
        if opp.is_published and publish_problems(opp):
            opp.is_published = False
            message = "Reopened, but unpublished until the publish checks pass."
    elif action == "feature":
        opp.featured = True
        message = "Featured."
    elif action == "unfeature":
        opp.featured = False
        message = "No longer featured."
    elif action == "archive":
        opp.is_archived = True
        opp.is_published = False
        message = "Archived."
    elif action == "unarchive":
        opp.is_archived = False
        message = "Restored from archive (unpublished)."
    else:
        raise ApiError(422, "discover_unknown_action", "Unknown action.")
    db.flush()
    _audit(db, actor, action, opp)
    return opp, message


def counts_for(db: Session, ids: list[int]) -> dict[int, dict[str, int]]:
    """{opportunity_id: {saves, applied, open_reports}} for the ops list."""
    out: dict[int, dict[str, int]] = {
        i: {"saves": 0, "applied": 0, "open_reports": 0} for i in ids
    }
    if not ids:
        return out
    for model, key, extra in (
        (StudentOpportunitySave, "saves", None),
        (StudentOpportunityApplication, "applied", None),
        (StudentOpportunityReport, "open_reports", StudentOpportunityReport.resolved.is_(False)),
    ):
        stmt = (
            select(model.opportunity_id, func.count(model.id))
            .where(model.opportunity_id.in_(ids))
            .group_by(model.opportunity_id)
        )
        if extra is not None:
            stmt = stmt.where(extra)
        for oid, n in db.execute(stmt).all():
            out[oid][key] = int(n)
    return out


def resolve_report(
    db: Session, actor: User, report: StudentOpportunityReport, note: str | None
) -> StudentOpportunityReport:
    """Idempotent: resolving twice keeps the first resolver and time."""
    if not report.resolved:
        report.resolved = True
        report.resolved_at = utcnow()
        report.resolved_by = actor.id
        report.resolution_note = _clean(note, 500)
        db.flush()
        audit.record(
            db,
            action="discover.report_resolved",
            actor_user_id=actor.id,
            actor_role_code=actor.role.code if actor.role else None,
            target_type="student_opportunity_report",
            target_id=report.id,
            context={"opportunity_id": report.opportunity_id, "reason": report.reason},
        )
    return report

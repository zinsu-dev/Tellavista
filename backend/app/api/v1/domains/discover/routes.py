"""Discover: verified student opportunities (scholarships, fellowships, competitions...).

Two routers, one domain:

* `router` (`/discover`) -- the signed-in student surface: the live feed, detail, save,
  self-reported "I applied", reports, "mine" and the archive of closed listings. It sits
  behind `FLAG_EXTERNAL_OPPORTUNITIES`, which is ON unless explicitly set off: this is
  the feature that flag was reserved for, and Discover is finished.
* `ops_router` (`/ops/discover`) -- the moderation console behind `discover.read` /
  `discover.write` (ops and super admin). Every write records an audit row in the
  same transaction. It is not flag-gated, so ops can prepare listings before launch.

Students only ever see rows that are published, verified and not archived; the rule
lives in `app.services.discover.catalog`, never in a route. Literal paths
(`/discover/mine`, `/discover/archive`) are declared before `/discover/{slug}`.
"""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, rate_limit
from app.api.v1.domains.discover.schemas import (
    DiscoverAppliedOut,
    DiscoverCardOut,
    DiscoverDetailOut,
    DiscoverListOut,
    DiscoverMineOut,
    DiscoverReportOut,
    DiscoverSavedOut,
    OpsDiscoverActionOut,
    OpsDiscoverListOut,
    OpsDiscoverOut,
    OpsDiscoverReportListOut,
    OpsDiscoverReportOut,
    OpsDiscoverTaxonomyOut,
)
from app.core import flags
from app.core.authz import require_permission
from app.core.errors import ApiError
from app.db.session import get_db
from app.models.discover import (
    REPORT_REASONS,
    StudentOpportunity,
    StudentOpportunityReport,
)
from app.models.identity import User
from app.services.discover import catalog


def require_discover() -> None:
    """Discover defaults ON: only an explicit FLAG_EXTERNAL_OPPORTUNITIES=0 hides it."""
    if not flags.is_enabled(flags.EXTERNAL_OPPORTUNITIES, default=True):
        raise ApiError(404, "not_found", "This feature is not available.")


router = APIRouter(
    prefix="/discover",
    tags=["discover"],
    dependencies=[Depends(require_discover)],
)
ops_router = APIRouter(prefix="/ops/discover", tags=["discover"])


class ReportIn(BaseModel):
    reason: Literal["expired", "broken_link", "wrong_info", "scam", "other"]
    details: str | None = Field(default=None, max_length=1000)


# --- student ----------------------------------------------------------------


def _cards(db: Session, user: User, rows: list[StudentOpportunity]) -> list[DiscoverCardOut]:
    saved_ids, applied_ids = catalog.user_state(db, user, [o.id for o in rows])
    today = catalog.today_wat()
    return [DiscoverCardOut(**catalog.card(o, saved_ids, applied_ids, today)) for o in rows]


@router.get("", response_model=DiscoverListOut)
def list_discover(
    category: str | None = Query(default=None, max_length=40),
    q: str | None = Query(default=None, max_length=100),
    status: Literal["open", "closing_soon"] | None = Query(default=None),
    verified: bool | None = Query(default=None),
    saved: bool | None = Query(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> DiscoverListOut:
    """The live feed: published, verified, not archived, not closed (and already
    open). Featured first, then the nearest deadline."""
    rows, categories = catalog.list_discover(
        db,
        user,
        category=category or None,
        q=q,
        status=status,
        verified=verified,
        saved=saved,
    )
    return DiscoverListOut(opportunities=_cards(db, user, rows), categories=categories)


@router.get("/mine", response_model=DiscoverMineOut)
def my_discover(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> DiscoverMineOut:
    """What the student saved and said they applied to, newest first. Closed items
    stay (it is their history); unpublished ones do not."""
    saved, applied = catalog.mine(db, user)
    return DiscoverMineOut(saved=_cards(db, user, saved), applied=_cards(db, user, applied))


@router.get("/archive", response_model=DiscoverListOut)
def discover_archive(
    category: str | None = Query(default=None, max_length=40),
    q: str | None = Query(default=None, max_length=100),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> DiscoverListOut:
    """Closed listings that are still published, most recent deadline first."""
    rows, categories = catalog.list_archive(db, category=category or None, q=q)
    return DiscoverListOut(opportunities=_cards(db, user, rows), categories=categories)


@router.get("/{slug}", response_model=DiscoverDetailOut)
def discover_detail(
    slug: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> DiscoverDetailOut:
    opp = catalog.get_visible(db, slug)
    saved_ids, applied_ids = catalog.user_state(db, user, [opp.id])
    return DiscoverDetailOut(**catalog.detail(opp, saved_ids, applied_ids))


@router.post("/{slug}/save", response_model=DiscoverSavedOut)
def save_discover(
    slug: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> DiscoverSavedOut:
    """Idempotent: saving twice keeps one bookmark."""
    catalog.set_saved(db, user, catalog.get_visible(db, slug), True)
    db.commit()
    return DiscoverSavedOut(saved=True)


@router.delete("/{slug}/save", response_model=DiscoverSavedOut)
def unsave_discover(
    slug: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> DiscoverSavedOut:
    """Idempotent: removing a bookmark that is not there is not an error."""
    catalog.set_saved(db, user, catalog.get_visible(db, slug), False)
    db.commit()
    return DiscoverSavedOut(saved=False)


@router.post("/{slug}/applied", response_model=DiscoverAppliedOut)
def mark_discover_applied(
    slug: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> DiscoverAppliedOut:
    """The student's own note that they applied on the organiser's site. It is never
    presented as confirmed by the organisation. Idempotent."""
    catalog.mark_applied(db, user, catalog.get_visible(db, slug))
    db.commit()
    return DiscoverAppliedOut(applied=True)


@router.post(
    "/{slug}/report",
    status_code=201,
    response_model=DiscoverReportOut,
    dependencies=[Depends(rate_limit("discover-report", limit=10, window_seconds=600))],
)
def report_discover(
    slug: str,
    payload: ReportIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> DiscoverReportOut:
    """Flag a listing (expired, broken link, wrong details, scam) for ops to check."""
    row = catalog.create_report(
        db, user, catalog.get_visible(db, slug), reason=payload.reason, details=payload.details
    )
    db.commit()
    return DiscoverReportOut(id=row.id)


# --- ops --------------------------------------------------------------------


class OpsDiscoverIn(BaseModel):
    title: str = Field(min_length=2, max_length=200)
    organization: str = Field(min_length=2, max_length=150)
    slug: str | None = Field(default=None, max_length=150)
    summary: str | None = Field(default=None, max_length=300)
    description: str | None = None
    eligibility: str | None = None
    benefits: str | None = None
    requirements: str | None = None
    application_steps: str | None = None
    eligible_summary: str | None = Field(default=None, max_length=150)
    category: str = Field(default="other", max_length=40)
    categories: list[str] = Field(default_factory=list)
    disciplines: list[str] = Field(default_factory=list)
    levels: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    location_scope: str = Field(default="nigeria", max_length=20)
    location: str | None = Field(default=None, max_length=150)
    delivery_format: str | None = Field(default=None, max_length=20)
    opens_at: str | None = Field(default=None, max_length=10)
    deadline: str | None = Field(default=None, max_length=10)
    is_rolling: bool = False
    deadline_note: str | None = Field(default=None, max_length=200)
    application_url: str | None = Field(default=None, max_length=500)
    official_website: str | None = Field(default=None, max_length=500)
    source_url: str | None = Field(default=None, max_length=500)
    is_partner: bool = False
    partner_note: str | None = Field(default=None, max_length=300)
    verification_notes: str | None = None
    featured: bool = False


class OpsDiscoverPatchIn(BaseModel):
    title: str | None = Field(default=None, min_length=2, max_length=200)
    organization: str | None = Field(default=None, min_length=2, max_length=150)
    slug: str | None = Field(default=None, max_length=150)
    summary: str | None = Field(default=None, max_length=300)
    description: str | None = None
    eligibility: str | None = None
    benefits: str | None = None
    requirements: str | None = None
    application_steps: str | None = None
    eligible_summary: str | None = Field(default=None, max_length=150)
    category: str | None = Field(default=None, max_length=40)
    categories: list[str] | None = None
    disciplines: list[str] | None = None
    levels: list[str] | None = None
    tags: list[str] | None = None
    location_scope: str | None = Field(default=None, max_length=20)
    location: str | None = Field(default=None, max_length=150)
    delivery_format: str | None = Field(default=None, max_length=20)
    opens_at: str | None = Field(default=None, max_length=10)
    deadline: str | None = Field(default=None, max_length=10)
    is_rolling: bool | None = None
    deadline_note: str | None = Field(default=None, max_length=200)
    application_url: str | None = Field(default=None, max_length=500)
    official_website: str | None = Field(default=None, max_length=500)
    source_url: str | None = Field(default=None, max_length=500)
    is_partner: bool | None = None
    partner_note: str | None = Field(default=None, max_length=300)
    verification_notes: str | None = None
    featured: bool | None = None


class OpsDiscoverActionIn(BaseModel):
    action: Literal[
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
    ]


class ResolveReportIn(BaseModel):
    note: str | None = Field(default=None, max_length=500)


def _ops_out(opp: StudentOpportunity, counts: dict[str, int] | None = None) -> OpsDiscoverOut:
    counts = counts or {}
    return OpsDiscoverOut(
        id=opp.id,
        slug=opp.slug,
        title=opp.title,
        organization=opp.organization,
        summary=opp.summary,
        description=opp.description,
        eligibility=opp.eligibility,
        benefits=opp.benefits,
        requirements=opp.requirements,
        application_steps=opp.application_steps,
        eligible_summary=opp.eligible_summary,
        category=opp.category,
        categories=[c for c in opp.categories if c != opp.category],
        disciplines=list(opp.disciplines or []),
        levels=list(opp.levels or []),
        tags=list(opp.tags or []),
        location_scope=opp.location_scope,
        location=opp.location,
        delivery_format=opp.delivery_format,
        opens_at=opp.opens_at,
        deadline=opp.deadline,
        is_rolling=opp.is_rolling,
        deadline_note=opp.deadline_note,
        manually_closed=opp.manually_closed,
        application_url=opp.application_url,
        official_website=opp.official_website,
        source_url=opp.source_url,
        is_partner=opp.is_partner,
        partner_note=opp.partner_note,
        verification_status=opp.verification_status,
        verified_at=opp.verified_at,
        verified_by=opp.verified_by,
        last_checked_at=opp.last_checked_at,
        verification_notes=opp.verification_notes,
        is_published=opp.is_published,
        featured=opp.featured,
        is_archived=opp.is_archived,
        published_at=opp.published_at,
        created_at=opp.created_at,
        updated_at=opp.updated_at,
        status=catalog.compute_status(opp),
        needs_recheck=catalog.needs_recheck(opp),
        publish_problems=catalog.publish_problems(opp),
        save_count=counts.get("saves", 0),
        applied_count=counts.get("applied", 0),
        open_report_count=counts.get("open_reports", 0),
    )


def _ops_one(db: Session, opp: StudentOpportunity) -> OpsDiscoverOut:
    return _ops_out(opp, catalog.counts_for(db, [opp.id])[opp.id])


def _opportunity(db: Session, opportunity_id: int) -> StudentOpportunity:
    opp = db.get(StudentOpportunity, opportunity_id)
    if opp is None:
        raise ApiError(404, "discover_not_found", "That opportunity does not exist.")
    return opp


def _report_out(row: StudentOpportunityReport) -> OpsDiscoverReportOut:
    return OpsDiscoverReportOut(
        id=row.id,
        opportunity_id=row.opportunity_id,
        opportunity_slug=row.opportunity.slug,
        opportunity_title=row.opportunity.title,
        user_id=row.user_id,
        reason=row.reason,
        details=row.details,
        resolved=row.resolved,
        resolved_at=row.resolved_at,
        resolved_by=row.resolved_by,
        resolution_note=row.resolution_note,
        created_at=row.created_at,
    )


@ops_router.get("/taxonomy", response_model=OpsDiscoverTaxonomyOut)
def discover_taxonomy(
    _staff: User = Depends(require_permission("discover.read")),
) -> OpsDiscoverTaxonomyOut:
    return OpsDiscoverTaxonomyOut(
        categories=list(catalog.CATEGORIES),
        disciplines=list(catalog.DISCIPLINES),
        levels=list(catalog.LEVELS),
        location_scopes=list(catalog.LOCATION_SCOPES),
        delivery_formats=list(catalog.DELIVERY_FORMATS),
        report_reasons=list(REPORT_REASONS),
        actions=list(catalog.OPS_ACTIONS),
    )


@ops_router.get("/reports", response_model=OpsDiscoverReportListOut)
def list_discover_reports(
    state: Literal["open", "resolved", "all"] = Query(default="open"),
    limit: int = Query(default=200, ge=1, le=500),
    _staff: User = Depends(require_permission("discover.read")),
    db: Session = Depends(get_db),
) -> OpsDiscoverReportListOut:
    """Open reports by default; `state=resolved` for the history, `all` for both."""
    stmt = (
        select(StudentOpportunityReport)
        .order_by(StudentOpportunityReport.id.desc())
        .limit(limit)
    )
    if state != "all":
        stmt = stmt.where(StudentOpportunityReport.resolved.is_(state == "resolved"))
    return OpsDiscoverReportListOut(reports=[_report_out(r) for r in db.scalars(stmt).all()])


@ops_router.post("/reports/{report_id}/resolve", response_model=OpsDiscoverReportOut)
def resolve_discover_report(
    report_id: int,
    payload: ResolveReportIn,
    actor: User = Depends(require_permission("discover.write")),
    db: Session = Depends(get_db),
) -> OpsDiscoverReportOut:
    row = db.get(StudentOpportunityReport, report_id)
    if row is None:
        raise ApiError(404, "discover_report_not_found", "That report does not exist.")
    catalog.resolve_report(db, actor, row, payload.note)
    db.commit()
    return _report_out(row)


@ops_router.get("", response_model=OpsDiscoverListOut)
def list_ops_discover(
    q: str | None = Query(default=None, max_length=100),
    state: Literal["draft", "published", "archived", "needs_recheck", "reported"] | None = Query(
        default=None
    ),
    _staff: User = Depends(require_permission("discover.read")),
    db: Session = Depends(get_db),
) -> OpsDiscoverListOut:
    """Everything, unpublished and archived included: this is the screen ops works on."""
    rows = list(
        db.scalars(select(StudentOpportunity).order_by(StudentOpportunity.id.desc())).all()
    )
    counts = catalog.counts_for(db, [o.id for o in rows])
    if q:
        rows = [o for o in rows if catalog.matches_search(o, q)]
    if state == "draft":
        rows = [o for o in rows if not o.is_published and not o.is_archived]
    elif state == "published":
        rows = [o for o in rows if o.is_published]
    elif state == "archived":
        rows = [o for o in rows if o.is_archived]
    elif state == "needs_recheck":
        rows = [o for o in rows if o.is_published and catalog.needs_recheck(o)]
    elif state == "reported":
        rows = [o for o in rows if counts[o.id]["open_reports"] > 0]
    return OpsDiscoverListOut(
        opportunities=[_ops_out(o, counts[o.id]) for o in rows],
        open_report_count=sum(c["open_reports"] for c in counts.values()),
    )


@ops_router.post("", status_code=201, response_model=OpsDiscoverOut)
def create_ops_discover(
    payload: OpsDiscoverIn,
    actor: User = Depends(require_permission("discover.write")),
    db: Session = Depends(get_db),
) -> OpsDiscoverOut:
    """A new listing is always an unverified, unpublished draft."""
    opp = catalog.create(db, actor, payload.model_dump())
    db.commit()
    return _ops_one(db, opp)


@ops_router.get("/{opportunity_id}", response_model=OpsDiscoverOut)
def get_ops_discover(
    opportunity_id: int,
    _staff: User = Depends(require_permission("discover.read")),
    db: Session = Depends(get_db),
) -> OpsDiscoverOut:
    return _ops_one(db, _opportunity(db, opportunity_id))


@ops_router.patch("/{opportunity_id}", response_model=OpsDiscoverOut)
def update_ops_discover(
    opportunity_id: int,
    payload: OpsDiscoverPatchIn,
    actor: User = Depends(require_permission("discover.write")),
    db: Session = Depends(get_db),
) -> OpsDiscoverOut:
    """Only the fields sent change. A live listing that no longer passes the publish
    checks after the edit is unpublished, never left live."""
    opp = _opportunity(db, opportunity_id)
    catalog.update(db, actor, opp, payload.model_dump(exclude_unset=True))
    db.commit()
    return _ops_one(db, opp)


@ops_router.post("/{opportunity_id}/action", response_model=OpsDiscoverActionOut)
def act_on_ops_discover(
    opportunity_id: int,
    payload: OpsDiscoverActionIn,
    actor: User = Depends(require_permission("discover.write")),
    db: Session = Depends(get_db),
) -> OpsDiscoverActionOut:
    """verify | mark_checked | unverify | reject | publish | unpublish | close |
    reopen | feature | unfeature | archive | unarchive. A refused verify or publish
    is a 409 whose `details.errors` lists what to fix."""
    opp, message = catalog.apply_action(db, actor, _opportunity(db, opportunity_id), payload.action)
    db.commit()
    return OpsDiscoverActionOut(opportunity=_ops_one(db, opp), message=message)

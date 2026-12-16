"""Ops endpoints: V1 import runs, support lookup, audit trail (Phase 1).

These are internal tools, so they are gated by permission rather than a student
feature flag — switching the student flag off must never hide the import history
that proves what was imported.

The import endpoint takes the V1 export as JSON in the request body. Nothing here
reads V1's database: the export is produced elsewhere and handed in, which keeps
the one-way rule (`V1 → V2`, never the reverse) structural.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.api.v1.domains.campus.schemas import CampusMapConfigListOut, CampusMapConfigOut
from app.api.v1.domains.identity.schemas import MessageOut
from app.api.v1.domains.ops.schemas import (
    AuditLogListOut,
    CampusAdminItemOut,
    CampusAdminListOut,
    CampusCreatedOut,
    ImportListOut,
    ImportReportOut,
    ImportResultOut,
    OverviewOut,
    OverviewProjectOut,
    OverviewQueueOut,
    UserDetailOut,
    UserListOut,
    WaitlistOut,
)
from app.core.authz import require_permission
from app.core.errors import ApiError
from app.core.pagination import paginate
from app.db.session import get_db
from app.models.academia import University
from app.models.admin import AuditLog
from app.models.identity import User
from app.models.ops import (
    IMPORT_APPLY,
    IMPORT_DRY_RUN,
    CampusInfo,
    CampusMap,
    ImportRun,
    UniversityWaitlist,
)
from app.models.verification import PracticalSubmission
from app.models.work import PROJECT_ACTIVE, Project
from app.services import audit
from app.services.academia import campus as campus_service
from app.services.academia import campus_maps
from app.services.imports import v1 as importer
from app.services.work import quality as quality_service

router = APIRouter(prefix="/ops", tags=["ops"])


def _audit_payload(row: AuditLog) -> dict:
    return {
        "id": row.id,
        "actor_user_id": row.actor_user_id,
        "actor_role_code": row.actor_role_code,
        "action": row.action,
        "target_type": row.target_type,
        "target_id": row.target_id,
        "reason": row.reason,
        "context": row.context,
        "request_id": row.request_id,
        "created_at": row.created_at,
    }


class ImportIn(BaseModel):
    mode: str = Field(default=IMPORT_DRY_RUN, max_length=10)
    source: str = Field(default="v1_export", max_length=40)
    data: dict
    v1_counts: dict | None = None


class CampusIn(BaseModel):
    university_id: int
    kind: str = Field(default="info", max_length=30)
    title: str = Field(min_length=2, max_length=160)
    body: str = ""
    latitude_micro: int | None = Field(default=None, ge=-90_000_000, le=90_000_000)
    longitude_micro: int | None = Field(default=None, ge=-180_000_000, le=180_000_000)
    # Campus-map category key; optional, map points without one are categorised
    # from their kind and title.
    category: str | None = Field(default=None, max_length=30)


class CampusPatchIn(BaseModel):
    """Only the fields sent are changed; send null coordinates to remove a point's pin."""

    kind: str | None = Field(default=None, max_length=30)
    title: str | None = Field(default=None, min_length=2, max_length=160)
    body: str | None = None
    latitude_micro: int | None = Field(default=None, ge=-90_000_000, le=90_000_000)
    longitude_micro: int | None = Field(default=None, ge=-180_000_000, le=180_000_000)
    category: str | None = Field(default=None, max_length=30)
    is_published: bool | None = None


class CampusBoundsIn(BaseModel):
    south: float = Field(ge=-90, le=90)
    west: float = Field(ge=-180, le=180)
    north: float = Field(ge=-90, le=90)
    east: float = Field(ge=-180, le=180)

    @model_validator(mode="after")
    def _ordered(self) -> CampusBoundsIn:
        if self.south >= self.north or self.west >= self.east:
            raise ValueError("bounds must have south < north and west < east")
        return self


class CampusMapIn(BaseModel):
    center_lat: float = Field(ge=-90, le=90)
    center_lng: float = Field(ge=-180, le=180)
    zoom: int = Field(default=campus_maps.DEFAULT_ZOOM, ge=1, le=19)
    bounds: CampusBoundsIn | None = None


@router.post("/imports", status_code=201, response_model=ImportResultOut)
def run_import(
    payload: ImportIn,
    actor: User = Depends(require_permission("import.run")),
    db: Session = Depends(get_db),
) -> ImportResultOut:
    """Dry-run by default. An apply run is recorded with its reconciliation."""
    if payload.mode not in {IMPORT_DRY_RUN, IMPORT_APPLY}:
        raise ApiError(400, "invalid_import_mode", "Import mode must be dry_run or apply.")
    run = importer.run_import(
        db,
        data=payload.data,
        mode=payload.mode,
        source=payload.source,
        created_by=actor.id,
    )
    report = importer.reconciliation(run, payload.v1_counts)
    db.commit()
    return ImportResultOut(
        run_id=run.id,
        mode=run.mode,
        status=run.status,
        counts=run.counts,
        errors=run.errors,
        reconciliation=report,
    )


@router.get("/imports", response_model=ImportListOut)
def list_imports(
    limit: int = Query(default=20, ge=1, le=100),
    _actor: User = Depends(require_permission("import.run")),
    db: Session = Depends(get_db),
) -> dict:
    rows = db.scalars(select(ImportRun).order_by(ImportRun.id.desc()).limit(limit)).all()
    return ImportListOut(
        runs=[
            {
                "id": row.id,
                "source": row.source,
                "mode": row.mode,
                "status": row.status,
                "started_at": row.started_at,
                "finished_at": row.finished_at,
                "counts": row.counts,
                "errors": row.errors,
            }
            for row in rows
        ]
    )


@router.get("/imports/{run_id}", response_model=ImportReportOut)
def import_detail(
    run_id: int,
    _actor: User = Depends(require_permission("import.run")),
    db: Session = Depends(get_db),
) -> ImportReportOut:
    run = db.get(ImportRun, run_id)
    if run is None:
        raise ApiError(404, "import_not_found", "That import run does not exist.")
    return ImportReportOut(**importer.reconciliation(run))


@router.get("/users", response_model=UserListOut)
def search_users(
    q: str | None = Query(default=None, min_length=2, max_length=120),
    cursor: str | None = None,
    limit: int | None = None,
    _actor: User = Depends(require_permission("talent.read")),
    db: Session = Depends(get_db),
) -> UserListOut:
    """Support lookup by email, username or name. Never returns a password hash."""
    stmt = select(User).where(User.is_deleted.is_(False))
    if q:
        pattern = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(User.email.ilike(pattern), User.username.ilike(pattern), User.name.ilike(pattern))
        )
    rows, next_cursor = paginate(db, stmt, id_column=User.id, cursor=cursor, limit=limit)
    return UserListOut(
        users=[
            {
                "id": row.id,
                "email": row.email,
                "username": row.username,
                "name": row.name,
                "role": row.role.code if row.role else None,
                "email_verified": row.email_verified,
                "google_linked": bool(row.google_sub),
                "created_at": row.created_at,
            }
            for row in rows
        ],
        next_cursor=next_cursor,
    )


@router.get("/users/{user_id}", response_model=UserDetailOut)
def user_detail(
    user_id: int,
    _actor: User = Depends(require_permission("talent.read")),
    db: Session = Depends(get_db),
) -> UserDetailOut:
    user = db.get(User, user_id)
    if user is None:
        raise ApiError(404, "user_not_found", "That user does not exist.")
    profile = user.profile
    return UserDetailOut(
        id=user.id,
        email=user.email,
        username=user.username,
        name=user.name,
        role=user.role.code if user.role else None,
        email_verified=user.email_verified,
        google_linked=bool(user.google_sub),
        is_deleted=user.is_deleted,
        deleted_at=user.deleted_at,
        profile={
            "display_name": profile.display_name if profile else None,
            "preferred_path": profile.preferred_path if profile else None,
            "onboarding_completed_at": profile.onboarding_completed_at if profile else None,
        },
    )


@router.get("/overview", response_model=OverviewOut)
def overview(
    _actor: User = Depends(require_permission("audit.read")),
    db: Session = Depends(get_db),
) -> OverviewOut:
    """Everything the operations overview shows, in one read.

    The screen used to make six list requests and derive its numbers itself. That
    was wrong in two ways: six round trips, and six different moments in time, so
    a queue could show a count its own oldest-timestamp row contradicted. Here a
    count and its stamp come from the same query, in the same transaction, and the
    audit rows below are read after them.

    Each queue is a real list length, not an estimate -- the same rule the screen
    documents. `totals` carries the few numbers that are cheap aggregate counts.
    """
    from datetime import UTC, datetime

    review_rows = quality_service.review_queue(db, limit=200)
    review_stamps = [row.get("submitted_at") for row in review_rows]

    practical_rows = db.execute(
        select(PracticalSubmission.id, PracticalSubmission.submitted_at)
        .where(PracticalSubmission.status == "submitted")
        .order_by(PracticalSubmission.id)
        .limit(200)
    ).all()

    waitlist_rows = db.execute(
        select(UniversityWaitlist.id, UniversityWaitlist.created_at)
        .order_by(UniversityWaitlist.id.desc())
        .limit(500)
    ).all()

    import_rows = db.execute(
        select(ImportRun.id, ImportRun.mode, ImportRun.status, ImportRun.started_at)
        .order_by(ImportRun.id.desc())
        .limit(200)
    ).all()

    project_rows = db.scalars(
        select(Project).where(Project.status == PROJECT_ACTIVE).order_by(Project.id.desc())
    ).all()

    audit_rows = db.scalars(select(AuditLog).order_by(AuditLog.id.desc()).limit(8)).all()

    def _stamp(values, *, newest: bool = False):
        """The one timestamp the row shows: earliest pending item, or the latest
        thing that arrived (waitlist, imports), always from the same rows as the
        count above it."""
        usable = [value for value in values if value is not None]
        if not usable:
            return None
        return max(usable) if newest else min(usable)

    latest_import = import_rows[0] if import_rows else None
    queues = [
        OverviewQueueOut(
            key="work_review",
            label="Work review queue",
            detail="Student submissions waiting for a quality decision.",
            href="#/review",
            count=len(review_rows),
            stamp=_stamp(review_stamps),
            stamp_label="Oldest",
        ),
        OverviewQueueOut(
            key="practical_review",
            label="Practical verification",
            detail="Practical tasks waiting for a reviewer.",
            href="#/review",
            count=len(practical_rows),
            stamp=_stamp([row.submitted_at for row in practical_rows]),
            stamp_label="Oldest",
        ),
        OverviewQueueOut(
            key="waitlist",
            label="University waitlist",
            detail="Requests for universities that are not covered yet.",
            href="#/waitlist",
            count=len(waitlist_rows),
            stamp=_stamp([row.created_at for row in waitlist_rows], newest=True),
            stamp_label="Newest",
        ),
        OverviewQueueOut(
            key="imports",
            label="Import runs",
            detail=(
                f"Last run #{latest_import.id} · {latest_import.mode} · {latest_import.status}"
                if latest_import is not None
                else "Dry-run and apply receipts for V1 data."
            ),
            href="#/imports",
            count=len(import_rows),
            stamp=latest_import.started_at if latest_import is not None else None,
            stamp_label="Last run",
            last_run=(
                {
                    "id": latest_import.id,
                    "mode": latest_import.mode,
                    "status": latest_import.status,
                    "started_at": latest_import.started_at,
                }
                if latest_import is not None
                else None
            ),
        ),
    ]

    return OverviewOut(
        generated_at=datetime.now(UTC),
        queues=queues,
        recent_audit=[_audit_payload(row) for row in audit_rows],
        live_projects=[
            OverviewProjectOut(
                id=row.id,
                slug=row.slug,
                title=row.title,
                status=row.status,
                starts_on=row.starts_on,
                ends_on=row.ends_on,
            )
            for row in project_rows
        ],
        totals={
            "live_projects": len(project_rows),
            "queues_with_items": sum(1 for row in queues if row.count > 0),
        },
    )


@router.get("/audit-logs", response_model=AuditLogListOut)
def audit_logs(
    action: str | None = Query(default=None, max_length=80),
    target_type: str | None = Query(default=None, max_length=60),
    limit: int = Query(default=50, ge=1, le=200),
    _actor: User = Depends(require_permission("audit.read")),
    db: Session = Depends(get_db),
) -> AuditLogListOut:
    """Append-only: there is no endpoint that edits or deletes an audit row."""
    stmt = select(AuditLog).order_by(AuditLog.id.desc()).limit(limit)
    if action:
        stmt = stmt.where(AuditLog.action == action)
    if target_type:
        stmt = stmt.where(AuditLog.target_type == target_type)
    rows = db.scalars(stmt).all()
    return AuditLogListOut(logs=[_audit_payload(row) for row in rows])


@router.get("/waitlist", response_model=WaitlistOut)
def waitlist(
    limit: int = Query(default=100, ge=1, le=500),
    _actor: User = Depends(require_permission("talent.read")),
    db: Session = Depends(get_db),
) -> dict:
    rows = db.scalars(select(UniversityWaitlist).order_by(UniversityWaitlist.id.desc()).limit(limit)).all()
    return WaitlistOut(
        waitlist=[
            {
                "id": row.id,
                "user_id": row.user_id,
                "university_name": row.university_name,
                "email": row.email,
                "note": row.note,
                "created_at": row.created_at,
            }
            for row in rows
        ]
    )


@router.get("/campus", response_model=CampusAdminListOut)
def list_campus_info(
    university_id: int | None = None,
    limit: int = Query(default=200, ge=1, le=500),
    _actor: User = Depends(require_permission("project.write")),
    db: Session = Depends(get_db),
) -> CampusAdminListOut:
    """The published campus set, including unpublished rows ops may have hidden.

    Reads are deliberately unfiltered by publication state: an operator must be
    able to see why a student cannot see an item before changing it.
    """
    stmt = (
        select(CampusInfo, University)
        .join(University, University.id == CampusInfo.university_id)
        .order_by(CampusInfo.id.desc())
        .limit(limit)
    )
    if university_id is not None:
        stmt = stmt.where(CampusInfo.university_id == university_id)
    rows = db.execute(stmt).all()
    return CampusAdminListOut(
        items=[
            CampusAdminItemOut(
                id=row.id,
                university_id=university.id,
                university_name=university.name,
                kind=row.kind,
                title=row.title,
                body=row.body,
                latitude=(row.latitude_micro / 1_000_000 if row.latitude_micro is not None else None),
                longitude=(row.longitude_micro / 1_000_000 if row.longitude_micro is not None else None),
                category=_item_category(row),
                is_published=row.is_published,
                created_at=row.created_at,
            )
            for row, university in rows
        ]
    )


def _item_category(row: CampusInfo) -> str | None:
    return campus_maps.row_category(row) if row.kind in campus_service.MAP_KINDS else None


def _check_category(category: str | None) -> str | None:
    value = (category or "").strip().lower() or None
    if value is not None and value not in campus_maps.CATEGORY_INDEX:
        raise ApiError(400, "invalid_campus_category", "Unknown campus map category.")
    return value


def _check_coordinates(latitude_micro: int | None, longitude_micro: int | None) -> None:
    if (latitude_micro is None) != (longitude_micro is None):
        raise ApiError(400, "invalid_campus_coordinates", "Give both coordinates, or neither.")


def _actor_role(actor: User) -> str | None:
    return actor.role.code if actor.role else None


def _campus_item_out(row: CampusInfo, university: University) -> CampusAdminItemOut:
    return CampusAdminItemOut(
        id=row.id,
        university_id=university.id,
        university_name=university.name,
        kind=row.kind,
        title=row.title,
        body=row.body,
        latitude=(row.latitude_micro / 1_000_000 if row.latitude_micro is not None else None),
        longitude=(row.longitude_micro / 1_000_000 if row.longitude_micro is not None else None),
        category=_item_category(row),
        is_published=row.is_published,
        created_at=row.created_at,
    )


@router.post("/campus", status_code=201, response_model=CampusCreatedOut)
def create_campus_info(
    payload: CampusIn,
    actor: User = Depends(require_permission("project.write")),
    db: Session = Depends(get_db),
) -> dict:
    university = db.get(University, payload.university_id)
    if university is None:
        raise ApiError(404, "university_not_found", "That university does not exist.")
    if payload.kind not in campus_service.MAP_KINDS | {"info"}:
        raise ApiError(400, "invalid_campus_kind", "Unknown campus item kind.")
    _check_coordinates(payload.latitude_micro, payload.longitude_micro)
    category = _check_category(payload.category)
    row = CampusInfo(
        university_id=university.id,
        kind=payload.kind,
        title=payload.title.strip(),
        body=payload.body,
        latitude_micro=payload.latitude_micro,
        longitude_micro=payload.longitude_micro,
        category=category,
    )
    db.add(row)
    db.flush()
    audit.record(
        db,
        action="campus.item_created",
        actor_user_id=actor.id,
        actor_role_code=_actor_role(actor),
        target_type="campus_info",
        target_id=row.id,
        context={"university_id": university.id, "kind": row.kind, "category": category},
    )
    db.commit()
    return CampusCreatedOut(id=row.id, kind=row.kind, title=row.title)


@router.patch("/campus/{item_id}", response_model=CampusAdminItemOut)
def update_campus_info(
    item_id: int,
    payload: CampusPatchIn,
    actor: User = Depends(require_permission("project.write")),
    db: Session = Depends(get_db),
) -> CampusAdminItemOut:
    row = db.get(CampusInfo, item_id)
    if row is None:
        raise ApiError(404, "campus_item_not_found", "That campus item does not exist.")
    changes = payload.model_dump(exclude_unset=True)
    if "kind" in changes:
        if changes["kind"] not in campus_service.MAP_KINDS | {"info"}:
            raise ApiError(400, "invalid_campus_kind", "Unknown campus item kind.")
        row.kind = changes["kind"]
    if changes.get("title") is not None:
        row.title = changes["title"].strip()
    if "body" in changes:
        row.body = changes["body"] or ""
    if "category" in changes:
        row.category = _check_category(changes["category"])
    if "latitude_micro" in changes or "longitude_micro" in changes:
        lat = changes.get("latitude_micro", row.latitude_micro)
        lng = changes.get("longitude_micro", row.longitude_micro)
        _check_coordinates(lat, lng)
        row.latitude_micro, row.longitude_micro = lat, lng
    if changes.get("is_published") is not None:
        row.is_published = changes["is_published"]
    audit.record(
        db,
        action="campus.item_updated",
        actor_user_id=actor.id,
        actor_role_code=_actor_role(actor),
        target_type="campus_info",
        target_id=row.id,
        context={"fields": sorted(changes)},
    )
    db.commit()
    university = db.get(University, row.university_id)
    return _campus_item_out(row, university)


@router.delete("/campus/{item_id}", response_model=MessageOut)
def delete_campus_info(
    item_id: int,
    actor: User = Depends(require_permission("project.write")),
    db: Session = Depends(get_db),
) -> MessageOut:
    row = db.get(CampusInfo, item_id)
    if row is None:
        raise ApiError(404, "campus_item_not_found", "That campus item does not exist.")
    audit.record(
        db,
        action="campus.item_deleted",
        actor_user_id=actor.id,
        actor_role_code=_actor_role(actor),
        target_type="campus_info",
        target_id=row.id,
        context={"university_id": row.university_id, "title": row.title},
    )
    db.delete(row)
    db.commit()
    return MessageOut(message="Campus item deleted.")


@router.get("/campus/maps", response_model=CampusMapConfigListOut)
def list_campus_maps(
    _actor: User = Depends(require_permission("project.write")),
    db: Session = Depends(get_db),
) -> CampusMapConfigListOut:
    rows = db.execute(
        select(CampusMap, University)
        .join(University, University.id == CampusMap.university_id)
        .order_by(University.name)
    ).all()
    return CampusMapConfigListOut(
        maps=[campus_maps.config_out(config, university) for config, university in rows]
    )


@router.put("/campus/maps/{university_id}", response_model=CampusMapConfigOut)
def save_campus_map(
    university_id: int,
    payload: CampusMapIn,
    actor: User = Depends(require_permission("project.write")),
    db: Session = Depends(get_db),
) -> dict:
    """Create or replace one university's map view (centre, zoom, optional bounds)."""
    university = db.get(University, university_id)
    if university is None:
        raise ApiError(404, "university_not_found", "That university does not exist.")
    config = db.scalar(select(CampusMap).where(CampusMap.university_id == university.id))
    created = config is None
    if config is None:
        config = CampusMap(university_id=university.id)
        db.add(config)
    to_micro = campus_maps.to_micro
    config.center_lat_micro = to_micro(payload.center_lat)
    config.center_lng_micro = to_micro(payload.center_lng)
    config.zoom = payload.zoom
    bounds = payload.bounds
    config.south_micro = to_micro(bounds.south) if bounds else None
    config.west_micro = to_micro(bounds.west) if bounds else None
    config.north_micro = to_micro(bounds.north) if bounds else None
    config.east_micro = to_micro(bounds.east) if bounds else None
    config.updated_by = actor.id
    db.flush()
    audit.record(
        db,
        action="campus.map_created" if created else "campus.map_updated",
        actor_user_id=actor.id,
        actor_role_code=_actor_role(actor),
        target_type="university",
        target_id=university.id,
        context=payload.model_dump(),
    )
    db.commit()
    db.refresh(config)
    return campus_maps.config_out(config, university)


@router.delete("/campus/maps/{university_id}", response_model=MessageOut)
def delete_campus_map(
    university_id: int,
    actor: User = Depends(require_permission("project.write")),
    db: Session = Depends(get_db),
) -> MessageOut:
    """Remove a map view. The university's points stay; its map then fits them."""
    config = db.scalar(select(CampusMap).where(CampusMap.university_id == university_id))
    if config is None:
        raise ApiError(404, "campus_map_not_found", "That university has no map settings.")
    audit.record(
        db,
        action="campus.map_deleted",
        actor_user_id=actor.id,
        actor_role_code=_actor_role(actor),
        target_type="university",
        target_id=university_id,
    )
    db.delete(config)
    db.commit()
    return MessageOut(message="Map settings removed.")


__all__ = ["router"]

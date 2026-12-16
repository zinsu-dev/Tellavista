"""Campus maps: choose a university, then its map (ported from V1 `campus_maps.py`).

Content is data, not code: a university's map points are `CampusInfo` rows with a
map kind, and its map view (centre, zoom, optional bounds) is a `CampusMap` row.
Adding another school's map is an ops task at `/ops/campus`, never a deploy.

What lives here is presentation policy: the category taxonomy (order, labels,
marker colours) and the rules that put a legacy or loosely categorised point under
the category students actually see. Nothing here invents data: a university with
points but no map row gets a view fitted to its points, and one with neither is
not listed.
"""
from __future__ import annotations

import re

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.models.academia import University
from app.models.identity import User
from app.models.ops import CampusInfo, CampusMap
from app.services.academia.campus import MAP_KINDS
from app.services.identity.onboarding import academic_context

# Leaflet default tiles are OpenStreetMap's; their licence requires this credit.
TILE_ATTRIBUTION = "© OpenStreetMap contributors"
DEFAULT_ZOOM = 16
MICRO = 1_000_000

# Order is the order filters appear in. `color` is a marker fill that carries white
# text at >= 4.5:1.
CATEGORIES: list[dict[str, str]] = [
    {"key": "faculty", "label": "Faculties", "color": "#2f5bd3"},
    {"key": "department", "label": "Departments & centres", "color": "#6342c9"},
    {"key": "lecture_hall", "label": "Lecture halls & venues", "color": "#0f7f86"},
    {"key": "library", "label": "Libraries", "color": "#9a4b12"},
    {"key": "laboratory", "label": "Laboratories", "color": "#7a3f9e"},
    {"key": "ict", "label": "ICT & CBT centres", "color": "#126b6b"},
    {"key": "admin", "label": "Administration", "color": "#8a5a0b"},
    {"key": "student_centre", "label": "Student spaces", "color": "#b0306a"},
    {"key": "hostel", "label": "Hostels", "color": "#4b5a8a"},
    {"key": "health", "label": "Health", "color": "#c0322b"},
    {"key": "food", "label": "Food", "color": "#b4470f"},
    {"key": "shopping", "label": "Shops & markets", "color": "#7c4a1e"},
    {"key": "bank", "label": "Banks & ATMs", "color": "#0c7a4b"},
    {"key": "religious", "label": "Worship", "color": "#3c4a5e"},
    {"key": "sports", "label": "Sports", "color": "#2e7d32"},
    {"key": "parking", "label": "Parking", "color": "#3b5b8c"},
    {"key": "gate", "label": "Gates & entrances", "color": "#5b616e"},
    {"key": "landmark", "label": "Other places", "color": "#4a5160"},
]
CATEGORY_INDEX = {c["key"]: c for c in CATEGORIES}
CATEGORY_KEYS = [c["key"] for c in CATEGORIES]
DEFAULT_CATEGORY = "landmark"

# Early spellings (V1's original LASU seed and others) and the V2 campus kinds.
# Mapped rather than migrated so existing rows display correctly with no data change.
LEGACY_CATEGORY_ALIASES = {
    "lecture": "lecture_hall", "healthcare": "health", "medical": "health",
    "commercial": "shopping", "market": "shopping", "general": DEFAULT_CATEGORY,
    "utility": "admin", "administrative": "admin", "administration": "admin",
    "cafeteria": "food", "restaurant": "food", "lab": "laboratory", "labs": "laboratory",
    "student_center": "student_centre", "gates": "gate", "entrance": "gate", "atm": "bank",
    "sport": "sports", "worship": "religious", "hostels": "hostel", "other": DEFAULT_CATEGORY,
    # V2 `CampusInfo.kind` values.
    "hall": "lecture_hall", "building": DEFAULT_CATEGORY, "map": DEFAULT_CATEGORY,
}

# Stored values assigned by a loose heuristic that a clearer name may refine. Any
# other explicit category an admin picks always wins.
_REFINABLE = {"", "general", "department", "lecture", "commercial", "utility",
              "landmark", "other", "building", "map", "hall"}

# First match wins. Word-boundary patterns so "lab" does not match "Collaboration"
# and "school of" beats "library" for "School of Library ... Science".
_NAME_RULES_RAW = [
    ("gate", r"\bgate\b|\bentrance\b"),
    ("parking", r"car ?park|\bparking\b"),
    ("hostel", r"\bhostel|hall of residence|\blodge\b"),
    ("religious", r"mosque|chapel|church|\bcathedral\b"),
    ("bank", r"\bbank\b|\batm\b"),
    ("food", r"cafeteria|canteen|restaurant|eatery|\bbuka\b|food court"),
    ("health", r"health|medical|\bhospital\b|\bpharmacy\b"),
    ("sports", r"sport|\bcourt\b|\bpitch\b|stadium|\bgym\b"),
    ("ict", r"\bict\b|\bcbt\b|computer cent|e-library"),
    ("admin", r"senate|registry|bursary|directorate|post ?graduate school|works and physical"
              r"|liaison|liason|\bsiwes\b|vice.?chancellor"),
    ("faculty", r"^faculty\b|\bfaculty of\b|\bcollege of\b"),
    ("department", r"^department\b|\bdepartment of\b|\bschool of\b|\bcent(re|er) (for|of)\b|institut"),
    ("library", r"librar"),
    ("laboratory", r"\blab\b|laborator"),
    ("lecture_hall", r"lecture|theatre|auditorium|conference|\bhall\b"),
    ("shopping", r"arcade|market|\bshop|\bmall\b"),
    ("student_centre", r"\bhub\b|garden|student union|\bsug\b"),
]
_NAME_RULES = [(key, re.compile(pattern, re.I)) for key, pattern in _NAME_RULES_RAW]


def category_from_name(name: str | None) -> str | None:
    for key, pattern in _NAME_RULES:
        if pattern.search(name or ""):
            return key
    return None


def resolve_category(stored: str | None, name: str | None) -> str:
    """The category a place is shown under.

    An explicit, specific category is respected. Blank or loosely guessed values
    are refined from the place's name, then fall back to their alias, then to
    "Other places".
    """
    raw = (stored or "").strip().lower()
    if raw not in _REFINABLE:
        key = LEGACY_CATEGORY_ALIASES.get(raw, raw)
        if key in CATEGORY_INDEX:
            return key
    from_name = category_from_name(name)
    if from_name:
        return from_name
    key = LEGACY_CATEGORY_ALIASES.get(raw, raw)
    return key if key in CATEGORY_INDEX else DEFAULT_CATEGORY


def row_category(row: CampusInfo) -> str:
    """A map point's category; legacy rows without one are read from their kind."""
    return resolve_category(row.category or row.kind, row.title)


def _degrees(micro: int | None) -> float | None:
    return micro / MICRO if micro is not None else None


def _map_points(db: Session, university_id: int) -> list[CampusInfo]:
    return list(
        db.scalars(
            select(CampusInfo)
            .where(
                CampusInfo.university_id == university_id,
                CampusInfo.is_published.is_(True),
                CampusInfo.kind.in_(sorted(MAP_KINDS)),
            )
            .order_by(func.lower(CampusInfo.title), CampusInfo.id)
        ).all()
    )


def _located(rows: list[CampusInfo]) -> list[CampusInfo]:
    return [r for r in rows if r.latitude_micro is not None and r.longitude_micro is not None]


def own_university(db: Session, user: User) -> University | None:
    """The student's university, resolved the same way `GET /me/campus` does."""
    name = academic_context(db, user).get("university")
    if not name:
        return None
    return db.scalar(select(University).where(or_(University.name == name, University.slug == name)))


def list_universities(db: Session, user: User) -> dict:
    """Active universities with published map points or a map view: mapped first, A-Z."""
    counts = dict(
        db.execute(
            select(CampusInfo.university_id, func.count(CampusInfo.id))
            .where(CampusInfo.is_published.is_(True), CampusInfo.kind.in_(sorted(MAP_KINDS)))
            .group_by(CampusInfo.university_id)
        ).all()
    )
    located = set(
        db.scalars(
            select(CampusInfo.university_id)
            .where(
                CampusInfo.is_published.is_(True),
                CampusInfo.kind.in_(sorted(MAP_KINDS)),
                CampusInfo.latitude_micro.is_not(None),
                CampusInfo.longitude_micro.is_not(None),
            )
            .distinct()
        ).all()
    )
    configured = set(db.scalars(select(CampusMap.university_id)).all())
    ids = set(counts) | configured
    if not ids:
        rows: list[University] = []
    else:
        rows = list(
            db.scalars(
                select(University).where(University.id.in_(ids), University.active.is_(True))
            ).all()
        )
    cards = [
        {
            "id": u.id,
            "name": u.name,
            "short_name": u.short_name,
            "has_map": u.id in configured or u.id in located,
            "location_count": int(counts.get(u.id, 0)),
        }
        for u in rows
    ]
    cards.sort(key=lambda c: (not c["has_map"], c["name"].lower()))
    own = own_university(db, user)
    default_id = own.id if own is not None and any(c["id"] == own.id for c in cards) else None
    return {"universities": cards, "default_university_id": default_id}


def find_university(db: Session, university_id: int) -> University | None:
    university = db.get(University, university_id)
    if university is None or not university.active:
        return None
    return university


def _map_view(config: CampusMap | None, located: list[CampusInfo]) -> dict | None:
    bounds = None
    if config is not None and None not in (
        config.south_micro, config.west_micro, config.north_micro, config.east_micro
    ):
        bounds = {
            "south": _degrees(config.south_micro),
            "west": _degrees(config.west_micro),
            "north": _degrees(config.north_micro),
            "east": _degrees(config.east_micro),
        }
    elif located:
        lats = [r.latitude_micro for r in located]
        lngs = [r.longitude_micro for r in located]
        bounds = {
            "south": _degrees(min(lats)),
            "west": _degrees(min(lngs)),
            "north": _degrees(max(lats)),
            "east": _degrees(max(lngs)),
        }
    if config is not None:
        return {
            "center_lat": _degrees(config.center_lat_micro),
            "center_lng": _degrees(config.center_lng_micro),
            "zoom": config.zoom,
            "bounds": bounds,
            "tile_attribution": TILE_ATTRIBUTION,
        }
    if bounds is None:
        return None
    return {
        "center_lat": (bounds["south"] + bounds["north"]) / 2,
        "center_lng": (bounds["west"] + bounds["east"]) / 2,
        "zoom": DEFAULT_ZOOM,
        "bounds": bounds,
        "tile_attribution": TILE_ATTRIBUTION,
    }


def build_map(db: Session, university: University, category: str | None = None) -> dict:
    """One university's map view, the categories it uses and its (filtered) points.

    `categories` always describes the whole university, so a filter never hides
    the other choices; an unknown category filter simply matches nothing.
    """
    rows = _map_points(db, university.id)
    config = db.scalar(select(CampusMap).where(CampusMap.university_id == university.id))
    keyed = [(row, row_category(row)) for row in rows]
    present = {key for _row, key in keyed}
    wanted = (category or "").strip().lower() or None
    return {
        "university": {"id": university.id, "name": university.name},
        "map": _map_view(config, _located(rows)),
        "categories": [key for key in CATEGORY_KEYS if key in present],
        "locations": [
            {
                "id": row.id,
                "title": row.title,
                "category": key,
                "body": (row.body or "").strip() or None,
                "latitude": _degrees(row.latitude_micro),
                "longitude": _degrees(row.longitude_micro),
            }
            for row, key in keyed
            if wanted is None or key == wanted
        ],
    }


def config_out(config: CampusMap, university: University) -> dict:
    bounds = None
    if None not in (config.south_micro, config.west_micro, config.north_micro, config.east_micro):
        bounds = {
            "south": _degrees(config.south_micro),
            "west": _degrees(config.west_micro),
            "north": _degrees(config.north_micro),
            "east": _degrees(config.east_micro),
        }
    return {
        "university_id": university.id,
        "university_name": university.name,
        "center_lat": _degrees(config.center_lat_micro),
        "center_lng": _degrees(config.center_lng_micro),
        "zoom": config.zoom,
        "bounds": bounds,
        "updated_at": config.updated_at,
    }


def to_micro(value: float) -> int:
    return round(value * MICRO)


__all__ = [
    "CATEGORIES",
    "CATEGORY_INDEX",
    "CATEGORY_KEYS",
    "DEFAULT_CATEGORY",
    "TILE_ATTRIBUTION",
    "build_map",
    "category_from_name",
    "config_out",
    "find_university",
    "list_universities",
    "own_university",
    "resolve_category",
    "row_category",
    "to_micro",
]

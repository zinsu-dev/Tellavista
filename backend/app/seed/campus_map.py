"""V1's live campus-map data, ported to V2. Idempotent, and safe to re-run.

* University of Abuja: the dataset file `data/campus_maps/university-of-abuja.json`
  (copied unchanged from V1). Its places have real lat/lng, fitted to OpenStreetMap;
  the file records the method and how to correct a position. It becomes a
  `CampusMap` view (centre, zoom) plus one `CampusInfo` map point per place.
* Lagos State University: the 52 landmarks V1's `seed_campus_map.py` moved out of
  the old map template, verbatim. No map view is written for LASU (V1 had none);
  its map fits its points.

Points are matched on (university, title), so a re-run fills gaps and never
duplicates or overwrites a point an operator has since edited. Universities are
created if missing, with V1's slug and short name.
"""
from __future__ import annotations

import json
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.academia import University
from app.models.ops import CampusInfo, CampusMap
from app.services.academia.campus_maps import DEFAULT_CATEGORY, category_from_name, to_micro

DATA_DIR = Path(__file__).resolve().parent / "data" / "campus_maps"
ABUJA_FILE = DATA_DIR / "university-of-abuja.json"
SEED_KIND = "map"
# V1 marked partly legible names/positions with `verify: true` and showed a note.
VERIFY_NOTE = "Name or position still to be confirmed."

# (name, lat, lng) -- verbatim from V1 scripts/seed/seed_campus_map.py LASU_LOCATIONS.
LASU_LOCATIONS: list[tuple[str, float, float]] = [
    ("Aderemi Makanjuola Lecture Theatre", 6.466381, 3.201246),
    ("Agriculture Society Building", 6.469889, 3.200425),
    ("Abisogun Leigh Science Building", 6.467138, 3.199167),
    ("Arcade (Student Commercial Hub)", 6.465718, 3.203115),
    ("Bank Arena", 6.464388, 3.204019),
    ("Bola Ahmed Tinubu Science Complex", 6.466131, 3.200286),
    ("CBT Center (Exam Hall)", 6.475192, 3.201302),
    ("Central industrial liason unit (A.K.A) SIWES", 6.464279, 3.200211),
    ("Centre for environmental studies and substanable Development (CESSED)", 6.465832, 3.201125),
    ("Centre of General Nigerian Studies (C.G.N.S)", 6.464905, 3.200186),
    ("Chapel Of Light", 6.464979, 3.198642),
    ("Cheif S.L. Edu Lecture Hall", 6.468023, 3.200031),
    ("Department Of Fisheries Lagos State University", 6.470422, 3.200270),
    ("Directorate of Sandwich Degree Program", 6.470616, 3.201238),
    ("Economics Hall", 6.475243, 3.199060),
    ("Faculty of Arts", 6.465115, 3.201104),
    ("Faculty of Education", 6.472996, 3.199889),
    ("Faculty of Computing and information Technology", 6.473991, 3.199653),
    ("Faculty of Law", 6.467394, 3.202010),
    ("Faculty of Management Sciences", 6.475661, 3.199942),
    ("Open and Distance Learning and Research Institution", 6.474928, 3.200071),
    ("Faculty of Sciences", 6.467837, 3.200798),
    ("Faculty of Social Sciences", 6.475243, 3.199060),
    ("Femi Gbajabiamila Conference Centre", 6.474624, 3.199331),
    ("Health Center", 6.465443, 3.202018),
    ("Hussam okoya Sports Complex", 6.468703, 3.203875),
    ("ICT Building", 6.468753, 3.201230),
    ("Innovation Hub", 6.465718, 3.200538),
    ("Lasu Centre Library", 6.471904, 3.201474),
    ("Lasu Radio", 6.472373, 3.199653),
    ("LASU Central Mosque", 6.465425, 3.200015),
    ("Lasu Football Pitch", 6.467892, 3.203102),
    ("Law Clinic", 6.466861, 3.202268),
    ("Love Garden", 6.469094, 3.200508),
    ("Main Auditorium", 6.473108, 3.201887),
    ("Main Library", 6.464857, 3.200701),
    ("Mass Communication Lecture Hall", 6.472277, 3.200154),
    ("MBA Hall", 6.468553, 3.200275),
    ("Physics Lab", 6.465115, 3.201104),
    ("Post Graduate School", 6.468391, 3.201227),
    ("Primary Health Center", 6.466038, 3.202061),
    ("School of Library, Archival and information Science", 6.464433, 3.200205),
    ("School of Transport and Logistics", 6.474193, 3.198038),
    ("Science Complex", 6.466573, 3.200165),
    ("Science Library", 6.464526, 3.199186),
    ("Science Market", 6.468047, 3.199285),
    ("Sciences Laboratory", 6.467114, 3.199851),
    ("Senate Building", 6.471272, 3.199924),
    ("Shobowale Benson Hall", 6.467796, 3.200227),
    ("Sports Center", 6.469750, 3.202550),
    ("Tetfund 2019/2020 annual intervention", 6.465070, 3.202305),
    ("Works and Physical Planning Department", 6.464092, 3.200205),
]


def load_abuja() -> dict:
    with ABUJA_FILE.open(encoding="utf-8") as fh:
        return json.load(fh)


def _university(db: Session, name: str, slug: str, short_name: str) -> tuple[University, int]:
    university = db.scalar(select(University).where(University.name == name))
    created = 0
    if university is None:
        university = db.scalar(select(University).where(University.slug == slug))
    if university is None:
        university = University(name=name, slug=slug, short_name=short_name)
        db.add(university)
        db.flush()
        created = 1
    elif not university.short_name:
        university.short_name = short_name
    return university, created


def _add_point(
    db: Session,
    university: University,
    *,
    title: str,
    category: str,
    body: str,
    lat: float,
    lng: float,
) -> int:
    exists = db.scalar(
        select(CampusInfo.id).where(
            CampusInfo.university_id == university.id, CampusInfo.title == title
        )
    )
    if exists is not None:
        return 0
    db.add(
        CampusInfo(
            university_id=university.id,
            kind=SEED_KIND,
            title=title,
            body=body,
            category=category,
            latitude_micro=to_micro(lat),
            longitude_micro=to_micro(lng),
            is_published=True,
        )
    )
    return 1


def seed(db: Session) -> dict[str, int]:
    """Write the V1 campus maps. Returns what was created on this run."""
    counts = {"universities": 0, "maps": 0, "locations": 0}

    data = load_abuja()
    abuja, created = _university(
        db, data["university"], "university-of-abuja", data.get("short_name") or "UniAbuja"
    )
    counts["universities"] += created
    campus = data["campuses"][0]
    if db.scalar(select(CampusMap.id).where(CampusMap.university_id == abuja.id)) is None:
        lat, lng = campus["center"]
        db.add(
            CampusMap(
                university_id=abuja.id,
                center_lat_micro=to_micro(lat),
                center_lng_micro=to_micro(lng),
                zoom=int(campus.get("zoom") or 16),
            )
        )
        counts["maps"] += 1
    for place in campus.get("places") or []:
        body = (place.get("description") or "").strip()
        if place.get("verify"):
            body = f"{body} {VERIFY_NOTE}".strip()
        counts["locations"] += _add_point(
            db,
            abuja,
            title=place["name"],
            category=place["category"],
            body=body,
            lat=place["lat"],
            lng=place["lng"],
        )

    lasu, created = _university(db, "Lagos State University", "lagos-state-university", "LASU")
    counts["universities"] += created
    for name, lat, lng in LASU_LOCATIONS:
        counts["locations"] += _add_point(
            db,
            lasu,
            title=name,
            category=category_from_name(name) or DEFAULT_CATEGORY,
            body="",
            lat=lat,
            lng=lng,
        )

    db.flush()
    return counts


__all__ = ["ABUJA_FILE", "LASU_LOCATIONS", "load_abuja", "seed"]

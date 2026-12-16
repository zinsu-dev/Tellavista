"""Campus maps: choose a university, then its map (ported from V1 tests/test_campus_map.py).

V1 rendered pages; V2 serves the same data as JSON, so the page assertions become
contract assertions on `/v1/campus/...`. The category rules and the University of
Abuja dataset checks are kept as they were.
"""
from __future__ import annotations

import re

import pytest
from factories import make_ops, make_user, unique
from sqlalchemy import func, select

from app.core.security import create_access_token
from app.models.academia import University
from app.models.admin import AuditLog
from app.models.ops import CampusInfo, CampusMap
from app.seed import campus_map as campus_seed
from app.services.academia import campus_maps


def _headers(user) -> dict:
    return {"Authorization": f"Bearer {create_access_token(user.id, user.role.code if user.role else None)}"}


def _micro(value: float) -> int:
    return round(value * 1_000_000)


def _point(university, title, category=None, *, kind="map", lat=None, lng=None, body="", published=True):
    return CampusInfo(
        university_id=university.id,
        kind=kind,
        title=title,
        category=category,
        body=body,
        latitude_micro=_micro(lat) if lat is not None else None,
        longitude_micro=_micro(lng) if lng is not None else None,
        is_published=published,
    )


@pytest.fixture
def campus_data(api):
    """LASU with points and a map view, UNILAG with info only, one inactive school."""
    _client, db = api
    lasu = University(name="Lagos State University", slug="lagos-state-university", short_name="LASU")
    unilag = University(name="University of Lagos", slug="university-of-lagos", short_name="UNILAG")
    hidden = University(name="Retired University", slug="retired-university", active=False)
    db.add_all([lasu, unilag, hidden])
    db.flush()
    db.add(CampusMap(university_id=lasu.id, center_lat_micro=6_470_000, center_lng_micro=3_200_000, zoom=16))
    db.add_all([
        _point(lasu, "Faculty of Sciences", "faculty", lat=6.4678, lng=3.2008),
        _point(lasu, "School of Library, Archival and information Science", "department",
               lat=6.4644, lng=3.2002),
        _point(lasu, "Physics Lab", "department", lat=6.4651, lng=3.2011),
        _point(lasu, "Senate Building", "general", lat=6.4712, lng=3.1999,
               body="Registry and the Vice-Chancellor's office."),
        _point(lasu, "Old Kiosk", "general", lat=6.466, lng=3.201, published=False),
        _point(lasu, "Exam timetable", kind="info", body="Not a map point."),
        _point(unilag, "Freshers' guide", kind="info", body="Info only."),
        _point(hidden, "Hidden Gate", "gate", lat=1.0, lng=1.0),
    ])
    db.flush()
    return {"lasu": lasu, "unilag": unilag, "hidden": hidden}


def test_picker_lists_universities_with_maps(api, campus_data) -> None:
    client, db = api
    response = client.get("/v1/campus/universities", headers=_headers(make_user(db)))
    assert response.status_code == 200, response.text
    body = response.json()
    names = [u["name"] for u in body["universities"]]
    assert names == ["Lagos State University"]  # UNILAG has info only; inactive is hidden
    lasu = body["universities"][0]
    assert lasu == {
        "id": campus_data["lasu"].id,
        "name": "Lagos State University",
        "short_name": "LASU",
        "has_map": True,
        "location_count": 4,  # unpublished and info rows not counted
    }
    assert body["default_university_id"] is None


def test_picker_defaults_to_the_students_own_university(api, campus_data) -> None:
    client, db = api
    student = make_user(db, university="Lagos State University")
    body = client.get("/v1/campus/universities", headers=_headers(student)).json()
    assert body["default_university_id"] == campus_data["lasu"].id

    elsewhere = make_user(db, university="University of Lagos")  # not mapped
    body = client.get("/v1/campus/universities", headers=_headers(elsewhere)).json()
    assert body["default_university_id"] is None


def test_mapped_universities_sort_first(api, campus_data) -> None:
    client, db = api
    aaa = University(name="Aaa University", slug=unique("aaa"))
    db.add(aaa)
    db.flush()
    db.add(_point(aaa, "Notice board", "landmark"))  # a point without coordinates
    db.flush()
    body = client.get("/v1/campus/universities", headers=_headers(make_user(db))).json()
    assert [u["name"] for u in body["universities"]] == ["Lagos State University", "Aaa University"]
    assert body["universities"][1]["has_map"] is False


def test_lasu_map_has_view_points_and_categories(api, campus_data) -> None:
    client, db = api
    lasu = campus_data["lasu"]
    response = client.get(f"/v1/campus/universities/{lasu.id}/map", headers=_headers(make_user(db)))
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["university"] == {"id": lasu.id, "name": "Lagos State University"}
    assert data["map"]["center_lat"] == 6.47 and data["map"]["center_lng"] == 3.2
    assert data["map"]["zoom"] == 16
    assert "OpenStreetMap" in data["map"]["tile_attribution"]
    # No configured bounds: they fit the published points.
    assert data["map"]["bounds"] == {"south": 6.4644, "west": 3.1999, "north": 6.4712, "east": 3.2011}
    places = {p["title"]: p for p in data["locations"]}
    assert "Old Kiosk" not in places and "Exam timetable" not in places
    # Legacy loose categories are refined from the place's name.
    assert places["School of Library, Archival and information Science"]["category"] == "department"
    assert places["Physics Lab"]["category"] == "laboratory"
    assert places["Senate Building"]["category"] == "admin"
    assert places["Senate Building"]["body"].startswith("Registry")
    assert places["Physics Lab"]["body"] is None
    assert isinstance(places["Physics Lab"]["latitude"], float)
    assert data["categories"] == ["faculty", "department", "laboratory", "admin"]
    assert [p["title"] for p in data["locations"]] == sorted(places, key=str.lower)


def test_category_filter_keeps_every_category_listed(api, campus_data) -> None:
    client, db = api
    lasu = campus_data["lasu"]
    headers = _headers(make_user(db))
    data = client.get(f"/v1/campus/universities/{lasu.id}/map?category=laboratory", headers=headers).json()
    assert [p["title"] for p in data["locations"]] == ["Physics Lab"]
    assert data["categories"] == ["faculty", "department", "laboratory", "admin"]
    none = client.get(f"/v1/campus/universities/{lasu.id}/map?category=nonsense", headers=headers).json()
    assert none["locations"] == []


def test_university_without_points_has_no_map(api, campus_data) -> None:
    client, db = api
    unilag = campus_data["unilag"]
    data = client.get(f"/v1/campus/universities/{unilag.id}/map", headers=_headers(make_user(db))).json()
    assert data == {
        "university": {"id": unilag.id, "name": "University of Lagos"},
        "map": None,
        "categories": [],
        "locations": [],
    }


def test_points_without_a_view_get_a_fitted_map(api) -> None:
    client, db = api
    uni = University(name=unique("Fitted University"), slug=unique("fitted"))
    db.add(uni)
    db.flush()
    db.add_all([
        _point(uni, "Main Gate", None, lat=10.0, lng=20.0),
        _point(uni, "Library", "library", lat=10.2, lng=20.4),
    ])
    db.flush()
    data = client.get(f"/v1/campus/universities/{uni.id}/map", headers=_headers(make_user(db))).json()
    assert data["map"]["center_lat"] == pytest.approx(10.1)
    assert data["map"]["center_lng"] == pytest.approx(20.2)
    assert data["map"]["zoom"] == campus_maps.DEFAULT_ZOOM
    categories = {p["title"]: p["category"] for p in data["locations"]}
    assert categories == {"Main Gate": "gate", "Library": "library"}


def test_unknown_and_inactive_universities_404(api, campus_data) -> None:
    client, db = api
    headers = _headers(make_user(db))
    for uid in (999_999, campus_data["hidden"].id):
        response = client.get(f"/v1/campus/universities/{uid}/map", headers=headers)
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "campus_map_not_found"


def test_map_requires_sign_in(api, campus_data) -> None:
    client, _db = api
    assert client.get("/v1/campus/universities").status_code == 401
    assert client.get(f"/v1/campus/universities/{campus_data['lasu'].id}/map").status_code == 401
    assert client.get("/v1/campus/categories").status_code == 401


def test_categories_endpoint_lists_the_taxonomy(api) -> None:
    client, db = api
    body = client.get("/v1/campus/categories", headers=_headers(make_user(db))).json()
    assert [c["key"] for c in body["categories"]] == campus_maps.CATEGORY_KEYS
    assert body["categories"][0] == {"key": "faculty", "label": "Faculties", "color": "#2f5bd3"}


def test_legacy_me_campus_still_works(api, campus_data) -> None:
    client, db = api
    student = make_user(db, university="Lagos State University")
    data = client.get("/v1/me/campus", headers=_headers(student)).json()
    assert data["university"]["name"] == "Lagos State University"
    assert {i["title"] for i in data["info"]} == {"Exam timetable"}
    assert len(data["map"]) == 4


@pytest.mark.parametrize("stored,name,expected", [
    ("department", "School of Library, Archival and information Science", "department"),
    ("department", "Lasu Centre Library", "library"),
    ("department", "Sciences Laboratory", "laboratory"),
    ("general", "LASU Central Mosque", "religious"),
    ("commercial", "Arcade (Student Commercial Hub)", "shopping"),
    ("lecture", "Main Auditorium", "lecture_hall"),
    ("healthcare", "Primary Health Center", "health"),
    ("general", "Law Clinic", "landmark"),          # a law clinic is not a health centre
    ("general", "Collaboration Space", "landmark"),  # "lab" must not match inside a word
    ("hostel", "Senate Building", "hostel"),        # an explicit admin choice always wins
    (None, "Main Gate", "gate"),
    ("nonsense", "Somewhere", "landmark"),
    # V2 campus kinds used as a fallback for rows written before categories.
    ("library", "Main reading room", "library"),
    ("hall", "Hall of residence A", "hostel"),
    ("hall", "Big Room", "lecture_hall"),
    ("building", "Unnamed block", "landmark"),
])
def test_resolve_category(stored, name, expected) -> None:
    assert campus_maps.resolve_category(stored, name) == expected


def test_every_category_has_display_fields() -> None:
    for c in campus_maps.CATEGORIES:
        assert c["label"] and c["key"]
        assert re.fullmatch(r"#[0-9a-f]{6}", c["color"])


# ── Ops: map settings and points ────────────────────────────────────────────


def test_ops_save_and_remove_a_map_view_is_audited(api, campus_data) -> None:
    client, db = api
    ops = make_ops(db)
    unilag = campus_data["unilag"]
    body = {"center_lat": 6.5158, "center_lng": 3.3898, "zoom": 17,
            "bounds": {"south": 6.51, "west": 3.38, "north": 6.52, "east": 3.40}}
    saved = client.put(f"/v1/ops/campus/maps/{unilag.id}", json=body, headers=_headers(ops))
    assert saved.status_code == 200, saved.text
    assert saved.json()["bounds"] == body["bounds"] and saved.json()["zoom"] == 17

    again = client.put(f"/v1/ops/campus/maps/{unilag.id}", json={**body, "bounds": None, "zoom": 15},
                       headers=_headers(ops))
    assert again.json()["bounds"] is None
    count = select(func.count()).select_from(CampusMap).where(CampusMap.university_id == unilag.id)
    assert db.scalar(count) == 1

    listed = client.get("/v1/ops/campus/maps", headers=_headers(ops)).json()["maps"]
    assert {m["university_name"] for m in listed} == {"Lagos State University", "University of Lagos"}

    # A university with a map view is listed for students even before it has points.
    students = client.get("/v1/campus/universities", headers=_headers(make_user(db))).json()
    unilag_card = next(u for u in students["universities"] if u["id"] == unilag.id)
    assert unilag_card["has_map"] is True and unilag_card["location_count"] == 0

    removed = client.delete(f"/v1/ops/campus/maps/{unilag.id}", headers=_headers(ops))
    assert removed.status_code == 200
    assert client.delete(f"/v1/ops/campus/maps/{unilag.id}", headers=_headers(ops)).status_code == 404

    actions = set(db.scalars(select(AuditLog.action).where(AuditLog.target_id == str(unilag.id))).all())
    assert {"campus.map_created", "campus.map_updated", "campus.map_deleted"} <= actions


def test_ops_map_view_is_validated_and_staff_only(api, campus_data) -> None:
    client, db = api
    ops = make_ops(db)
    lasu = campus_data["lasu"]
    bad = {"center_lat": 6.5, "center_lng": 3.3, "zoom": 16,
           "bounds": {"south": 6.6, "west": 3.2, "north": 6.4, "east": 3.4}}
    assert client.put(f"/v1/ops/campus/maps/{lasu.id}", json=bad, headers=_headers(ops)).status_code == 422
    assert client.put(f"/v1/ops/campus/maps/{lasu.id}", json={"center_lat": 91, "center_lng": 0},
                      headers=_headers(ops)).status_code == 422
    assert client.put("/v1/ops/campus/maps/999999", json={"center_lat": 1, "center_lng": 1},
                      headers=_headers(ops)).status_code == 404
    student = make_user(db)
    assert client.put(f"/v1/ops/campus/maps/{lasu.id}", json={"center_lat": 1, "center_lng": 1},
                      headers=_headers(student)).status_code == 403
    assert client.get("/v1/ops/campus/maps", headers=_headers(student)).status_code == 403


def test_ops_create_edit_and_delete_a_point(api, campus_data) -> None:
    client, db = api
    ops = make_ops(db)
    lasu = campus_data["lasu"]
    created = client.post("/v1/ops/campus", json={
        "university_id": lasu.id, "kind": "map", "title": "New Cafeteria", "category": "food",
        "latitude_micro": 6_466_000, "longitude_micro": 3_201_000,
    }, headers=_headers(ops))
    assert created.status_code == 201, created.text
    item_id = created.json()["id"]

    assert client.post("/v1/ops/campus", json={
        "university_id": lasu.id, "kind": "map", "title": "Bad", "category": "spaceport",
    }, headers=_headers(ops)).json()["error"]["code"] == "invalid_campus_category"
    assert client.post("/v1/ops/campus", json={
        "university_id": lasu.id, "kind": "map", "title": "Half", "latitude_micro": 1,
    }, headers=_headers(ops)).json()["error"]["code"] == "invalid_campus_coordinates"

    patched = client.patch(f"/v1/ops/campus/{item_id}", json={"category": "shopping", "is_published": False},
                           headers=_headers(ops))
    assert patched.status_code == 200, patched.text
    assert patched.json()["category"] == "shopping" and patched.json()["is_published"] is False
    student_headers = _headers(make_user(db))
    student_view = client.get(f"/v1/campus/universities/{lasu.id}/map", headers=student_headers).json()
    assert "New Cafeteria" not in {p["title"] for p in student_view["locations"]}

    moved = client.patch(f"/v1/ops/campus/{item_id}", json={"latitude_micro": None, "longitude_micro": None},
                         headers=_headers(ops))
    assert moved.json()["latitude"] is None

    listed = client.get(f"/v1/ops/campus?university_id={lasu.id}", headers=_headers(ops)).json()["items"]
    row = next(r for r in listed if r["id"] == item_id)
    assert row["category"] == "shopping"
    assert next(r for r in listed if r["title"] == "Exam timetable")["category"] is None

    assert client.delete(f"/v1/ops/campus/{item_id}", headers=_headers(ops)).status_code == 200
    assert db.get(CampusInfo, item_id) is None
    assert client.patch(f"/v1/ops/campus/{item_id}", json={"title": "Gone"},
                        headers=_headers(ops)).status_code == 404

    actions = set(db.scalars(select(AuditLog.action).where(AuditLog.target_id == str(item_id))).all())
    assert {"campus.item_created", "campus.item_updated", "campus.item_deleted"} <= actions
    student = make_user(db)
    assert client.delete(f"/v1/ops/campus/{item_id}", headers=_headers(student)).status_code == 403


# ── University of Abuja: V1's dataset, seeded ───────────────────────────────

# University of Abuja's campus outline in OpenStreetMap (way 1133000152), padded a little.
ABUJA_BBOX = (8.970, 7.166, 8.987, 7.188)


def _abuja_places() -> list[dict]:
    return campus_seed.load_abuja()["campuses"][0]["places"]


def test_abuja_dataset_has_real_coordinates_on_campus() -> None:
    places = _abuja_places()
    ids = [p["id"] for p in places]
    assert len(ids) == len(set(ids))
    assert len({p["name"] for p in places}) == len(places)  # the seed matches on title
    s, w, n, e = ABUJA_BBOX
    for p in places:
        assert s <= p["lat"] <= n and w <= p["lng"] <= e, p["id"]
        assert campus_maps.resolve_category(p["category"], p["name"]) == p["category"], p["id"]
        for lat, lng in p.get("outline") or []:
            assert s <= lat <= n and w <= lng <= e, p["id"]
    names = {p["name"] for p in places}
    # Faculties that are not on the reference plan must not be invented.
    for missing in ("Faculty of Medicine", "Faculty of Pharmaceutical Sciences"):
        assert missing not in names


def test_abuja_layout_matches_reference_plan() -> None:
    """Relative positions read off the plan survive the move onto real coordinates."""
    p = {x["id"]: x for x in _abuja_places()}
    assert p["main-road"]["lat"] > p["central-admin"]["lat"]
    assert p["main-road"]["lng"] > p["central-admin"]["lng"]
    assert p["faculty-of-agriculture"]["lat"] > p["faculty-of-arts"]["lat"]
    assert p["faculty-of-agriculture"]["lng"] < p["faculty-of-arts"]["lng"]
    assert p["faculty-of-engineering"]["lat"] > p["female-hostel"]["lat"] or \
        p["faculty-of-engineering"]["lng"] < p["female-hostel"]["lng"]
    assert p["garden"]["lat"] < p["central-admin"]["lat"]


def test_seed_is_idempotent_and_abuja_uses_the_live_map(api) -> None:
    client, db = api
    first = campus_seed.seed(db)
    assert first == {"universities": 2, "maps": 1,
                     "locations": len(_abuja_places()) + len(campus_seed.LASU_LOCATIONS)}
    second = campus_seed.seed(db)
    assert second == {"universities": 0, "maps": 0, "locations": 0}

    abuja = db.scalar(select(University).where(University.name == "University of Abuja"))
    assert abuja.slug == "university-of-abuja" and abuja.short_name == "UniAbuja"
    headers = _headers(make_user(db, university="University of Abuja"))

    picker = client.get("/v1/campus/universities", headers=headers).json()
    assert picker["default_university_id"] == abuja.id
    card = next(u for u in picker["universities"] if u["id"] == abuja.id)
    assert card["has_map"] is True and card["location_count"] == len(_abuja_places())
    lasu_card = next(u for u in picker["universities"] if u["short_name"] == "LASU")
    assert lasu_card["location_count"] == 52

    data = client.get(f"/v1/campus/universities/{abuja.id}/map", headers=headers).json()
    assert data["map"]["center_lat"] == pytest.approx(8.9785, abs=0.002)
    assert data["map"]["center_lng"] == pytest.approx(7.1792, abs=0.002)
    assert data["map"]["zoom"] == 16
    s, w, n, e = ABUJA_BBOX
    bounds = data["map"]["bounds"]
    assert s <= bounds["south"] < bounds["north"] <= n and w <= bounds["west"] < bounds["east"] <= e
    places = {p["title"]: p for p in data["locations"]}
    assert places["Faculty of Science"]["category"] == "faculty"
    assert places["Central Administration"]["category"] == "admin"
    assert places["Park"]["body"].endswith(campus_seed.VERIFY_NOTE)
    assert campus_seed.VERIFY_NOTE not in (places["Faculty of Law"]["body"] or "")
    assert "faculty" in data["categories"] and "hostel" in data["categories"]
    assert "health" not in data["categories"]


def test_seed_keeps_an_existing_university_and_operator_edits(api) -> None:
    _client, db = api
    existing = University(name="University of Abuja", slug="uniabuja-existing")
    db.add(existing)
    db.flush()
    db.add(_point(existing, "Faculty of Science", "faculty", lat=8.98, lng=7.18, body="Edited by ops."))
    db.flush()
    campus_seed.seed(db)
    count = select(func.count()).select_from(University).where(University.name == "University of Abuja")
    assert db.scalar(count) == 1
    assert existing.short_name == "UniAbuja"
    row = db.scalar(select(CampusInfo).where(CampusInfo.university_id == existing.id,
                                             CampusInfo.title == "Faculty of Science"))
    assert row.body == "Edited by ops."

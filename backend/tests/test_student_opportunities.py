"""Discover (verified student opportunities), ported from V1's
tests/test_student_opportunities.py: deadline status, visibility and verification
rules, search, save / I-applied / report, "mine", the archive, http(s)-only links,
the ops create/verify/publish guards with their audit rows, and the idempotent seed.
"""
from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest
from factories import make_ops, make_user
from sqlalchemy import select

from app.core.security import create_access_token
from app.models.admin import AuditLog
from app.models.discover import (
    StudentOpportunity,
    StudentOpportunityApplication,
    StudentOpportunityReport,
    StudentOpportunitySave,
)
from app.seed import student_opportunities as seed
from app.services.discover import catalog

TODAY = date(2026, 11, 16)


def _headers(user) -> dict:
    return {
        "Authorization": f"Bearer {create_access_token(user.id, user.role.code if user.role else None)}"
    }


def _opp(**kw) -> StudentOpportunity:
    now = datetime.now(UTC)
    base = dict(
        slug="org-thing",
        title="Thing",
        organization="Org",
        category="scholarship",
        location_scope="nigeria",
        verification_status="verified",
        is_published=True,
        featured=False,
        is_rolling=False,
        is_partner=False,
        manually_closed=False,
        is_archived=False,
        application_url="https://example.org/apply",
        source_url="https://example.org/news",
        deadline=catalog.today_wat() + timedelta(days=30),
        verified_at=now,
        last_checked_at=now,
        published_at=now,
    )
    base.update(kw)
    return StudentOpportunity(**base)


def _add(db, **kw) -> StudentOpportunity:
    row = _opp(**kw)
    db.add(row)
    db.flush()
    return row


# ---------------------------------------------------------------- pure status logic


@pytest.mark.parametrize(
    ("offset", "key"),
    [
        (30, "open"),
        (8, "open"),
        (7, "closing_soon"),
        (1, "closing_soon"),
        (0, "closing_soon"),
        (-1, "closed"),
    ],
)
def test_compute_status_from_deadline(offset: int, key: str) -> None:
    opp = _opp(deadline=TODAY + timedelta(days=offset))
    assert catalog.compute_status(opp, today=TODAY) == key


def test_upcoming_manual_close_archive_and_rolling() -> None:
    upcoming = _opp(opens_at=TODAY + timedelta(days=5))
    assert catalog.compute_status(upcoming, today=TODAY) == "upcoming"
    assert catalog.public_status(upcoming, today=TODAY) == "open"
    assert catalog.compute_status(_opp(manually_closed=True), today=TODAY) == "closed"
    assert catalog.compute_status(_opp(is_archived=True), today=TODAY) == "closed"
    assert catalog.compute_status(_opp(deadline=None, is_rolling=True), today=TODAY) == "open"


def test_search_matches_title_org_tags_and_plurals() -> None:
    o = _opp(
        title="Campus Ambassador Programme",
        organization="Cowrywise",
        category="campus_ambassador",
        disciplines=["finance", "marketing"],
        tags=["fintech", "LASU"],
    )
    assert catalog.matches_search(o, "campus ambassador")
    assert catalog.matches_search(o, "cowrywise finance")
    assert catalog.matches_search(o, "lasu")
    assert catalog.matches_search(o, "ambassadors")
    assert not catalog.matches_search(o, "hackathon")


@pytest.mark.parametrize(
    "url",
    [
        "javascript:alert(1)",
        "ftp://nope.example",
        "/relative",
        "data:text/html,x",
        "https://",
        "https://a b.org",
    ],
)
def test_only_http_and_https_links_are_accepted(url: str) -> None:
    assert catalog.safe_external_url(url) is None


def test_http_links_pass() -> None:
    assert catalog.safe_external_url(" https://ok.example.org/a?b=1 ") == "https://ok.example.org/a?b=1"
    assert catalog.safe_external_url("http://ok.example.org") == "http://ok.example.org"


# ---------------------------------------------------------------- student routes


def test_feed_hides_unverified_unpublished_closed_and_archived(api) -> None:
    client, db = api
    user = make_user(db)
    _add(db, slug="live-one", title="Live Scholarship")
    _add(db, slug="draft-one", title="Draft Thing", is_published=False)
    _add(db, slug="unverified-one", title="Rumour Thing", verification_status="unverified")
    _add(db, slug="closed-one", title="Expired Thing", deadline=date(2020, 1, 1))
    _add(db, slug="manual-closed", title="Closed Early", manually_closed=True)
    _add(db, slug="archived-one", title="Archived Thing", is_archived=True)
    _add(db, slug="upcoming-one", title="Not Yet", opens_at=catalog.today_wat() + timedelta(days=3))

    body = client.get("/v1/discover", headers=_headers(user)).json()
    titles = [o["title"] for o in body["opportunities"]]
    assert titles == ["Live Scholarship"]
    assert body["categories"] == ["scholarship"]
    card = body["opportunities"][0]
    assert card["status"] == "open" and card["saved"] is False and card["applied"] is False
    assert card["verification_status"] == "verified"

    archive = client.get("/v1/discover/archive", headers=_headers(user)).json()
    archived = {o["title"] for o in archive["opportunities"]}
    assert archived == {"Expired Thing", "Closed Early"}
    assert all(o["status"] == "closed" for o in archive["opportunities"])


def test_feed_orders_featured_first_then_nearest_deadline(api) -> None:
    client, db = api
    user = make_user(db)
    today = catalog.today_wat()
    _add(db, slug="later", title="Later", deadline=today + timedelta(days=60))
    _add(db, slug="rolling", title="Rolling", deadline=None, is_rolling=True)
    _add(db, slug="soon", title="Soon", deadline=today + timedelta(days=3))
    _add(db, slug="star", title="Star", featured=True, deadline=today + timedelta(days=90))

    body = client.get("/v1/discover", headers=_headers(user)).json()
    assert [o["title"] for o in body["opportunities"]] == ["Star", "Soon", "Later", "Rolling"]
    soon = client.get("/v1/discover?status=closing_soon", headers=_headers(user)).json()
    assert [o["title"] for o in soon["opportunities"]] == ["Soon"]


def test_search_and_category_filters(api) -> None:
    client, db = api
    user = make_user(db)
    _add(db, slug="hack", title="AI Hackathon", category="hackathon", tags=["AI"])
    _add(db, slug="schol", title="Merit Scholarship", category="scholarship")
    _add(
        db,
        slug="pitch",
        title="Startup Pitch",
        category="competition",
        extra_categories=["entrepreneurship"],
    )

    def titles(query: str) -> set[str]:
        res = client.get(f"/v1/discover{query}", headers=_headers(user)).json()
        return {o["title"] for o in res["opportunities"]}

    assert titles("?q=hackathon") == {"AI Hackathon"}
    assert titles("?category=scholarship") == {"Merit Scholarship"}
    # The landing Entrepreneurship card links here: extra categories count.
    assert titles("?category=entrepreneurship") == {"Startup Pitch"}
    assert titles("?verified=true") == {"AI Hackathon", "Merit Scholarship", "Startup Pitch"}
    categories = client.get("/v1/discover", headers=_headers(user)).json()["categories"]
    assert categories == ["scholarship", "competition", "hackathon", "entrepreneurship"]


def test_detail_404_for_unpublished_and_unknown(api) -> None:
    client, db = api
    user = make_user(db)
    _add(db, slug="detail-one", title="Detail Scholarship", tags=["AI"], levels=["200"])
    _add(db, slug="secret-one", verification_status="unverified")

    for slug in ("secret-one", "no-such-thing"):
        res = client.get(f"/v1/discover/{slug}", headers=_headers(user))
        assert res.status_code == 404
        assert res.json()["error"]["code"] == "discover_not_found"

    res = client.get("/v1/discover/detail-one", headers=_headers(user))
    assert res.status_code == 200
    body = res.json()
    assert body["application_url"] == "https://example.org/apply"
    assert body["tags"] == ["AI"] and body["levels"] == ["200"] and body["disciplines"] == []
    assert body["verified_at"] is not None
    # A partner note is only ever shown for a real partner.
    assert body["partner_note"] is None


def test_detail_never_hands_out_a_non_http_link(api) -> None:
    client, db = api
    user = make_user(db)
    _add(db, slug="bad-link", application_url="javascript:alert(1)")

    body = client.get("/v1/discover/bad-link", headers=_headers(user)).json()
    assert body["application_url"] is None


def test_detail_requires_sign_in(api) -> None:
    client, db = api
    _add(db, slug="anon")
    res = client.get("/v1/discover/anon")
    assert res.status_code == 401


def test_save_applied_and_mine(api) -> None:
    client, db = api
    user = make_user(db)
    other = make_user(db)
    later = catalog.today_wat() + timedelta(days=400)
    opp = _add(db, slug="save-me", title="Saveable Fellowship", deadline=later)
    h = _headers(user)

    assert client.post("/v1/discover/save-me/save", headers=h).json() == {"saved": True}
    assert client.post("/v1/discover/save-me/save", headers=h).json() == {"saved": True}  # idempotent
    assert client.post("/v1/discover/save-me/applied", headers=h).json() == {"applied": True}
    assert client.post("/v1/discover/save-me/applied", headers=h).json() == {"applied": True}

    assert db.scalar(
        select(StudentOpportunitySave).where(StudentOpportunitySave.user_id == user.id)
    ) is not None
    rows = db.scalars(
        select(StudentOpportunityApplication).where(StudentOpportunityApplication.user_id == user.id)
    ).all()
    assert len(rows) == 1 and rows[0].source == "self_reported"

    mine = client.get("/v1/discover/mine", headers=h).json()
    assert [o["slug"] for o in mine["saved"]] == ["save-me"]
    assert [o["slug"] for o in mine["applied"]] == ["save-me"]
    assert mine["saved"][0]["saved"] is True and mine["saved"][0]["applied"] is True

    saved_only = client.get("/v1/discover?saved=true", headers=h).json()["opportunities"]
    assert [o["slug"] for o in saved_only] == ["save-me"]
    # Another student's state is their own.
    assert client.get("/v1/discover/mine", headers=_headers(other)).json() == {"saved": [], "applied": []}
    assert client.get("/v1/discover?saved=true", headers=_headers(other)).json()["opportunities"] == []

    assert client.delete("/v1/discover/save-me/save", headers=h).json() == {"saved": False}
    assert client.delete("/v1/discover/save-me/save", headers=h).json() == {"saved": False}
    assert client.get("/v1/discover/mine", headers=h).json()["saved"] == []

    # Closed items stay in "mine" (it is the student's history); unpublished ones do not.
    opp.deadline = date(2020, 1, 1)
    db.flush()
    assert [o["status"] for o in client.get("/v1/discover/mine", headers=h).json()["applied"]] == ["closed"]
    opp.is_published = False
    db.flush()
    assert client.get("/v1/discover/mine", headers=h).json()["applied"] == []


def test_cannot_save_or_report_a_hidden_opportunity(api) -> None:
    client, db = api
    user = make_user(db)
    _add(db, slug="hidden", is_published=False)
    h = _headers(user)
    assert client.post("/v1/discover/hidden/save", headers=h).status_code == 404
    assert client.post("/v1/discover/hidden/applied", headers=h).status_code == 404
    res = client.post("/v1/discover/hidden/report", headers=h, json={"reason": "scam"})
    assert res.status_code == 404


def test_report_validates_reason_and_length(api) -> None:
    client, db = api
    user = make_user(db)
    opp = _add(db, slug="report-me")
    h = _headers(user)

    bogus = client.post("/v1/discover/report-me/report", headers=h, json={"reason": "bogus"})
    assert bogus.status_code == 422
    too_long = {"reason": "other", "details": "x" * 1001}
    assert client.post("/v1/discover/report-me/report", headers=h, json=too_long).status_code == 422
    res = client.post(
        "/v1/discover/report-me/report", headers=h, json={"reason": "broken_link", "details": " dead "}
    )
    assert res.status_code == 201
    report = db.get(StudentOpportunityReport, res.json()["id"])
    assert report.opportunity_id == opp.id and report.reason == "broken_link"
    assert report.details == "dead" and report.resolved is False


def test_literal_paths_are_not_captured_by_slug(api) -> None:
    client, db = api
    user = make_user(db)
    # A listing whose slug collides with a literal path must not shadow it.
    _add(db, slug="mine", title="Shadow")
    body = client.get("/v1/discover/mine", headers=_headers(user)).json()
    assert set(body) == {"saved", "applied"}
    assert set(client.get("/v1/discover/archive", headers=_headers(user)).json()) == {
        "opportunities",
        "categories",
    }


def test_discover_is_on_unless_the_flag_is_explicitly_off(api, monkeypatch) -> None:
    client, db = api
    user = make_user(db)
    monkeypatch.delenv("FLAG_EXTERNAL_OPPORTUNITIES", raising=False)
    assert client.get("/v1/discover", headers=_headers(user)).status_code == 200
    monkeypatch.setenv("FLAG_EXTERNAL_OPPORTUNITIES", "0")
    res = client.get("/v1/discover", headers=_headers(user))
    assert res.status_code == 404 and res.json()["error"]["code"] == "not_found"


# ---------------------------------------------------------------- ops


def _form(**kw) -> dict:
    data = {
        "title": "Test Fellowship",
        "organization": "Test Org",
        "category": "fellowship",
        "summary": "A fellowship.",
        "deadline": (catalog.today_wat() + timedelta(days=400)).isoformat(),
        "application_url": "https://test.example.org/apply",
        "source_url": "https://test.example.org/news",
        "official_website": "https://test.example.org",
        "location_scope": "nigeria",
        "disciplines": ["all"],
    }
    data.update(kw)
    return data


def _audit_actions(db, target_id: int) -> list[str]:
    return list(
        db.scalars(
            select(AuditLog.action)
            .where(AuditLog.target_type == "student_opportunity", AuditLog.target_id == str(target_id))
            .order_by(AuditLog.id)
        ).all()
    )


def test_ops_create_verify_publish_flow_is_audited(api) -> None:
    client, db = api
    ops = make_ops(db)
    h = _headers(ops)

    res = client.post("/v1/ops/discover", headers=h, json=_form())
    assert res.status_code == 201, res.text
    created = res.json()
    oid = created["id"]
    assert created["slug"] == "test-org-test-fellowship"
    assert created["is_published"] is False and created["verification_status"] == "unverified"
    assert created["disciplines"] == ["all"]
    assert "Mark it verified after checking the official source." in created["publish_problems"]

    # Publishing before verification is refused server-side.
    refused = client.post(f"/v1/ops/discover/{oid}/action", headers=h, json={"action": "publish"})
    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "discover_cannot_publish"

    verified = client.post(f"/v1/ops/discover/{oid}/action", headers=h, json={"action": "verify"})
    assert verified.status_code == 200
    published = client.post(f"/v1/ops/discover/{oid}/action", headers=h, json={"action": "publish"})
    body = published.json()["opportunity"]
    assert body["is_published"] and body["verification_status"] == "verified"
    assert body["verified_by"] == ops.id and body["published_at"]

    student = make_user(db)
    assert client.get(f"/v1/discover/{body['slug']}", headers=_headers(student)).status_code == 200

    archived = client.post(f"/v1/ops/discover/{oid}/action", headers=h, json={"action": "archive"})
    assert archived.json()["opportunity"]["is_published"] is False
    assert client.get(f"/v1/discover/{body['slug']}", headers=_headers(student)).status_code == 404

    assert _audit_actions(db, oid) == [
        "discover.created",
        "discover.verify",
        "discover.publish",
        "discover.archive",
    ]
    listing = client.get("/v1/ops/discover", headers=h).json()
    assert [o["id"] for o in listing["opportunities"]] == [oid]


def test_ops_cannot_verify_without_source_or_publish_closed(api) -> None:
    client, db = api
    h = _headers(make_ops(db))
    no_src = client.post("/v1/ops/discover", headers=h, json=_form(title="No Source", source_url="")).json()
    old = client.post(
        "/v1/ops/discover", headers=h, json=_form(title="Old One", deadline="2020-01-01")
    ).json()

    res = client.post(f"/v1/ops/discover/{no_src['id']}/action", headers=h, json={"action": "verify"})
    assert res.status_code == 409 and res.json()["error"]["code"] == "discover_cannot_verify"
    res = client.post(f"/v1/ops/discover/{old['id']}/action", headers=h, json={"action": "verify"})
    assert res.status_code == 200
    res = client.post(f"/v1/ops/discover/{old['id']}/action", headers=h, json={"action": "publish"})
    assert res.status_code == 409
    assert db.get(StudentOpportunity, old["id"]).is_published is False


def test_ops_rejects_partner_without_note_and_bad_urls(api) -> None:
    client, db = api
    h = _headers(make_ops(db))
    res = client.post("/v1/ops/discover", headers=h, json=_form(is_partner=True))
    assert res.status_code == 422 and "partnership" in res.json()["error"]["message"]
    res = client.post("/v1/ops/discover", headers=h, json=_form(application_url="javascript:alert(1)"))
    assert res.status_code == 422 and res.json()["error"]["code"] == "discover_invalid"
    assert db.scalars(select(StudentOpportunity)).all() == []


def test_ops_edit_that_breaks_publish_rules_unpublishes(api) -> None:
    client, db = api
    ops = make_ops(db)
    h = _headers(ops)
    opp = _add(db, slug="live-edit", title="Live")

    res = client.patch(f"/v1/ops/discover/{opp.id}", headers=h, json={"summary": "Sharper summary"})
    assert res.status_code == 200 and res.json()["is_published"] is True
    res = client.patch(f"/v1/ops/discover/{opp.id}", headers=h, json={"deadline": "2020-01-01"})
    assert res.status_code == 200 and res.json()["is_published"] is False

    bad = client.patch(f"/v1/ops/discover/{opp.id}", headers=h, json={"source_url": "ftp://x"})
    assert bad.status_code == 422
    db.refresh(opp)
    assert opp.source_url == "https://example.org/news"
    assert _audit_actions(db, opp.id) == ["discover.updated", "discover.updated"]


def test_ops_reports_list_and_resolve(api) -> None:
    client, db = api
    ops = make_ops(db)
    student = make_user(db)
    opp = _add(db, slug="flagged", title="Flagged")
    rid = client.post(
        "/v1/discover/flagged/report", headers=_headers(student), json={"reason": "expired"}
    ).json()["id"]

    h = _headers(ops)
    reports = client.get("/v1/ops/discover/reports", headers=h).json()["reports"]
    assert [r["id"] for r in reports] == [rid] and reports[0]["opportunity_slug"] == "flagged"
    listing = client.get("/v1/ops/discover?state=reported", headers=h).json()
    assert listing["open_report_count"] == 1 and listing["opportunities"][0]["open_report_count"] == 1

    res = client.post(f"/v1/ops/discover/reports/{rid}/resolve", headers=h, json={"note": "Deadline fixed"})
    assert res.status_code == 200 and res.json()["resolved"] is True
    again = client.post(f"/v1/ops/discover/reports/{rid}/resolve", headers=h, json={})
    assert again.json()["resolution_note"] == "Deadline fixed"  # idempotent
    assert client.get("/v1/ops/discover/reports", headers=h).json()["reports"] == []
    assert len(client.get("/v1/ops/discover/reports?state=all", headers=h).json()["reports"]) == 1
    audit_rows = db.scalars(
        select(AuditLog).where(AuditLog.action == "discover.report_resolved")
    ).all()
    assert len(audit_rows) == 1 and audit_rows[0].context["opportunity_id"] == opp.id


def test_students_cannot_reach_ops(api) -> None:
    client, db = api
    h = _headers(make_user(db))
    assert client.get("/v1/ops/discover", headers=h).status_code == 403
    assert client.post("/v1/ops/discover", headers=h, json=_form()).status_code == 403
    assert client.get("/v1/ops/discover/reports", headers=h).status_code == 403


# ---------------------------------------------------------------- manifest seed


def test_seed_only_verifies_and_publishes_when_rules_pass(db) -> None:
    future = (catalog.today_wat() + timedelta(days=400)).isoformat()
    entries = [
        {
            "title": "Checked", "organization": "Org A", "category": "scholarship",
            "deadline": future, "application_url": "https://a.example.org/apply",
            "source_url": "https://a.example.org/news", "verified_on": "2026-11-16",
            "publish": True, "disciplines": ["all"],
        },
        {
            "title": "Rumour", "organization": "Org B", "deadline": future,
            "application_url": "https://b.example.org/apply",
            "source_url": "https://b.example.org", "publish": True,
        },
        {
            "title": "Expired", "organization": "Org C", "deadline": "2020-01-01",
            "verified_on": "2026-11-16", "application_url": "https://c.example.org/apply",
            "source_url": "https://c.example.org", "publish": True,
        },
        {"title": "Bad link", "organization": "Org D", "application_url": "ftp://nope"},
    ]
    report = seed.run(db, entries)
    assert report["created"] == 3 and report["invalid"] == 1 and report["published"] == 1
    rows = {o.title: o for o in db.scalars(select(StudentOpportunity)).all()}
    assert rows["Checked"].is_published and rows["Checked"].is_verified
    assert not rows["Rumour"].is_published and rows["Rumour"].verification_status == "unverified"
    assert rows["Expired"].is_verified and not rows["Expired"].is_published
    assert seed.run(db, entries)["updated"] == 3  # idempotent upsert
    assert len(db.scalars(select(StudentOpportunity)).all()) == 3

    # A row ops edited since (no seed marker) is left alone without --overwrite.
    rows["Checked"].verification_notes = "Re-checked by ops"
    db.flush()
    again = seed.run(db, entries)
    assert again["skipped"] == 1 and again["updated"] == 2


def test_bundled_manifest_imports_cleanly(db) -> None:
    report = seed.run(db)
    assert report["invalid"] == 0 and report["created"] == len(seed.load_manifest())
    published = db.scalars(
        select(StudentOpportunity).where(StudentOpportunity.is_published.is_(True))
    ).all()
    assert published, "the reviewed manifest should publish its verified, open entries"
    assert all(o.is_verified and o.source_url and o.application_url for o in published)
    assert seed.run(db)["created"] == 0

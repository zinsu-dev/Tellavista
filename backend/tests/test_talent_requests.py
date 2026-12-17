"""Employer talent requests (/hire): public intake, the team alert, the ops queue.

Ported from V1 `tests/test_talent.py` where the behaviour carries over: a valid
request is stored with blanks as NULL, an invalid one stores nothing, the
honeypot drops bots silently, every request emails the team with the employer
as Reply-To, user input reaches that email verbatim, and the queue is staff-only.
V1's page and preview-profile tests do not apply: V2 renders the pages in the web
app and does not publish student profiles.
"""
from __future__ import annotations

import pytest
from factories import make_ops, make_reviewer, make_user
from sqlalchemy import func, select

from app.core import ratelimit
from app.core.config import get_settings
from app.core.security import create_access_token
from app.worker import tasks
from app.worker.models import Job
from operations.access_models import AuditLog
from talent_requests.models import TalentRequest

VALID = {
    "company": "Example Ltd",
    "contact_name": "Ada Okafor",
    "email": "Ada@Example.com",
    "role": "Two chat support agents",
    "details": "Evening cover for our Lagos store, starting next month.",
    "headcount": "2-5",
    "budget": "discuss",
}


@pytest.fixture(autouse=True)
def _reset_rate_limits():
    ratelimit.reset()
    yield
    ratelimit.reset()


def _headers(user) -> dict:
    return {
        "Authorization": (
            f"Bearer {create_access_token(user.id, user.role.code if user.role else None)}"
        )
    }


def _count(db, model) -> int:
    return db.scalar(select(func.count()).select_from(model))


def _alerts(db) -> list[Job]:
    return list(db.scalars(select(Job).where(Job.name == "send_email")).all())


# --------------------------------------------------------------- public intake


def test_a_valid_request_is_stored_and_answered_with_its_id(api) -> None:
    client, db = api
    response = client.post("/v1/talent-requests", json=dict(VALID, phone="  ", timeline=""))
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["status"] == "received"

    row = db.get(TalentRequest, body["id"])
    assert row is not None
    assert row.email == "ada@example.com"
    assert row.status == "new"
    assert row.headcount == "2-5" and row.budget == "discuss"
    assert row.phone is None and row.timeline is None  # blank optional fields stored as NULL
    # The public answer carries nothing beyond the id and the state.
    assert set(body) == {"id", "status"}


def test_an_invalid_request_stores_nothing(api) -> None:
    client, db = api
    response = client.post(
        "/v1/talent-requests",
        json={"company": "X", "contact_name": "Y", "email": "not-an-email", "headcount": "bogus"},
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"]
    assert _count(db, TalentRequest) == 0
    assert _alerts(db) == []


def test_a_malformed_email_is_refused(api) -> None:
    client, db = api
    response = client.post("/v1/talent-requests", json=dict(VALID, email="ada@example"))
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_email"
    assert _count(db, TalentRequest) == 0


def test_length_limits_are_enforced(api) -> None:
    client, db = api
    response = client.post("/v1/talent-requests", json=dict(VALID, details="x" * 4001))
    assert response.status_code == 422
    response = client.post("/v1/talent-requests", json=dict(VALID, company="c" * 151))
    assert response.status_code == 422
    assert _count(db, TalentRequest) == 0


def test_the_honeypot_drops_bots_silently(api) -> None:
    client, db = api
    response = client.post("/v1/talent-requests", json=dict(VALID, website="http://spam.test"))
    assert response.status_code == 201
    assert response.json()["status"] == "received"
    assert _count(db, TalentRequest) == 0
    assert _alerts(db) == []  # and no email


def test_the_public_form_is_rate_limited_by_ip(api) -> None:
    client, _db = api
    headers = {"X-Forwarded-For": "203.0.113.7"}
    for _ in range(8):
        assert client.post("/v1/talent-requests", json=VALID, headers=headers).status_code == 201
    blocked = client.post("/v1/talent-requests", json=VALID, headers=headers)
    assert blocked.status_code == 429
    # Another address is unaffected.
    other = client.post(
        "/v1/talent-requests", json=VALID, headers={"X-Forwarded-For": "203.0.113.8"}
    )
    assert other.status_code == 201


# --------------------------------------------------------------- email alert


def test_a_new_request_emails_the_team_with_the_employer_as_reply_to(api) -> None:
    client, db = api
    response = client.post(
        "/v1/talent-requests", json=dict(VALID, details="<b>Evenings</b> only, please.")
    )
    assert response.status_code == 201
    jobs = _alerts(db)
    assert len(jobs) == 1
    payload = jobs[0].payload
    assert payload["to"] == "hello@nelavista.com"
    assert payload["reply_to"] == "ada@example.com"  # replying answers the employer
    assert payload["subject"] == "New talent request: Example Ltd (Two chat support agents)"
    assert "Evening" not in payload["subject"]
    body = payload["body"]
    assert "Company: Example Ltd" in body
    assert "Number of people: 2-5 people" in body
    assert "Budget / person / month: Prefer to discuss" in body
    assert "Start:" not in body  # blanks are left out
    # Plain text email: user input is carried verbatim, never rendered as HTML.
    assert "<b>Evenings</b> only, please." in body
    assert "ada@example.com" in body
    assert jobs[0].idempotency_key == f"talent-request-alert:{response.json()['id']}"


def test_the_alert_recipient_comes_from_settings(api, monkeypatch) -> None:
    monkeypatch.setenv("TALENT_REQUEST_NOTIFY_EMAIL", "talent@nelavista.test")
    get_settings.cache_clear()
    try:
        client, db = api
        assert client.post("/v1/talent-requests", json=VALID).status_code == 201
        assert _alerts(db)[0].payload["to"] == "talent@nelavista.test"
    finally:
        monkeypatch.delenv("TALENT_REQUEST_NOTIFY_EMAIL")
        get_settings.cache_clear()


def test_a_received_audit_row_is_written(api) -> None:
    client, db = api
    rid = client.post("/v1/talent-requests", json=VALID).json()["id"]
    actions = db.scalars(
        select(AuditLog.action).where(
            AuditLog.target_type == "talent_request", AuditLog.target_id == str(rid)
        )
    ).all()
    assert actions == ["talent_request.received"]


def test_smtp_sends_the_reply_to_header(monkeypatch) -> None:
    monkeypatch.setenv("EMAIL_PROVIDER", "smtp")
    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.delenv("EMAIL_REDIRECT_TO", raising=False)
    get_settings.cache_clear()
    sent: list = []

    class FakeSMTP:
        def __init__(self, host: str, port: int, timeout: int) -> None:
            pass

        def __enter__(self) -> FakeSMTP:
            return self

        def __exit__(self, exc_type, exc, tb) -> bool:  # noqa: ANN001
            return False

        def send_message(self, message) -> None:  # noqa: ANN001
            sent.append(message)

    monkeypatch.setattr(tasks.smtplib, "SMTP", FakeSMTP)
    try:
        tasks.send_email(
            {"to": "hello@nelavista.com", "subject": "S", "body": "B", "reply_to": "ada@example.com"}
        )
        tasks.send_email({"to": "hello@nelavista.com", "subject": "S", "body": "B"})
    finally:
        get_settings.cache_clear()
    assert sent[0]["Reply-To"] == "ada@example.com"
    assert sent[1]["Reply-To"] is None


# --------------------------------------------------------------- ops queue


def test_the_queue_is_staff_only(api) -> None:
    client, db = api
    rid = client.post("/v1/talent-requests", json=VALID).json()["id"]
    student = make_user(db)
    reviewer = make_reviewer(db)
    assert client.get("/v1/ops/talent-requests").status_code == 401
    for user in (student, reviewer):
        assert client.get("/v1/ops/talent-requests", headers=_headers(user)).status_code == 403
        assert (
            client.get(f"/v1/ops/talent-requests/{rid}", headers=_headers(user)).status_code
            == 403
        )
        patched = client.patch(
            f"/v1/ops/talent-requests/{rid}", json={"status": "contacted"}, headers=_headers(user)
        )
        assert patched.status_code == 403


def test_ops_can_list_filter_and_count(api) -> None:
    client, db = api
    ops = make_ops(db)
    first = client.post("/v1/talent-requests", json=VALID).json()["id"]
    client.post("/v1/talent-requests", json=dict(VALID, company="Second Co"))
    client.patch(
        f"/v1/ops/talent-requests/{first}", json={"status": "contacted"}, headers=_headers(ops)
    )

    listing = client.get("/v1/ops/talent-requests", headers=_headers(ops))
    assert listing.status_code == 200
    body = listing.json()
    assert [r["company"] for r in body["requests"]] == ["Second Co", "Example Ltd"]  # newest first
    assert body["counts"] == {"new": 1, "contacted": 1, "qualified": 0, "closed": 0}

    only_new = client.get("/v1/ops/talent-requests?status=new", headers=_headers(ops)).json()
    assert [r["company"] for r in only_new["requests"]] == ["Second Co"]
    assert client.get("/v1/ops/talent-requests?status=bogus", headers=_headers(ops)).status_code == 422


def test_ops_moves_a_request_through_the_funnel_with_notes_and_audit(api) -> None:
    client, db = api
    ops = make_ops(db)
    rid = client.post("/v1/talent-requests", json=VALID).json()["id"]

    detail = client.get(f"/v1/ops/talent-requests/{rid}", headers=_headers(ops)).json()
    assert detail["request"]["company"] == "Example Ltd"
    assert detail["allowed_statuses"] == ["contacted", "qualified", "closed"]

    for status in ("contacted", "qualified", "closed"):
        response = client.patch(
            f"/v1/ops/talent-requests/{rid}", json={"status": status}, headers=_headers(ops)
        )
        assert response.status_code == 200, response.text
        assert response.json()["request"]["status"] == status

    noted = client.patch(
        f"/v1/ops/talent-requests/{rid}", json={"notes": "Called. Budget agreed."}, headers=_headers(ops)
    ).json()
    assert noted["request"]["notes"] == "Called. Budget agreed."
    assert noted["allowed_statuses"] == ["contacted"]  # closed can only be reopened

    actions = [entry["action"] for entry in noted["history"]]
    assert actions == [
        "talent_request.received",
        "talent_request.status_changed",
        "talent_request.status_changed",
        "talent_request.status_changed",
        "talent_request.notes_updated",
    ]
    moves = [entry["context"] for entry in noted["history"][1:4]]
    assert moves == [
        {"from": "new", "to": "contacted"},
        {"from": "contacted", "to": "qualified"},
        {"from": "qualified", "to": "closed"},
    ]
    assert all(entry["actor_user_id"] == ops.id for entry in noted["history"][1:])
    # The note text itself is not copied into the audit trail.
    assert "Budget" not in str(noted["history"][-1]["context"])


def test_an_invalid_move_is_refused_and_not_audited(api) -> None:
    client, db = api
    ops = make_ops(db)
    rid = client.post("/v1/talent-requests", json=VALID).json()["id"]
    client.patch(f"/v1/ops/talent-requests/{rid}", json={"status": "qualified"}, headers=_headers(ops))

    back = client.patch(
        f"/v1/ops/talent-requests/{rid}", json={"status": "new"}, headers=_headers(ops)
    )
    assert back.status_code == 409
    assert back.json()["error"]["code"] == "talent_request_transition_invalid"
    assert db.get(TalentRequest, rid).status == "qualified"
    changes = db.scalar(
        select(func.count())
        .select_from(AuditLog)
        .where(AuditLog.action == "talent_request.status_changed")
    )
    assert changes == 1


def test_unchanged_values_write_no_audit_rows(api) -> None:
    client, db = api
    ops = make_ops(db)
    rid = client.post("/v1/talent-requests", json=VALID).json()["id"]
    response = client.patch(
        f"/v1/ops/talent-requests/{rid}", json={"status": "new", "notes": ""}, headers=_headers(ops)
    )
    assert response.status_code == 200
    assert [entry["action"] for entry in response.json()["history"]] == ["talent_request.received"]


def test_an_unknown_request_is_a_404(api) -> None:
    client, db = api
    ops = make_ops(db)
    response = client.get("/v1/ops/talent-requests/999", headers=_headers(ops))
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "talent_request_not_found"

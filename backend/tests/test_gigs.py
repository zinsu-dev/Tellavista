"""Gigs (ported from V1 tests/test_gigs.py).

Availability and freshness, pay display, sanitising, the provider adapters, the
sync (create / update / close / dedupe / failure isolation), the student API
contract the mobile app is built against, and the ops guards. Every provider call
goes through a fake HTTP client: no test touches the network.
"""
from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from factories import make_ops, make_user
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.security import create_access_token
from app.models.admin import AuditLog
from app.models.gigs import Gig, GigApplication, GigEvent, GigProvider, GigSave, GigSyncRun
from app.seed.gig_providers import DEFAULT_PROVIDERS, seed_gig_providers
from app.services.gigs import adapters, core, sync
from app.services.gigs.adapters import JobicyAdapter, JsonFeedAdapter, ProviderError, parse_feed

NOW = datetime(2026, 11, 17, 12, 0, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _no_dns(monkeypatch):
    """Adapters refuse private/unresolvable hosts. Tests never resolve anything."""
    monkeypatch.setattr(adapters, "is_public_host", lambda url: str(url).startswith("https://"))


def _headers(user) -> dict:
    return {"Authorization": f"Bearer {create_access_token(user.id, user.role.code if user.role else None)}"}


def _provider(**kw) -> GigProvider:
    base = dict(slug="prov", name="Prov", kind="api", adapter="json_feed", enabled=True,
                redistribution_confirmed=True, attribution_text="Prov",
                redistribution_basis="Terms allow it.",
                terms_url="https://prov.example/terms", api_base_url="https://prov.example/api",
                auth_method="none", auto_publish=True, sync_frequency_minutes=60, stale_after_hours=72,
                consecutive_failures=0)
    base.update(kw)
    return GigProvider(**base)


def _gig(provider: GigProvider, **kw) -> Gig:
    now = datetime.now(UTC)
    base = dict(slug=kw.pop("slug", "react-dev"), provider_id=provider.id, source_gig_id=kw.pop("sid", "1"),
                origin="external", title="React Developer", organization="Acme", category="web_development",
                skills=["React", "JavaScript", "Git"], pay_min=100000, pay_max=150000, currency="NGN",
                pay_type="fixed", work_type="project", location_type="remote", location="Worldwide",
                application_url="https://acme.example/apply/1", source_url="https://prov.example/jobs/1",
                source_status="OPEN", last_verified_at=now, is_published=True, featured=False,
                is_archived=False, posted_at=now - timedelta(days=2))
    base.update(kw)
    gig = Gig(**base)
    gig.provider = provider
    return gig


def _setup(db: Session, provider_kw: dict | None = None, **gig_kw) -> tuple[GigProvider, Gig]:
    p = _provider(**(provider_kw or {}))
    db.add(p)
    db.flush()
    g = _gig(p, **gig_kw)
    db.add(g)
    db.commit()
    return p, g


class FakeResp:
    def __init__(self, payload, status: int = 200) -> None:
        self.status_code = status
        self.headers: dict = {}
        self.content = payload if isinstance(payload, bytes) else json.dumps(payload).encode()


class FakeHttp:
    def __init__(self, *responses) -> None:
        self.responses = list(responses)
        self.calls: list = []

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append((url, params, headers))
        r = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        if isinstance(r, Exception):
            raise r
        return r


# ---------------------------------------------------------------- status & display


def test_status_open_closing_closed_expired_unknown() -> None:
    p = _provider()
    g = _gig(p, last_verified_at=NOW - timedelta(hours=1))
    assert core.compute_status(g, NOW)["key"] == "OPEN"
    g.deadline = (NOW + timedelta(hours=1) + timedelta(days=2)).date()
    assert core.compute_status(g, NOW)["key"] == "CLOSING_SOON"
    g.deadline = (NOW - timedelta(days=2)).date()
    assert core.compute_status(g, NOW)["key"] == "EXPIRED"
    g.deadline = None
    g.source_status = "CLOSED"
    assert core.compute_status(g, NOW)["key"] == "CLOSED"
    g.source_status = "UNKNOWN"
    assert core.compute_status(g, NOW)["key"] == "UNKNOWN"


def test_stale_open_gig_becomes_unknown_not_open() -> None:
    """An old import must not stay "open" forever."""
    g = _gig(_provider(stale_after_hours=72), last_verified_at=NOW - timedelta(hours=73))
    st = core.compute_status(g, NOW)
    assert st["key"] == "UNKNOWN" and not st["accepting"] and st["label"] == "Availability unknown"


def test_admin_override_and_manual_recheck_window() -> None:
    p = _provider()
    g = _gig(p, source_status="CLOSED", status_override="OPEN", last_verified_at=NOW)
    assert core.compute_status(g, NOW)["key"] == "OPEN"
    g.status_override = "CLOSED"
    g.source_status = "OPEN"
    assert core.compute_status(g, NOW)["key"] == "CLOSED"
    manual = _gig(p, origin="manual", status_override=None, last_verified_at=NOW - timedelta(days=15))
    assert core.compute_status(manual, NOW)["key"] == "UNKNOWN"


def test_pay_formatting_never_invents_numbers() -> None:
    p = _provider()
    assert core.format_pay(_gig(p)) == "₦100,000–₦150,000"
    hourly = _gig(p, pay_min=25, pay_max=None, currency="USD", pay_type="hourly")
    assert core.format_pay(hourly) == "From $25/hr"
    assert core.format_pay(_gig(p, pay_min=None, pay_max=None, pay_text=None)) == "Pay not stated"
    worded = _gig(p, pay_min=None, pay_max=None, pay_text="Paid per article")
    assert core.format_pay(worded) == "Paid per article"


def test_open_to_nigeria() -> None:
    assert core.open_to_nigeria("Worldwide") is True
    assert core.open_to_nigeria("USA only") is False
    assert core.open_to_nigeria("EMEA") is True
    assert core.open_to_nigeria(None) is True


def test_provider_text_is_sanitised_and_links_are_http_only() -> None:
    text = core.html_to_text('<p>Hi <b>there</b></p><script>alert(1)</script>&lt;img src=x onerror=y&gt;')
    assert text is not None and "<" not in text and "alert" not in text and "Hi there" in text
    assert core.safe_external_url("https://ok.example/a") == "https://ok.example/a"
    assert core.safe_external_url("http://ok.example/a") == "http://ok.example/a"
    for bad in ("javascript:alert(1)", "data:text/html,x", "ftp://x.example", "//x.example",
                "https://user:pw@x.example", "https://x.example/a b", "mailto:a@b.c", None, ""):
        assert core.safe_external_url(bad) is None, bad


def test_private_hosts_are_refused_without_a_request(monkeypatch) -> None:
    monkeypatch.undo()  # use the real is_public_host
    assert adapters.is_public_host("http://127.0.0.1/admin") is False
    assert adapters.is_public_host("http://10.0.0.5/") is False
    assert adapters.is_public_host("file:///etc/passwd") is False
    http = FakeHttp(FakeResp({"jobs": []}))
    p = _provider(api_base_url="http://169.254.169.254/latest/meta-data")
    with pytest.raises(ProviderError):
        JsonFeedAdapter(p, http=http).fetch_gigs()
    assert http.calls == []


# ---------------------------------------------------------------- adapters


def _jobicy_job(i, **kw) -> dict:
    job = {"id": i, "url": f"https://jobicy.com/jobs/{i}", "jobTitle": f"Content Writer {i}",
           "companyName": "WriteCo", "jobIndustry": ["Copywriting"], "jobType": ["contract"],
           "jobGeo": "Anywhere", "jobExcerpt": "Write SEO blog posts.",
           "jobDescription": "<p>Write <b>SEO</b> posts.</p><script>x()</script>",
           "pubDate": "2026-11-15T10:00:00+00:00", "salaryMin": 500, "salaryMax": 900,
           "salaryCurrency": "USD", "salaryPeriod": "monthly"}
    job.update(kw)
    return job


def test_jobicy_normalize_and_filters() -> None:
    a = JobicyAdapter(_provider(adapter="jobicy", config={}), http=FakeHttp(FakeResp({"jobs": []})))
    ng = a.normalize_gig(_jobicy_job(1))
    assert ng is not None
    assert ng.title == "Content Writer 1" and ng.organization == "WriteCo"
    assert ng.application_url == ng.source_url == "https://jobicy.com/jobs/1"  # canonical Jobicy URL kept
    assert ng.category == "content" and "SEO" in ng.skills
    assert ng.pay_min == 500 and ng.currency == "USD" and ng.pay_type == "monthly"
    assert ng.description and "<" not in ng.description and "x()" not in ng.description
    assert ng.status == "OPEN" and ng.posted_at == datetime(2026, 11, 15, 10, 0, tzinfo=UTC)
    assert a.normalize_gig(_jobicy_job(2, jobType=["full-time"])) is None  # salaried job, not a gig
    assert a.normalize_gig(_jobicy_job(3, jobGeo="USA Only")) is None  # not open to Nigeria
    assert a.normalize_gig(_jobicy_job(4, url="javascript:alert(1)")) is None  # unsafe link


def test_jobicy_status_endpoint_parsing() -> None:
    p = _provider(adapter="jobicy", api_base_url="https://jobicy.com/api/jobs")
    http = FakeHttp(FakeResp({"jobs": [{"id": 1, "status": "closed"}, {"id": 2, "status": "active"},
                                       {"id": 3, "status": "unknown"}]}))
    out = JobicyAdapter(p, http=http).get_status(["1", "2", "3", "4"])
    assert out == {"1": "CLOSED", "2": "OPEN", "3": "UNKNOWN", "4": "UNKNOWN"}
    assert http.calls[0][0] == "https://jobicy.com/api/jobs/status"


def test_json_feed_mapping_and_credentials_from_env(monkeypatch) -> None:
    monkeypatch.setenv("ACME_GIGS_KEY", "s3cret")
    cfg = {"items_path": "data.gigs",
           "fields": {"source_gig_id": "id", "title": "name", "organization": "client",
                      "application_url": "apply", "pay_min": "budget", "status": "state",
                      "location": "where", "skills": "tags"},
           "status_map": {"live": "OPEN", "filled": "CLOSED"},
           "defaults": {"currency": "NGN", "category": "design"}}
    p = _provider(config=cfg, auth_method="bearer", credentials_env="ACME_GIGS_KEY")
    http = FakeHttp(FakeResp({"data": {"gigs": [{"id": "a1", "name": "Flyer design", "client": "Shop",
                                                 "apply": "https://shop.example/a1", "budget": "30k",
                                                 "state": "live", "where": "Lagos", "tags": ["Canva"]}]}}))
    a = JsonFeedAdapter(p, http=http)
    raws = a.fetch_gigs()
    assert http.calls[0][2]["Authorization"] == "Bearer s3cret"
    ng = a.normalize_gig(raws[0])
    assert ng is not None
    assert (ng.title, ng.pay_min, ng.currency, ng.category, ng.status, ng.skills) == (
        "Flyer design", 30000, "NGN", "design", "OPEN", ["Canva"])


def test_missing_credential_is_a_provider_error(monkeypatch) -> None:
    monkeypatch.delenv("NOPE_KEY", raising=False)
    p = _provider(auth_method="api_key_header", credentials_env="NOPE_KEY")
    with pytest.raises(ProviderError):
        JsonFeedAdapter(p, http=FakeHttp(FakeResp({}))).fetch_gigs()


def test_rss_parse_and_doctype_refused() -> None:
    xml = b"""<?xml version="1.0"?><rss><channel><title>Feed</title>
      <item><title>Data entry project</title><link>https://feed.example/1</link><guid>g1</guid>
      <description>&lt;p&gt;Type up forms&lt;/p&gt;</description><category>Data Entry</category></item>
      </channel></rss>"""
    items = parse_feed(xml)
    assert items[0]["title"] == "Data entry project" and items[0]["guid"] == "g1"
    assert items[0]["categories"] == ["Data Entry"]
    with pytest.raises(ProviderError):
        parse_feed(b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "b">]><rss>&a;</rss>')


# ---------------------------------------------------------------- sync


def _feed_provider(db: Session, *, absence_means_closed: bool = True, **kw) -> GigProvider:
    cfg = {"items_path": "gigs", "absence_means_closed": absence_means_closed,
           "fields": {"source_gig_id": "id", "title": "title", "organization": "org",
                      "application_url": "url", "status": "status"}}
    p = _provider(config=cfg, **kw)
    db.add(p)
    db.commit()
    return p


def _by_sid(db: Session, sid: str) -> Gig:
    return db.scalars(select(Gig).where(Gig.source_gig_id == sid)).one()


def test_sync_creates_updates_closes_and_records_run(db: Session) -> None:
    items = [{"id": 1, "title": "Logo design", "org": "A", "url": "https://a.example/1"},
             {"id": 2, "title": "Blog writer", "org": "B", "url": "https://b.example/2"}]
    p = _feed_provider(db)
    run = sync.sync_provider(db, p, now=NOW, http=FakeHttp(FakeResp({"gigs": items})))
    assert run is not None and (run.status, run.fetched, run.created) == ("success", 2, 2)
    g1 = _by_sid(db, "1")
    assert g1.is_published and g1.category == "design"
    # Second sync: gig 1 updated, gig 2 gone -> closed (complete feed), gig 3 new.
    later = NOW + timedelta(hours=2)
    items2 = [{"id": 1, "title": "Logo design (updated)", "org": "A", "url": "https://a.example/1"},
              {"id": 3, "title": "Video editor", "org": "C", "url": "https://c.example/3"}]
    run2 = sync.sync_provider(db, p, now=later, http=FakeHttp(FakeResp({"gigs": items2})))
    assert run2 is not None and (run2.created, run2.updated, run2.closed) == (1, 1, 1)
    assert _by_sid(db, "1").title == "Logo design (updated)"
    gone = _by_sid(db, "2")
    assert gone.source_status == "CLOSED" and core.compute_status(gone, later)["key"] == "CLOSED"
    assert p.last_status == "success" and p.consecutive_failures == 0
    assert db.scalar(select(func.count(GigSyncRun.id))) == 2


def test_sync_status_from_api_closes_gig(db: Session) -> None:
    items = [{"id": 1, "title": "Social media manager", "org": "A", "url": "https://a.example/1",
              "status": "open"}]
    p = _feed_provider(db)
    p.config = {**(p.config or {}), "status_map": {"open": "OPEN", "closed": "CLOSED"}}
    db.commit()
    sync.sync_provider(db, p, now=NOW, http=FakeHttp(FakeResp({"gigs": items})))
    items[0]["status"] = "closed"
    sync.sync_provider(db, p, now=NOW + timedelta(hours=2), http=FakeHttp(FakeResp({"gigs": items})))
    g = db.scalars(select(Gig)).one()
    assert g.source_status == "CLOSED" and not core.is_active(g, NOW + timedelta(hours=2))


def test_failed_sync_keeps_gigs_and_logs_error(db: Session) -> None:
    items = [{"id": 1, "title": "Data analyst", "org": "A", "url": "https://a.example/1"}]
    p = _feed_provider(db)
    sync.sync_provider(db, p, now=NOW, http=FakeHttp(FakeResp({"gigs": items})))
    run = sync.sync_provider(db, p, now=NOW + timedelta(hours=2),
                             http=FakeHttp(FakeResp({"error": "x"}, status=503)))
    assert run is not None and run.status == "failed" and "503" in (run.error or "")
    assert p.last_status == "failed" and p.consecutive_failures == 1 and p.last_error
    g = db.scalars(select(Gig)).one()
    assert g.source_status == "OPEN" and g.is_published and not g.is_archived
    # Backoff: the first failure retries at the normal interval, then it doubles.
    assert sync.effective_interval(p) == timedelta(minutes=60)
    p.consecutive_failures = 3
    assert sync.effective_interval(p) == timedelta(minutes=240)


def test_empty_fetch_never_mass_closes(db: Session) -> None:
    items = [{"id": 1, "title": "Research assistant", "org": "A", "url": "https://a.example/1"}]
    p = _feed_provider(db)
    sync.sync_provider(db, p, now=NOW, http=FakeHttp(FakeResp({"gigs": items})))
    run = sync.sync_provider(db, p, now=NOW + timedelta(hours=2), http=FakeHttp(FakeResp({"gigs": []})))
    assert run is not None and run.closed == 0 and "Kept 1" in (run.notes or "")
    assert db.scalars(select(Gig)).one().source_status == "OPEN"


def test_absent_from_recent_feed_uses_status_not_absence(db: Session) -> None:
    """Jobicy-style feeds only show recent jobs: absence alone never closes."""
    items = [{"id": 1, "title": "Customer support agent", "org": "A", "url": "https://a.example/1"},
             {"id": 2, "title": "Virtual assistant", "org": "B", "url": "https://b.example/2"}]
    p = _feed_provider(db, absence_means_closed=False)
    sync.sync_provider(db, p, now=NOW, http=FakeHttp(FakeResp({"gigs": items})))
    sync.sync_provider(db, p, now=NOW + timedelta(hours=2), http=FakeHttp(FakeResp({"gigs": items[:1]})))
    assert _by_sid(db, "2").source_status == "OPEN"


def test_duplicates_across_providers_are_hidden(db: Session) -> None:
    items = [{"id": "x", "title": "React Developer", "org": "Acme Ltd",
              "url": "https://acme.example/jobs/9?utm_source=a"}]
    p1 = _feed_provider(db)
    p2 = _provider(slug="prov2", name="Prov2", config=p1.config)
    db.add(p2)
    db.commit()
    sync.sync_provider(db, p1, now=NOW, http=FakeHttp(FakeResp({"gigs": items})))
    copy = [{"id": "y", "title": "React developer!", "org": "ACME LTD", "url": "https://www.acme.example/jobs/9"}]
    run = sync.sync_provider(db, p2, now=NOW, http=FakeHttp(FakeResp({"gigs": copy})))
    assert run is not None and run.duplicates == 1
    dup = _by_sid(db, "y")
    assert dup.duplicate_of_id and not dup.is_published
    assert len(db.scalars(core.visible_stmt()).unique().all()) == 1


def test_admin_edits_survive_sync_and_disabled_provider_never_syncs(db: Session) -> None:
    items = [{"id": 1, "title": "Graphic designer", "org": "A", "url": "https://a.example/1"}]
    p = _feed_provider(db)
    sync.sync_provider(db, p, now=NOW, http=FakeHttp(FakeResp({"gigs": items})))
    g = db.scalars(select(Gig)).one()
    core.apply_fields(db, g, {"title": "Graphic designer (Canva)"})
    db.commit()
    assert "title" in g.locked
    sync.sync_provider(db, p, now=NOW + timedelta(hours=2), http=FakeHttp(FakeResp({"gigs": items})))
    assert db.scalars(select(Gig)).one().title == "Graphic designer (Canva)"
    p.redistribution_confirmed = False
    db.commit()
    assert not sync.is_due(p, NOW + timedelta(days=1))
    run = sync.sync_provider(db, p, now=NOW, http=FakeHttp(FakeResp({"gigs": items})))
    assert run is not None and run.status == "failed"


def test_one_failing_provider_does_not_stop_the_others(db: Session) -> None:
    good = _feed_provider(db)
    bad = _provider(slug="bad", name="Bad", api_base_url="http://bad.example/api", config=good.config)
    db.add(bad)
    db.commit()
    items = [{"id": 1, "title": "Copywriter", "org": "A", "url": "https://a.example/1"}]
    runs = sync.sync_due_providers(db, now=NOW, http=FakeHttp(FakeResp({"gigs": items})))
    by_provider = {r.provider_id: r.status for r in runs}
    assert by_provider == {good.id: "success", bad.id: "failed"}  # http:// host is refused by the fake


def test_provider_problems_and_default_providers(db: Session) -> None:
    p = _provider(redistribution_confirmed=False, redistribution_basis=None, terms_url=None)
    problems = " ".join(sync.provider_problems(p))
    assert "terms" in problems.lower() and "basis" in problems.lower()
    assert set(seed_gig_providers(db)) == {"nelavista", "jobicy", "naijalancers"}
    assert seed_gig_providers(db) == []  # idempotent
    jobicy = db.scalars(select(GigProvider).where(GigProvider.slug == "jobicy")).one()
    assert not jobicy.enabled and not jobicy.redistribution_confirmed
    naija = db.scalars(select(GigProvider).where(GigProvider.slug == "naijalancers")).one()
    assert naija.enabled and naija.kind == "partner" and naija.adapter == "manual"
    assert naija.attribution_text == "Naijalancers"
    assert not sync.is_syncable(naija)


def test_migration_providers_match_the_seed() -> None:
    """The migration freezes the default providers; they must not drift from the seed."""
    import importlib.util

    path = Path(__file__).resolve().parents[1] / "migrations" / "versions" / "20261215_1100_gigs.py"
    spec = importlib.util.spec_from_file_location("gigs_migration", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert [dict(r) for r in module.DEFAULT_PROVIDERS] == [dict(r) for r in DEFAULT_PROVIDERS]


# ---------------------------------------------------------------- worker


def test_gig_sync_is_scheduled_only_when_enabled(db: Session, monkeypatch) -> None:
    from app.core.config import get_settings
    from app.models.jobs import Job
    from app.worker import scheduler, tasks

    assert "gig_sync" in tasks.HANDLERS
    get_settings.cache_clear()
    monkeypatch.delenv("GIG_SYNC_ENABLED", raising=False)
    try:
        scheduler.enqueue_scheduled(db, now=NOW)
        assert db.scalar(select(func.count(Job.id)).where(Job.name == "gig_sync")) == 0
        monkeypatch.setenv("GIG_SYNC_ENABLED", "true")
        get_settings.cache_clear()
        assert scheduler.enqueue_scheduled(db, now=NOW) == 1
        assert scheduler.enqueue_scheduled(db, now=NOW + timedelta(minutes=3)) == 0  # same slot
        assert scheduler.enqueue_scheduled(db, now=NOW + timedelta(minutes=11)) == 1
    finally:
        get_settings.cache_clear()


# ---------------------------------------------------------------- student API


def test_feed_contract_and_default_filters(api) -> None:
    client, db = api
    user = make_user(db)
    p, _ = _setup(db, title="React Developer")
    db.add_all([
        _gig(p, slug="stale", sid="2", title="Stale Gig",
             last_verified_at=datetime.now(UTC) - timedelta(days=5)),
        _gig(p, slug="closed", sid="3", title="Closed Gig", source_status="CLOSED"),
        _gig(p, slug="draft", sid="4", title="Draft Gig", is_published=False),
        _gig(p, slug="archived", sid="5", title="Archived Gig", is_archived=True),
        _gig(p, slug="featured", sid="6", title="Featured Gig", featured=True,
             posted_at=datetime.now(UTC) - timedelta(days=9)),
    ])
    db.commit()
    res = client.get("/v1/gigs", headers=_headers(user))
    assert res.status_code == 200, res.text
    body = res.json()
    titles = [g["title"] for g in body["gigs"]]
    assert titles[0] == "Featured Gig"  # featured first, then newest
    assert "React Developer" in titles and "Stale Gig" in titles
    assert not {"Closed Gig", "Draft Gig", "Archived Gig"} & set(titles)
    assert body["categories"] == ["web_development"]
    card = next(g for g in body["gigs"] if g["title"] == "React Developer")
    expected = {"id", "slug", "title", "organization", "organization_logo_url", "summary", "category",
                "skills",
                "pay_min", "pay_max", "currency", "pay_type", "pay_text", "work_type", "location_type",
                "location", "deadline", "posted_at", "status", "featured", "saved", "applied", "provider"}
    assert expected <= set(card)
    assert card["status"] == "open" and card["pay_min"] == 100000 and card["pay_label"] == "₦100,000–₦150,000"
    assert card["provider"] == {"slug": "prov", "name": "Prov", "attribution_text": "Prov"}
    stale = next(g for g in body["gigs"] if g["title"] == "Stale Gig")
    assert stale["status"] == "open" and stale["availability"] == "unknown"


def test_feed_filters(api) -> None:
    client, db = api
    user = make_user(db)
    p, _ = _setup(db)
    db.add_all([
        _gig(p, slug="writer", sid="2", title="Blog Writer", category="content", skills=["SEO"],
             pay_min=None, pay_max=None, location_type="onsite", location="Lagos"),
    ])
    db.commit()
    h = _headers(user)

    def titles(qs: str) -> list[str]:
        res = client.get(f"/v1/gigs{qs}", headers=h)
        assert res.status_code == 200, res.text
        return [g["title"] for g in res.json()["gigs"]]

    assert titles("?category=web_development") == ["React Developer"]
    assert titles("?q=seo") == ["Blog Writer"]
    assert titles("?location_type=onsite") == ["Blog Writer"]
    assert titles("?paid=true") == ["React Developer"]
    assert titles("?saved=true") == []
    assert client.get("/v1/gigs?location_type=mars", headers=h).status_code == 422
    assert client.post("/v1/gigs/writer/save", headers=h).json() == {"saved": True}
    assert titles("?saved=true") == ["Blog Writer"]


def test_detail_404_and_view_logged_once(api) -> None:
    client, db = api
    user = make_user(db)
    p, g = _setup(db, description="Build <b>things</b>")
    res = client.get(f"/v1/gigs/{g.slug}", headers=_headers(user))
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["application_url"] == "https://acme.example/apply/1"
    assert body["source_url"] == "https://prov.example/jobs/1"
    assert body["last_verified_at"] is not None and "description" in body
    client.get(f"/v1/gigs/{g.slug}", headers=_headers(user))
    assert db.scalar(select(func.count(GigEvent.id)).where(GigEvent.event_type == "gig_viewed")) == 1

    missing = client.get("/v1/gigs/nope", headers=_headers(user))
    assert missing.status_code == 404 and missing.json()["error"]["code"] == "gig_not_found"
    g.is_published = False
    db.commit()
    assert client.get(f"/v1/gigs/{g.slug}", headers=_headers(user)).json()["error"]["code"] == "gig_not_found"
    assert client.post(f"/v1/gigs/{g.slug}/save", headers=_headers(user)).status_code == 404
    g.is_published = True
    p.enabled = False  # disabling a provider hides all its gigs
    db.commit()
    assert client.get(f"/v1/gigs/{g.slug}", headers=_headers(user)).status_code == 404


def test_requires_sign_in(api) -> None:
    client, _db = api
    assert client.get("/v1/gigs").status_code == 401
    assert client.get("/v1/gigs/mine").status_code == 401


def test_save_applied_and_mine(api) -> None:
    client, db = api
    user = make_user(db)
    other = make_user(db)
    _, g = _setup(db)
    h = _headers(user)
    for _ in range(2):  # idempotent
        assert client.post(f"/v1/gigs/{g.slug}/save", headers=h).json() == {"saved": True}
        assert client.post(f"/v1/gigs/{g.slug}/applied", headers=h).json() == {"applied": True}
    assert db.scalar(select(func.count(GigSave.id))) == 1
    app_row = db.scalars(select(GigApplication)).one()
    assert app_row.source == "self_reported" and app_row.user_id == user.id
    kinds = [e.event_type for e in db.scalars(select(GigEvent)).all()]
    assert kinds.count("apply_clicked") == 2 and kinds.count("application_marked") == 1

    mine = client.get("/v1/gigs/mine", headers=h).json()
    assert [c["slug"] for c in mine["saved"]] == [g.slug] and [c["slug"] for c in mine["applied"]] == [g.slug]
    assert mine["saved"][0]["saved"] is True and mine["saved"][0]["applied"] is True
    # Another student sees none of it.
    assert client.get("/v1/gigs/mine", headers=_headers(other)).json() == {"saved": [], "applied": []}
    assert client.get("/v1/gigs", headers=_headers(other)).json()["gigs"][0]["saved"] is False

    for _ in range(2):
        assert client.delete(f"/v1/gigs/{g.slug}/save", headers=h).json() == {"saved": False}
    assert db.scalar(select(func.count(GigSave.id))) == 0
    # A closed gig stays in "mine" (the student's history) but leaves the feed.
    g.source_status = "CLOSED"
    db.commit()
    mine = client.get("/v1/gigs/mine", headers=h).json()
    assert mine["applied"][0]["status"] == "closed"
    assert client.get("/v1/gigs", headers=h).json()["gigs"] == []


# ---------------------------------------------------------------- ops API


def test_ops_routes_need_permission(api) -> None:
    client, db = api
    student = make_user(db)
    for method, path in (("get", "/v1/ops/gigs"), ("post", "/v1/ops/gigs"), ("get", "/v1/ops/gig-providers"),
                         ("post", "/v1/ops/gig-providers/1/sync"), ("get", "/v1/ops/gig-sync-runs")):
        extra = {"json": {}} if method == "post" else {}
        res = getattr(client, method)(path, headers=_headers(student), **extra)
        assert res.status_code == 403, (method, path, res.status_code)


def test_ops_manual_gig_flow_is_audited(api) -> None:
    client, db = api
    ops = make_ops(db)
    h = _headers(ops)
    form = {"title": "Event photographer", "organization": "Campus Media", "category": "design",
            "skills": ["Photography", "Lightroom"], "pay_min": 40000, "currency": "NGN", "pay_type": "fixed",
            "work_type": "project", "location_type": "onsite", "location": "Lagos",
            "application_url": "https://campusmedia.example/apply",
            "external_reference": "Email from hr@campusmedia.example, 2026-11-17",
            "description": "<p>Shoot the <script>x()</script>graduation.</p>"}
    res = client.post("/v1/ops/gigs", json=form, headers=h)
    assert res.status_code == 201, res.text
    body = res.json()
    assert body["origin"] == "manual" and body["provider_slug"] == "nelavista" and not body["is_published"]
    assert "<" not in body["description"] and "x()" not in body["description"]
    gid = body["id"]

    published = client.post(f"/v1/ops/gigs/{gid}/publish", headers=h)
    assert published.status_code == 200, published.text
    assert published.json()["gig"]["is_published"] and published.json()["gig"]["availability"] == "unknown"
    verified = client.post(f"/v1/ops/gigs/{gid}/verify", headers=h).json()["gig"]
    assert verified["availability"] == "open"
    closed = client.post(f"/v1/ops/gigs/{gid}/status", json={"status": "CLOSED"}, headers=h).json()["gig"]
    assert closed["availability"] == "closed"
    archived = client.post(f"/v1/ops/gigs/{gid}/archive", json={"reason": "Filled"}, headers=h).json()["gig"]
    assert archived["is_archived"] and not archived["is_published"]
    assert client.get("/v1/ops/gigs?state=archived", headers=h).json()["total"] == 1

    actions = set(db.scalars(select(AuditLog.action).where(AuditLog.target_type == "gig")).all())
    assert {"gig.created", "gig.publish", "gig.verify", "gig.override", "gig.archive"} <= actions


def test_ops_partner_gig_for_naijalancers(api) -> None:
    client, db = api
    ops = make_ops(db)
    seed_gig_providers(db)
    db.commit()
    naija = db.scalars(select(GigProvider).where(GigProvider.slug == "naijalancers")).one()
    res = client.post("/v1/ops/gigs", headers=_headers(ops), json={
        "provider_id": naija.id, "title": "Logo for a bakery", "organization": "Sweet Bites",
        "application_url": "https://naijalancers.com/jobs/123", "source_url": "https://naijalancers.com/jobs/123",
    })
    assert res.status_code == 201, res.text
    assert res.json()["origin"] == "partner" and res.json()["provider_slug"] == "naijalancers"
    gid = res.json()["id"]
    client.post(f"/v1/ops/gigs/{gid}/verify", headers=_headers(ops))
    assert client.post(f"/v1/ops/gigs/{gid}/publish", headers=_headers(ops)).status_code == 200
    student = make_user(db)
    card = client.get("/v1/gigs", headers=_headers(student)).json()["gigs"][0]
    assert card["provider"]["attribution_text"] == "Naijalancers"


def test_ops_rejects_bad_urls_and_unsourced_publish(api) -> None:
    client, db = api
    h = _headers(make_ops(db))
    bad = client.post("/v1/ops/gigs", json={"title": "Xx", "organization": "Y",
                                            "application_url": "javascript:alert(1)"}, headers=h)
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "gig_invalid"
    ok = client.post("/v1/ops/gigs", json={"title": "Xx", "organization": "Y",
                                           "application_url": "https://y.example/a"}, headers=h)
    assert ok.status_code == 201
    refused = client.post(f"/v1/ops/gigs/{ok.json()['id']}/publish", headers=h)
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "gig_not_publishable"


def test_ops_edit_locks_fields_on_synced_gig(api) -> None:
    client, db = api
    h = _headers(make_ops(db))
    _, g = _setup(db)
    res = client.patch(f"/v1/ops/gigs/{g.id}", json={"title": "React Developer (remote)"}, headers=h)
    assert res.status_code == 200, res.text
    assert res.json()["locked_fields"] == ["title"]
    unlocked = client.patch(f"/v1/ops/gigs/{g.id}", json={"unlock_fields": True}, headers=h)
    assert unlocked.json()["locked_fields"] == []


def test_ops_provider_cannot_enable_without_terms_and_sync_now(api) -> None:
    client, db = api
    ops = make_ops(db)
    h = _headers(ops)
    seed_gig_providers(db)
    db.commit()
    providers = client.get("/v1/ops/gig-providers", headers=h).json()
    assert {p["slug"] for p in providers["providers"]} == {"nelavista", "naijalancers", "jobicy"}
    assert {a["key"] for a in providers["adapters"]} == {"jobicy", "json_feed", "rss_feed", "manual"}
    jid = next(p["id"] for p in providers["providers"] if p["slug"] == "jobicy")

    res = client.patch(f"/v1/ops/gig-providers/{jid}", json={"enabled": True, "redistribution_basis": ""},
                       headers=h)
    assert res.status_code == 409 and res.json()["error"]["code"] == "gig_provider_not_ready"
    db.expire_all()
    assert not db.get(GigProvider, jid).enabled

    res = client.patch(f"/v1/ops/gig-providers/{jid}", headers=h, json={
        "redistribution_basis": "Fair use allows it with credit.", "redistribution_confirmed": True,
        "enabled": True, "sync_frequency_minutes": 5, "config": {"count": 10},
    })
    assert res.status_code == 200, res.text
    assert res.json()["enabled"] and res.json()["sync_frequency_minutes"] == 60  # raised to the terms floor

    secret = client.patch(f"/v1/ops/gig-providers/{jid}", json={"credentials_env": "sk-live-123"}, headers=h)
    assert secret.status_code == 422  # a key pasted where an env var NAME belongs is refused

    def fake_get(self, url, params=None, headers=None, timeout=None):
        return FakeResp({"jobs": [_jobicy_job(7)]})

    import httpx

    original = httpx.Client.get
    httpx.Client.get = fake_get  # type: ignore[assignment]
    try:
        run = client.post(f"/v1/ops/gig-providers/{jid}/sync", headers=h)
    finally:
        httpx.Client.get = original  # type: ignore[assignment]
    assert run.status_code == 200, run.text
    assert run.json()["status"] == "success" and run.json()["created"] == 1
    g = db.scalars(select(Gig).where(Gig.source_gig_id == "7")).one()
    assert g.title == "Content Writer 7" and not g.is_published  # auto_publish off: waits for review
    runs = client.get(f"/v1/ops/gig-sync-runs?provider_id={jid}", headers=h).json()["runs"]
    assert len(runs) == 1 and runs[0]["triggered_by"] == f"ops:{ops.id}"

    manual = next(p["id"] for p in providers["providers"] if p["slug"] == "nelavista")
    assert client.post(f"/v1/ops/gig-providers/{manual}/sync", headers=h).status_code == 409
    actions = set(db.scalars(select(AuditLog.action).where(AuditLog.target_type == "gig_provider")).all())
    assert {"gig_provider.updated", "gig_provider.sync_requested"} <= actions


def test_ops_create_provider_and_stats(api) -> None:
    client, db = api
    h = _headers(make_ops(db))
    res = client.post("/v1/ops/gig-providers", headers=h, json={
        "slug": "acme-feed", "name": "Acme gigs", "adapter": "json_feed", "kind": "api",
        "api_base_url": "https://acme.example/feed", "terms_url": "https://acme.example/terms",
        "attribution_text": "Acme", "redistribution_basis": "Signed agreement 2026-11.",
        "redistribution_confirmed": True, "enabled": True, "credentials_env": "ACME_GIGS_KEY",
    })
    assert res.status_code == 201, res.text
    assert res.json()["credentials_present"] is False and res.json()["syncable"] is True
    dup = client.post("/v1/ops/gig-providers", headers=h, json={"slug": "acme-feed", "name": "Again"})
    assert dup.status_code == 409

    student = make_user(db)
    _, g = _setup(db, provider_kw={"slug": "prov-stats"})
    client.get(f"/v1/gigs/{g.slug}", headers=_headers(student))
    client.post(f"/v1/gigs/{g.slug}/applied", headers=_headers(student))
    row = client.get(f"/v1/ops/gigs/{g.id}", headers=h).json()
    assert row["stats"] == {"views": 1, "apply_clicks": 1, "saved": 0, "applied": 1}


def test_deadline_today_is_still_open() -> None:
    g = _gig(_provider(), deadline=date(2026, 11, 17), last_verified_at=NOW)
    assert core.compute_status(g, NOW)["label"] == "Closes today"

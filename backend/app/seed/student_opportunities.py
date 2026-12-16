"""Import reviewed Discover listings from `student_opportunities.json`.

Ported from V1's `scripts/seed/seed_student_opportunities.py`. The listings are real,
researched programmes (not sample data), so this runs locally through
`app.seed.local` and on a real database through `tools/seed_discover.py`, which is
prod-guarded like every other seed.

Trust rules (the same ones the ops console enforces, see `app.services.discover.catalog`):

* Every entry goes through the same validation as an ops edit (http/https links only,
  a partner listing needs its agreement recorded, ...). An invalid entry is skipped.
* An entry is marked verified ONLY with `verified_on` (the date someone read the
  official page) plus `source_url` and `application_url`; otherwise it is an
  unverified draft students never see.
* An entry is published ONLY if it asks to be (`"publish": true`) AND passes every
  publish check (verified, source, application route, deadline or rolling, not
  closed). A closed programme is never published, whatever the manifest says.
* Upserts by slug (default "<organization> <title>"), so re-running is safe. A row
  ops has since edited in the console (its notes no longer carry the seed marker)
  is left alone unless `overwrite=True`.
"""
from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.time import utcnow
from app.models.discover import (
    VERIFICATION_UNVERIFIED,
    VERIFICATION_VERIFIED,
    StudentOpportunity,
)
from app.services.discover import catalog

MANIFEST = Path(__file__).with_name("student_opportunities.json")
SEED_MARKER = "[seed:opportunities]"


def load_manifest(path: Path | None = None) -> list[dict[str, Any]]:
    data = json.loads((path or MANIFEST).read_text(encoding="utf-8"))
    entries = data.get("opportunities", []) if isinstance(data, dict) else data
    return [e for e in entries if isinstance(e, dict)]


def run(
    db: Session,
    entries: Iterable[Mapping[str, Any]] | None = None,
    *,
    overwrite: bool = False,
) -> dict[str, int]:
    """Upsert the manifest. Returns counts; the caller commits."""
    report = {"created": 0, "updated": 0, "skipped": 0, "invalid": 0, "published": 0, "drafts": 0}
    for entry in entries if entries is not None else load_manifest():
        slug = entry.get("slug") or catalog.slugify(
            f"{entry.get('organization', '')} {entry.get('title', '')}"
        )
        opp = db.scalar(select(StudentOpportunity).where(StudentOpportunity.slug == slug))
        is_new = opp is None
        if (
            opp is not None
            and not overwrite
            and SEED_MARKER not in (opp.verification_notes or "")
        ):
            report["skipped"] += 1
            continue

        savepoint = db.begin_nested()
        if opp is None:
            opp = StudentOpportunity(
                slug=slug,
                title="",
                organization="",
                verification_status=VERIFICATION_UNVERIFIED,
                is_published=False,
                is_archived=False,
                manually_closed=False,
                featured=False,
                is_rolling=False,
                is_partner=False,
            )
        data = dict(entry)
        data.pop("slug", None)
        data["verification_notes"] = (
            f"{SEED_MARKER} {entry.get('verification_notes') or ''}".strip()
        )
        for key in ("is_rolling", "is_partner", "featured"):
            data.setdefault(key, False)
        errors = catalog.apply_fields(db, opp, data)
        if errors:
            savepoint.rollback()
            if not is_new:
                db.refresh(opp)
            report["invalid"] += 1
            continue

        verified_on = entry.get("verified_on")
        if verified_on and opp.source_url and opp.application_url:
            checked = datetime.strptime(str(verified_on), "%Y-%m-%d").replace(tzinfo=UTC)
            opp.verification_status = VERIFICATION_VERIFIED
            opp.verified_at = opp.verified_at or checked
            opp.last_checked_at = checked
        else:
            opp.verification_status = VERIFICATION_UNVERIFIED
            opp.verified_at = None
            opp.is_published = False

        if entry.get("publish") and not catalog.publish_problems(opp):
            opp.is_published = True
            opp.published_at = opp.published_at or utcnow()
            report["published"] += 1
        else:
            opp.is_published = False
            report["drafts"] += 1

        if is_new:
            db.add(opp)
            report["created"] += 1
        else:
            report["updated"] += 1
        db.flush()
        savepoint.commit()
    return report

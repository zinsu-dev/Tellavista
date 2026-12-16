"""The built-in gig providers. Idempotent, safe in every environment.

The migration `20261215_1100_gigs` inserts the same rows into migrated databases;
this module covers databases built from the models (local `create_all`, tests)
and is what the ops "new gig" path calls when it needs the Nelavista provider.

* `nelavista` -- gigs ops adds directly after checking them (manual, enabled).
* `naijalancers` -- partner; ops adds its gigs after checking each listing with
  Naijalancers (manual, enabled). No page is scraped and there is no sync until
  Naijalancers offers an official API or feed.
* `jobicy` -- public API, created DISABLED. Someone must read the terms, record
  the basis and confirm before it is synced.
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.gigs import GigProvider

MANUAL_RECHECK_HOURS = 14 * 24

NELAVISTA_SLUG = "nelavista"
NAIJALANCERS_SLUG = "naijalancers"
JOBICY_SLUG = "jobicy"

NAIJALANCERS_BASIS = (
    "Naijalancers is a Nelavista partner. Gigs are added by Nelavista ops only after checking the "
    "listing with Naijalancers, and every gig keeps its Naijalancers attribution and official "
    "listing URL. No page is scraped; there is no sync until Naijalancers provides an official "
    "API or feed."
)

JOBICY_BASIS = (
    "Jobicy's public API documentation has a Fair Use section: listings may be used in your own "
    "products without individual permission, data may be stored, cached and redistributed, as "
    "long as Jobicy is clearly credited as the source and the canonical Jobicy job URL is kept. "
    "Automated polling no more than once per hour. Re-read the terms before enabling: "
    "https://jobicy.com/jobs-rss-feed"
)

DEFAULT_PROVIDERS: tuple[dict[str, Any], ...] = (
    {
        "slug": NELAVISTA_SLUG,
        "name": "Nelavista",
        "kind": "manual",
        "adapter": "manual",
        "auth_method": "none",
        "enabled": True,
        "redistribution_confirmed": True,
        "attribution_text": "Nelavista",
        "redistribution_basis": (
            "Gigs added by Nelavista ops after checking them directly with the organisation that pays."
        ),
        "auto_publish": False,
        "sync_frequency_minutes": 0,
        "stale_after_hours": MANUAL_RECHECK_HOURS,
        "consecutive_failures": 0,
    },
    {
        "slug": NAIJALANCERS_SLUG,
        "name": "Naijalancers",
        "kind": "partner",
        "adapter": "manual",
        "auth_method": "none",
        "website_url": "https://naijalancers.com",
        "enabled": True,
        "redistribution_confirmed": True,
        "attribution_text": "Naijalancers",
        "redistribution_basis": NAIJALANCERS_BASIS,
        "auto_publish": False,
        "sync_frequency_minutes": 0,
        "stale_after_hours": MANUAL_RECHECK_HOURS,
        "consecutive_failures": 0,
    },
    {
        "slug": JOBICY_SLUG,
        "name": "Jobicy",
        "kind": "api",
        "adapter": "jobicy",
        "auth_method": "none",
        "api_base_url": "https://jobicy.com/api/jobs",
        "website_url": "https://jobicy.com",
        "terms_url": "https://jobicy.com/jobs-rss-feed",
        "enabled": False,
        "redistribution_confirmed": False,
        "attribution_text": "Jobicy",
        "redistribution_basis": JOBICY_BASIS,
        "auto_publish": False,
        "sync_frequency_minutes": 180,
        "stale_after_hours": 72,
        "consecutive_failures": 0,
    },
)


def seed_gig_providers(db: Session) -> list[str]:
    """Insert any missing built-in provider. Returns the slugs it created.

    Never updates an existing row: ops may have enabled Jobicy or edited a
    provider, and a re-run of the seed must not undo that.
    """
    existing = set(db.scalars(select(GigProvider.slug)).all())
    created: list[str] = []
    for row in DEFAULT_PROVIDERS:
        if row["slug"] in existing:
            continue
        db.add(GigProvider(**row))
        created.append(row["slug"])
    if created:
        db.flush()
    return created


def nelavista_provider(db: Session) -> GigProvider:
    """The provider for gigs ops adds directly, created on first use."""
    row = db.scalar(select(GigProvider).where(GigProvider.slug == NELAVISTA_SLUG))
    if row is None:
        seed_gig_providers(db)
        row = db.scalar(select(GigProvider).where(GigProvider.slug == NELAVISTA_SLUG))
    assert row is not None
    return row

# backend

This is the canonical Nelavista V2 FastAPI service, moved from the old API
workspace directory. The root Flask app remains the V1 service and has its own
configuration, migrations, and dependencies.

**Developer transition:** Move your untracked API .env.local to backend/.env.local
without committing it. Prefer `uv sync --locked --package nelavista-api --extra dev`
from the repository root, then use `make api-dev`, `make worker-dev` and
`make test`. No database schema or public API path changed in this move.

**Release prerequisite:** Update each existing V2 API and worker launch command or
working directory that still uses the previous path before deploying this branch.
Do not alter the V1 service or apply a production migration for this rename.


Nelavista V2 API — **FastAPI modular monolith** (ADR-0001). It is the only writer of the V2 database.

## Run locally
```bash
make up            # Postgres+pgvector, Redis, Mailpit
make api-dev       # uvicorn on :8000
# docs at http://localhost:8000/docs  (disabled when APP_ENV=prod)
```

## Layout
```
app/
  core/     settings (APP_ENV, fail-fast), versioning + security middleware
  db/       engine, session, declarative base
  models/   domain models (identity, academia, …)
  api/v1/   versioned routers (health today; domains attach as they are built)
  seed/     local/dev sample data
migrations/ Alembic (single head enforced in CI)
tests/      pytest
```

## Conventions
- **Config is environment-variable only.** `APP_ENV` ∈ `{local,dev,prod}`; invalid config fails at startup with a readable message (`app/core/config.py`).
- **No hardcoded domains/URLs/keys.** Base URLs, CORS and OAuth redirects come from settings.
- **API version = path** (`/v1`), independent of product version (ADR-0010). Mobile sends `X-App-Version` + `X-App-Platform`; below `min_supported` → `426`.
- **Migrations:** expand/contract; never make a column NOT NULL in the same release that stops writing to it; `alembic heads` must print exactly one.

## Status
Domain modules are implemented for Phases 1–8 (`docs/build/phase-1-10-plan.md`):
identity/auth, onboarding, skills, verification, opportunities/matching, work and
quality, money, talent, academia and ops. Phase 9/10 work is release and hardening
(`docs/build/REMAINING_WORK.md` is the build tracker; UI readiness is in
`docs/v2-ui/AUDIT.md`).

### Feature packages

Each feature owns its API routes, Pydantic schemas, models and services where applicable.

| Package | Owns |
| --- | --- |
| `academia` | Student dashboard, courses, study materials, Ask and CBT |
| `campus` | Campus maps, campus information and university coverage |
| `identity` | Registration, authentication, two-factor, profile and onboarding |
| `skills`, `verification` | Skills catalogue and practice; assessments, evidence and transcripts |
| `discover`, `gigs` | Curated student listings; external paid gig provider integrations |
| `opportunities` | Managed opportunity catalogue, eligibility and matching |
| `talent`, `talent_requests` | Talent profiles and applications; employer intake and review |
| `work`, `money` | Assignments and quality review; ledger, earnings, payouts and reconciliation |
| `communications` | Announcements, newsletter, notifications and messaging records |
| `operations` | Staff views, audit and V1 imports |
| `platform_policy` | Platform settings and impact views (not Python's standard-library `platform`) |

Keep application wiring and shared infrastructure in `app/`: the FastAPI entry
point, versioned router, database and model registry, worker runtime, integrations
and cross-cutting utilities. Persisted table names, API fields and routes, worker
entrypoints, and environment variable names are unchanged.

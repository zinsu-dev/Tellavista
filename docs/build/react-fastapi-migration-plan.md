# React (frontend) + FastAPI (backend) Migration Plan

Date: 2026-11-30 · Branch: `main` · Status: **draft for approval, no code changed**

## 0. Starting point (verified in code, not assumed)

You do **not** start from zero. This repo already has both stacks side-by-side:

- **V1 live** (`app/`, `migrations/`, `scripts/`, `tests/`, `wsgi.py`): Flask + Jinja + SocketIO/eventlet, 302 routes, ~76 models in one file, session-cookie auth. Serves `nelavista.com:5000`. **Frozen for features.**
- **V2 in progress** (`apps/api`, `apps/web`, `apps/admin`, `apps/mobile`, `packages/*`): FastAPI modular monolith (sole V2 DB writer) + React 18 + Vite 5 + TS student PWA `:5173` + React admin `:5174` + Expo RN mobile. 301 API tests green, 48 web + 11 mobile tests green, budget 58.7KB/150KB. See `docs/build/REMAINING_WORK.md` (2026-10-20) and `docs/build/phase-1-10-plan.md`.

So this plan is **parity + gap-close + cutover**, not a rewrite.

Goal restated: student frontend in React, all backend logic in FastAPI, V1 retired to `v1.nelavista.com` → `apps/v1/`.

Rules (from `v2_build_plan.txt` + `CONTRIBUTING.md`): V1 untouched except security/critical on its own branch · never touch prod data without approval · no secrets in repo/bundles · small PRs ~400 lines + Conventional Commits + `CODEOWNERS` review · feature flags for unfinished · single Alembic head · `pytest tests/` + `check_template_links` before/after any V1 touch.

## 1. Phase 0 — Confirm what exists (1-2 days, no code)

1. Run the verification table in `REMAINING_WORK.md`: `pytest -q --ignore=test_migrations`, `pytest tests/test_migrations.py`, `npx vitest run` in web/admin/mobile, `tsc --noEmit` x3, `ruff + eslint`, `node tools/check_web_budget.mjs`, `node tools/gen_api_client.mjs --check`.
2. Map V1 routes → V2 domains. Use `docs/architecture/00-audit.md §2` as checklist: auth/onboarding/academia/materials/CBT/AI-tutor/skills/opportunities/talent/community/live/employer/reels/campus-map/admin. Mark each as Carry / Port / Rewrite / Drop per `v2_build_plan.txt` reuse table.
3. Confirm owed list is still true: D4 store screenshots, Maestro smoke, F6 DEV load run, Phase-10 security review/beta/pilot/cutover. Everything else is marked `[x]`.
4. **Exit:** gap table committed to this doc, CI green on `main`/`develop`.

## 2. Phase 1 — Backend parity in FastAPI (the only writer of V2 DB)

Location: `apps/api/app/{api/v1/domains,models,services,core,worker}/`, `apps/api/migrations/`, `apps/api/tests/`.

Already delivered per router (`app/api/v1/router.py`): `health`, `/auth + /me + /onboarding`, `/skills/*`, `/verification/*`, `/opportunities/*`, `/talent/*`, `/work/*`, `/money/*`, `/academia/*`, `/platform/*`, `/ops/*`.

Tasks:
- [ ] Auth (ADR-0009): Argon2id + V1 pbkdf2/scrypt verify-then-rehash, 15m JWT + 30d rotating refresh with reuse revoke, cookie (web) / bearer (native), Google ID-token, TOTP for staff, consent + deletion. Files: `core/security.py`, `core/authz.py`, `domains/identity/*`, `models/identity.py`. Test: `test_auth_service.py`, `test_two_factor_and_delivery.py`.
- [ ] Conventions (ADR-0007/0010): `{error:{code,message,details,request_id}}`, cursor pagination, `Idempotency-Key`, `X-API-Version`, `426 + X-Update-Recommended` from `packages/config/versions.json`. Files: `core/{errors,pagination,versioning,request_id}.py`.
- [ ] Skills / Verification / Work / Quality / Money: schema-driven task templates, gold tasks + attempt limits + state machine `unverified→in_progress→verified→at_risk→suspended`, idempotent submissions (`client_key`), quality sampling + scores feeding verification, append-only ledger in minor units + 90/8/2 split + rounding ADR-0011 + reconciliation. Files: `models/{skills,verification,work,quality,ledger}.py`, `services/{skills,verification,work,money/*}.py`. Tests: `test_skills_learning`, `test_verification_flow`, `test_work_delivery`, `test_quality_service`, `test_money_{split,ledger,payouts}`.
- [ ] Academia connected: materials search, course-aware Ask + honest-decline, CBT scoring + insights. Files: `domains/academia/*`, `services/{ai,academia}/*`.
- [ ] Jobs/flags/observability: Postgres `jobs` + `FOR UPDATE SKIP LOCKED` worker, `FLAG_*`, structured logs, rate limits. Files: `worker/*`, `core/{flags,ratelimit,observability}.py`.
- [ ] Migrations: expand/contract only, `alembic heads == 1`, Postgres execute test in CI (`test_migrations_execute_on_postgres`).
- **Exit:** `pytest -q` 301+ green, contracts cover every screen, `openapi.json` regenerates clean client.

## 3. Phase 2 — Frontend in React (web + admin, mobile in lockstep)

`apps/web` (PWA `:5173`), `apps/admin` (`:5174`), `apps/mobile` (Expo), `packages/{api-client,contracts,design-tokens,config}`.

- [ ] Web journey (B1-B14): auth + verify/reset, onboarding wizard + waitlist, Choose Path, Academia dashboard (5 questions + 1 next action), materials/reader, Ask, CBT, Skills/path/lesson/practice/MyLearning (draft to `localStorage` via `lib/draft.ts`), Verification hub/sitting/review/transcript, Opportunities + why-qualify, Work/assignments/rework, Earnings per-line, Talent profile + `share/:token`, Settings/export/delete. Guards `RequireAuth/PublicOnly`, `useApiResource`, skeletons, route splitting (budget 150KB JS / 20KB CSS via `tools/check_web_budget.mjs`).
- [ ] Admin (C1-C8): login + role-gate + TOTP, imports dry-run/apply, users/support, opportunities/candidates/cohorts, review/quality/override-with-reason, money/funding/payouts/second-approver/ledger/exports/recon, content draft/publish, platform G1-G5 controls, audit.
- [ ] Mobile (D1-D5, ADR-0012 lockstep): shell nav + SecureStore + SQLite queue + backoff, deep links `nelavista://`, push, `426` blocking Upgrade screen, same journey screens as web.
- [ ] Contracts: `packages/api-client` generated from OpenAPI (never hand-edit), `packages/contracts` hand types, `versions.json` single version truth, `design-tokens` only shared values.
- **Exit:** `vitest` + `tsc --noEmit` clean x3, budget check passes, every screen typed against generated client.

## 4. Phase 3 — Data: V1 → V2 one-way import

- [ ] `tools/export_v1.py --out v1-export.json` (read-only) → Admin Import dry-run → Apply → reconciliation report (counts + checksums V1 vs V2). Code: `services/imports/v1.py`, `domains/ops/*`, `tests/test_ops_routes.py`, `test_export_v1.py`.
- [ ] V1 password-hash verify + silent rehash on first V2 login, Google `verified_email` link, no plain passwords cross boundary.
- [ ] Curriculum seed: `app/seed/curriculum.py` (AI Data Annotation: 1 skill, 5 lessons, 5 templates, gold tasks, assessment) + AID301 course/topics/chunks/CBT for Academia screens. Test: `test_curriculum_seed.py` (idempotent re-run).
- **Exit:** test V1 account continues with no re-registration, reconciliation clean.

## 5. Phase 4 — Cutover + hardening (ops, not code)

Follow `docs/runbooks/v2-launch-checklist.md` + `domain-switch.md` (they win over old roadmap):

1. `develop→main`, create PROD on Render (api/worker/web/admin, `APP_ENV=prod`, rewrites `/api/*→api`, `/*→/index.html`).
2. `alembic upgrade head`, create 2 staff (`create_staff --role super_admin|ops_admin` for ≥₦50k double-approve + 2FA).
3. Import + seed curriculum, smoke full journey on `*.onrender.com` (+ PWA deep-link, admin audit, no 5xx).
4. Cutover 10-15m: TTL 5m, verify `v1.nelavista.com`, move apex to V2, tag `v1-final`, keep V1+DB 30d.
5. Close owed: real store screenshots, Maestro smoke, DEV load run (`make load-test`, p95 <300ms), security review, closed beta → 1 cohort pilot → go/no-go.

## 6. What NOT to build

Community chat, live classes (unless audit shows usage + journey fit), assignments/social/gamification, company self-service, extra skill paths (engine makes them config), Cloudinary migration + Sentry + DEV preview (post-launch per `docs/README.md`).

## 7. Immediate next actions (for you)

- [ ] Approve scope: full journey above vs MVP slice (e.g. Skills+Verification+Work+Money only)?
- [ ] Confirm team size + `CODEOWNERS` + launch date (G5 open).
- [ ] Provide Apple Developer + Play Console access + EAS project ID (blocks D4/D5).
- [ ] Approve running Phase 0 verification + DEV load run.

Once approved: branch `feat/react-fastapi-parity` from `develop`, work Phase 0→1→2 in ≤400-line PRs behind flags, stop at each gate with summary + files changed + tests + demo + open questions.

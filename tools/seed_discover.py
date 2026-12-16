"""Seed the reviewed Discover listings (verified student opportunities).

    $env:APP_ENV = "prod"
    $env:DATABASE_URL = "<PROD external Postgres URL>"
    $env:PRODGUARD_ALLOW = "1"
    backend\\.venv\\Scripts\\python.exe -m tools.seed_discover [--overwrite]

Reads `backend/app/seed/student_opportunities.json`. Idempotent: upserts by slug,
and leaves alone any row ops has since edited in the console unless `--overwrite`
is passed. Only entries with `verified_on`, a source URL and an application URL are
verified, and only those that pass every publish check are published.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "backend"))

from tools.prodguard import guard  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Seed the reviewed Discover listings.")
    parser.add_argument(
        "--overwrite", action="store_true", help="Also update rows ops edited since."
    )
    parser.add_argument(
        "--i-know-this-is-production",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    args = parser.parse_args(argv)

    guard("seed_discover")

    from app.db.session import SessionLocal
    from app.seed import student_opportunities

    with SessionLocal() as db:
        counts = student_opportunities.run(db, overwrite=args.overwrite)
        db.commit()

    print("seed_discover complete:")
    for key, value in counts.items():
        print(f"  {key}={value}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

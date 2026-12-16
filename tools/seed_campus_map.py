"""Seed V1's live campus maps (University of Abuja, LASU) into V2. No fake data.

    backend\\.venv\\Scripts\\python.exe -m tools.seed_campus_map

Idempotent: points are matched on (university, title) and a map view is only
written when the university has none, so a re-run never overwrites an operator's
edits. Guarded like every seed (ADR-0002): a production target needs
``PRODGUARD_ALLOW=1`` or ``--i-know-this-is-production``.
"""
from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "backend"))

from tools.prodguard import guard  # noqa: E402


def main() -> int:
    guard("seed_campus_map")

    from app.db.session import SessionLocal
    from app.seed import campus_map

    with SessionLocal() as db:
        counts = campus_map.seed(db)
        db.commit()
    print("seed_campus_map complete:", ", ".join(f"{k}={v}" for k, v in counts.items()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Download the DBLP dump and build the local venue index.

Usage (from ``backend/``):
    .venv/bin/python scripts/build_venue_index.py [--scope catalog|all]
        [--segments 12] [--force] [--keep-dump]

The fetch (segmented, resumable, host-failover) lives in
``app/services/dblp_dump.py`` so the app's background refresher and this CLI
share one implementation. After a successful build the dump is deleted again
(``--keep-dump`` keeps it).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import DBLP_DUMP_PATH  # noqa: E402
from app.services import venue_index  # noqa: E402
from app.services.dblp_dump import ensure_dump, fetch_lock, sidecar_path  # noqa: E402


def _progress(seen: int, kept: int) -> None:
    print(f"parsed {seen:,} records, kept {kept:,}", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scope", choices=("catalog", "all"), default=None)
    parser.add_argument("--segments", type=int, default=12)
    parser.add_argument("--force", action="store_true", help="re-download even when the sidecar ETag matches")
    parser.add_argument(
        "--full", action="store_true", help="full rebuild instead of the incremental mdate diff"
    )
    parser.add_argument("--keep-dump", action="store_true", help="keep the .gz after a successful build")
    args = parser.parse_args()

    dest = DBLP_DUMP_PATH
    with fetch_lock():  # exclusive against the app's background refresher
        head = ensure_dump(force=args.force, segments=args.segments)
        report = venue_index.build(
            dump_path=dest,
            etag=head.get("etag"),
            dump_date=head.get("last_modified"),
            scope=args.scope,
            progress=_progress,
            force_full=args.full,
        )
    if not args.keep_dump:
        dest.unlink(missing_ok=True)
        sidecar_path(dest).unlink(missing_ok=True)
        for stale in dest.parent.glob(f"{dest.name}*part*"):
            stale.unlink(missing_ok=True)
    print(json.dumps(report.as_dict(), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

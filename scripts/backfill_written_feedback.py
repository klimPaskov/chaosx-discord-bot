#!/usr/bin/env python3
"""Backfill ``bot_feedback`` from the stored conversation history (message_ask_memory, message_archive,
conversation_messages).

Runs the same cheap heuristics as the live path (``feedback_loop.detect_feedback``) over every stored message that
was addressed to ChaosX: replies in an answer chain, mentions or the bot's name, and lines right after a ChaosX
message. Ambiguous hits are counted but never stored (the live path settles those with a model check).

--dry-run opens the source database read-only and only prints counts and samples. Without it, the strong detections
are written through ``feedback_loop.record_written_feedback`` (the normal storage call) into --write-db (default:
the source database). Re-running is safe: a message is stored once.

Usage:
    .venv/bin/python scripts/backfill_written_feedback.py --dry-run
    .venv/bin/python scripts/backfill_written_feedback.py --db /tmp/copy.db           # write into the copy
    .venv/bin/python scripts/backfill_written_feedback.py --db live.db --write-db /tmp/out.db
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

from chaosx_bot import feedback_loop  # noqa: E402
from feedback_report import _settings_values  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", default="", help="source database (default: CHAOSX_DB_PATH from the bot settings)")
    parser.add_argument("--write-db", default="", help="where to store detections (default: the source database)")
    parser.add_argument("--dry-run", action="store_true", help="read-only: print counts and samples, store nothing")
    parser.add_argument("--samples", type=int, default=12)
    parser.add_argument("--owner-id", type=int, default=0)
    args = parser.parse_args(argv)

    db_path, owner_id, _help = _settings_values()
    if args.db:
        db_path = Path(args.db)
    if args.owner_id:
        owner_id = args.owner_id
    if db_path is None or not db_path.exists():
        print(f"database not found: {db_path}", file=sys.stderr)
        return 2
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=30)
    try:
        candidates = feedback_loop.backfill_candidates(conn, owner_id=owner_id)
    finally:
        conn.close()
    counts = feedback_loop.backfill_counts(candidates, owner_id=owner_id)
    print("Backfill counts:", json.dumps(counts, indent=2, sort_keys=True))
    hits = [c for c in candidates if c.detection is not None]
    strong = [c for c in hits if not c.detection.ambiguous]
    ambiguous = [c for c in hits if c.detection.ambiguous]
    for title, rows in (("Strong (would be stored)", strong), ("Ambiguous (not stored)", ambiguous)):
        print(f"\n## {title}: {len(rows)}")
        for c in rows[-args.samples:]:
            flat = " ".join(c.text.split())[:160]
            who = "owner" if c.user_id == owner_id else str(c.user_id)
            print(f"- {c.created_at[:16]} [{c.detection.kind}/{c.origin}] {who}: {flat}  ({c.detection.reason})")
    if args.dry_run:
        print("\nDry run: nothing stored.")
        return 0
    target = Path(args.write_db) if args.write_db else db_path
    stored = feedback_loop.write_backfill(target, candidates, owner_id=owner_id)
    print(f"\nStored {stored} new row(s) in bot_feedback at {target}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

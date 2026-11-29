#!/usr/bin/env python3
"""Feedback report for maintainers: what members and the owner told ChaosX, as markdown.

Run this first when the owner says "improve the bot". It lists, for the window:

* owner instructions to the bot (written feedback from Hoops McCann),
* unreviewed 👍/👎 ratings with their comments,
* written feedback from members (corrections, complaints, requests, praise),
* help-center questions that got 👎, were asked repeatedly, or went unanswered,
* which README likely lacks the answer, plus open knowledge gaps,
* recent auto-issue triage decisions and the issues filed from Discord (with their state),
* playbook drafts drafted from the owner's answers.

The database is opened read-only unless --mark-reviewed is given; that flag marks the listed ratings and written
feedback as reviewed so the next report only shows new items.

Usage:
    .venv/bin/python scripts/feedback_report.py                    # last 14 days
    .venv/bin/python scripts/feedback_report.py --since 30         # last 30 days
    .venv/bin/python scripts/feedback_report.py --since 2026-11-01
    .venv/bin/python scripts/feedback_report.py --mark-reviewed    # then mark what was listed as reviewed
    .venv/bin/python scripts/feedback_report.py --db /tmp/copy.db --out /tmp/report.md
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from chaosx_bot import feedback_loop  # noqa: E402

DEFAULT_OWNER_ID = 789502982122373150


def _settings_values() -> tuple[Path | None, int, list[int]]:
    """DB path, owner id and help channels from the bot's settings (.env), without printing any secret."""
    try:
        from dotenv import load_dotenv

        for candidate in (ROOT / ".env", Path("/home/ubuntu/chaosx/chaosx-discord-bot/.env")):
            if candidate.exists():
                load_dotenv(candidate)
                break
        from chaosx_bot.config import load_settings

        settings = load_settings()
        help_ids = [int(settings.help_center_channel_id or 0), int(settings.issues_channel_id or 0)]
        return Path(settings.db_path), int(settings.owner_id or DEFAULT_OWNER_ID), [i for i in help_ids if i]
    except Exception:
        env_db = os.environ.get("CHAOSX_DB_PATH")
        return (Path(env_db) if env_db else None), DEFAULT_OWNER_ID, list(feedback_loop.DEFAULT_HELP_CHANNEL_IDS)


def parse_since(value: str, *, now: datetime | None = None) -> str:
    """``14`` (days back) or an ISO date/time -> ISO timestamp (UTC)."""
    now = now or datetime.now(timezone.utc)
    text = (value or "").strip()
    if text.isdigit():
        return (now - timedelta(days=int(text))).isoformat(timespec="seconds")
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise SystemExit(f"--since must be a number of days or an ISO date, got {value!r}") from exc
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--since", default="14", help="days back (default 14) or an ISO date")
    parser.add_argument("--db", default="", help="database path (default: CHAOSX_DB_PATH from the bot settings)")
    parser.add_argument("--owner-id", type=int, default=0)
    parser.add_argument("--mark-reviewed", action="store_true", help="mark the listed ratings/feedback as reviewed")
    parser.add_argument("--out", default="", help="also write the markdown to this file")
    args = parser.parse_args(argv)

    db_path, owner_id, help_ids = _settings_values()
    if args.db:
        db_path = Path(args.db)
    if args.owner_id:
        owner_id = args.owner_id
    if db_path is None or not db_path.exists():
        print(f"database not found: {db_path}", file=sys.stderr)
        return 2
    since_iso = parse_since(args.since)
    if args.mark_reviewed:
        conn = sqlite3.connect(str(db_path), timeout=30)
        conn.execute("PRAGMA busy_timeout = 30000")
    else:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=30)
    try:
        report, covered = feedback_loop.build_report(
            conn, since_iso=since_iso, owner_id=owner_id, help_channel_ids=help_ids
        )
        print(report)
        if args.out:
            Path(args.out).write_text(report, encoding="utf-8")
        if args.mark_reviewed:
            done = feedback_loop.mark_reviewed(conn, covered)
            print(
                f"\n_Marked reviewed: {done.get('answer_feedback', 0)} rating(s), "
                f"{done.get('bot_feedback', 0)} written feedback row(s)._"
            )
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

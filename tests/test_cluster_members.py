"""/cluster lists each member event once, even though the workbook has one row per variant."""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from chaosx_bot.knowledge import Knowledge  # noqa: E402


def test_cluster_members_are_deduplicated_in_order(tmp_path, monkeypatch):
    import chaosx_bot.knowledge as knowledge_module

    monkeypatch.setattr(knowledge_module, "connect", lambda path: sqlite3.connect(path))
    db = tmp_path / "k.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE catalog_events (event_id TEXT, name TEXT)")
    conn.executemany("INSERT INTO catalog_events VALUES (?, ?)", [("4", "Random War"), ("7", "Fury"), ("21", "Random Civil War")])
    conn.commit()
    conn.close()
    lines = Knowledge._cluster_member_lines(SimpleNamespace(db_path=db), "4, 4, 4, 4, 7, 7, 21")  # type: ignore[arg-type]
    assert lines == ["  - `004` Random War", "  - `007` Fury", "  - `021` Random Civil War"]

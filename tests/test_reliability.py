"""Reliability fixes: plain /event id misses, one sqlite connection policy, short index writes, inline vision."""

from __future__ import annotations

import asyncio
import base64
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace


from chaosx_bot import ask_api, db as chaos_db, engagement, indexer, moderation_cases, panel_state
from chaosx_bot.indexer import rebuild_index, refresh_tooling_roots
from chaosx_bot.knowledge import Knowledge

PNG_1PX = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def _catalog_knowledge(tmp_path: Path) -> Knowledge:
    repo = tmp_path / "repo"
    (repo / "docs/spreadsheets").mkdir(parents=True)
    (repo / "docs/readme.md").write_text("Chaos Redux knowledge.", encoding="utf-8")
    header = (
        "ID,Event Name,Details,Evo I,Evo II,Evo III,Evo IV,Evo V,"
        "World-End Scenario,Type,Cluster ID,Member Severity,Status\n"
    )
    rows = "".join(f"{i},Event {i},Details {i},,,,,,,Minor,,,Draft\n" for i in (18, 20, 25))
    (repo / "docs/spreadsheets/chaos_redux_events_catalog.csv").write_text(header + rows, encoding="utf-8")
    db = tmp_path / "catalog.db"
    rebuild_index(repo, db)
    return Knowledge(repo, db)


def test_event_numeric_miss_is_a_plain_catalog_answer(tmp_path: Path):
    knowledge = _catalog_knowledge(tmp_path)
    # A long id used to fall through to name search, then to an unrelated web hit.
    assert knowledge.event("999999") == "No Chaos Redux event with id 999999. Event ids currently go up to 25."
    near = knowledge.event("21")
    assert near == "No Chaos Redux event with id 21. Nearest ids: 18, 20, 25."
    # The /event command only searches the web on this marker; an id miss must never carry it.
    assert "No exact event match" not in near
    assert "Event 20" in knowledge.event("20")


def test_fresh_database_gets_the_index_schema(tmp_path: Path):
    conn = indexer.connect(tmp_path / "fresh.db")
    try:
        names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}
    finally:
        conn.close()
    assert {"source_docs", "idx_source_docs_path", "source_docs_fts"} <= names


def _pragmas(conn: sqlite3.Connection) -> tuple[str, int]:
    return conn.execute("PRAGMA journal_mode").fetchone()[0], conn.execute("PRAGMA busy_timeout").fetchone()[0]


def test_every_sync_opener_uses_wal_and_a_long_busy_timeout(tmp_path: Path):
    path = tmp_path / "bot.db"
    openers = [
        chaos_db.connect,
        indexer.connect,
        moderation_cases._connect,
        moderation_cases._actions_conn,
        panel_state._connect,
        engagement._connect,
    ]
    for opener in openers:
        conn = opener(path)
        try:
            mode, timeout = _pragmas(conn)
        finally:
            conn.close()
        assert mode == "wal", opener
        assert timeout >= 30_000, opener


def test_async_opener_uses_wal_and_a_long_busy_timeout(tmp_path: Path):
    async def run():
        async with chaos_db.async_connect(tmp_path / "bot.db") as conn:
            mode = (await (await conn.execute("PRAGMA journal_mode")).fetchone())[0]
            timeout = (await (await conn.execute("PRAGMA busy_timeout")).fetchone())[0]
        return mode, timeout

    assert asyncio.run(run()) == ("wal", 30_000)


def test_tooling_refresh_writes_only_changes_in_short_batches(tmp_path: Path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    tools = tmp_path / "tools"
    tools.mkdir()
    for name in ("keep", "change", "drop"):
        (tools / f"{name}.md").write_text(f"# {name}\n{name} original zorblax text\n", encoding="utf-8")
    db = tmp_path / "index.db"
    rebuild_index(repo, db, extra_roots=[("kit", tools)])

    (tools / "change.md").write_text("# change\nchanged quixotic text\n", encoding="utf-8")
    (tools / "drop.md").unlink()
    (tools / "new.md").write_text("# new\nbrand new flumph text\n", encoding="utf-8")
    monkeypatch.setattr(indexer, "TOOLING_REFRESH_BATCH", 1)
    commits: list[int] = []
    real_connect = indexer.connect

    def counting_connect(path):
        conn = real_connect(path)
        conn.set_trace_callback(lambda sql: commits.append(1) if sql.strip().upper() == "COMMIT" else None)
        return conn

    monkeypatch.setattr(indexer, "connect", counting_connect)
    written = refresh_tooling_roots(db, [("kit", tools)], old_commit="repo:x|tooling:kit:1", new_commit="repo:x|tooling:kit:2")

    assert written == 2  # changed + new; the unchanged doc is not rewritten
    assert len(commits) >= 4  # one per changed doc, one per deleted doc, one for the meta rows
    conn = sqlite3.connect(db)
    try:
        paths = {row[0] for row in conn.execute("SELECT path FROM source_docs WHERE path LIKE 'tooling/kit/%'")}
        hits = {row[0] for row in conn.execute("SELECT path FROM source_docs_fts WHERE source_docs_fts MATCH 'quixotic OR flumph OR zorblax'")}
    finally:
        conn.close()
    assert paths == {"tooling/kit/keep.md", "tooling/kit/change.md", "tooling/kit/new.md"}
    assert hits == {"tooling/kit/keep.md", "tooling/kit/change.md", "tooling/kit/new.md"}


def _fake_settings(monkeypatch):
    import chaosx_bot.config as config

    monkeypatch.setattr(config, "load_settings", lambda: SimpleNamespace(ask_model="deepseek-flash", ask_provider="deepseek"))


def test_image_safety_sends_images_inline_with_thinking_off(monkeypatch):
    _fake_settings(monkeypatch)
    sent: dict = {}

    def fake_post(base, key_name, payload, timeout):
        sent.update(payload)
        verdict = {"sexual": False, "gore": False, "nazi": False, "confidence": 0.9, "what": "a dot"}
        return {"choices": [{"message": {"content": json.dumps(verdict)}}]}

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self, _limit=-1):
            return PNG_1PX

    # The provider cannot download Discord CDN URLs (400 "Failed to download image"), so a URL is fetched here.
    monkeypatch.setattr(ask_api.urllib.request, "urlopen", lambda request, timeout=0: FakeResponse())
    monkeypatch.setattr(ask_api, "_post_chat_completion", fake_post)
    verdict = asyncio.run(ask_api.describe_image_safety("https://cdn.discordapp.com/attachments/1/2/x.png?ex=1"))

    assert verdict["what"] == "a dot"
    image_url = sent["messages"][1]["content"][1]["image_url"]["url"]
    assert image_url.startswith("data:image/png;base64,")
    assert sent["thinking"] == {"type": "disabled"}  # reasoning used to eat the whole budget -> empty verdict


def test_image_safety_reports_the_provider_error_body(monkeypatch, capsys):
    _fake_settings(monkeypatch)

    def failing_post(base, key_name, payload, timeout):
        raise RuntimeError('HTTP 400: {"error":{"message":"bad image"}}')

    monkeypatch.setattr(ask_api, "_post_chat_completion", failing_post)
    uri = "data:image/png;base64," + base64.b64encode(PNG_1PX).decode()
    assert asyncio.run(ask_api.describe_image_safety(uri)) == {}
    assert "bad image" in capsys.readouterr().out


def test_legacy_issue_modal_is_gone():
    from chaosx_bot import bot

    assert not hasattr(bot, "IssueReportModal")
    assert hasattr(bot, "IssueFormModal")

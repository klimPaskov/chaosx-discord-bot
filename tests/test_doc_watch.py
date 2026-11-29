"""3D workflow brief + the forum-post watcher (Hoops McCann, 2026-11-29)."""

import asyncio
from pathlib import Path

from chaosx_bot import doc_watch, topic_guides
from chaosx_bot.storage import Store


def test_guide_only_for_3d_questions():
    assert "Tripo is the recommended provider" in topic_guides.guide_for("how do I make a 3D unit with tripo?")
    assert topic_guides.guide_for("my blender install fails") != ""
    assert topic_guides.guide_for("what does event 7 do") == ""
    guide = topic_guides.three_d_guide()
    assert "doctor.py" in guide and "not recommended" in guide and "Never promise perfect results" in guide


def test_post_fits_discord_and_keeps_updates_newest_first():
    body = doc_watch.post_body()
    assert len(body) < 1700 and "Meshy" in body and "Status:" in body
    rendered = doc_watch.render_post([("2026-12-02", "new"), ("2026-12-01", "old")])
    assert rendered.index("Update 2026-12-02") < rendered.index("Update 2026-12-01")
    many = doc_watch.render_post([(f"2026-12-{i:02d}", "x" * 200) for i in range(1, 20)])
    assert len(many) <= doc_watch.DISCORD_LIMIT
    assert len(doc_watch.links_text()) < 4096 and doc_watch.links_text().count("](") == 7


def test_parse_update_needs_user_facing():
    assert doc_watch.parse_update('{"user_facing": false, "update": "x"}') is None
    assert doc_watch.parse_update('noise {"user_facing": true, "update": "Shared Canvas links are out."}') == "Shared Canvas links are out."
    assert doc_watch.parse_update("not json") is None


def test_first_run_is_a_baseline_then_a_change_asks_the_model(tmp_path: Path):
    root = tmp_path / "kit"
    (root / "docs").mkdir(parents=True)
    (root / "docs/3d-canvas.md").write_text("Canvas page\n", encoding="utf-8")
    store = Store(tmp_path / "db.sqlite")
    calls: list[str] = []

    async def model(system: str, prompt: str) -> str:
        calls.append(prompt)
        return '{"user_facing": true, "update": "Shared Canvas links are published on the Canvas page."}'

    async def run():
        await store.init()
        first = await doc_watch.check(store, root, model, include_releases=False)
        assert first["first_run"] and first["update"] is None and not calls
        same = await doc_watch.check(store, root, model, include_releases=False)
        assert same["changed"] == []
        (root / "docs/3d-canvas.md").write_text("Canvas page\nShare: https://studio.tripo3d.ai/canvas/s/abc\n", encoding="utf-8")
        third = await doc_watch.check(store, root, model, include_releases=False)
        assert third["update"] and calls and "studio.tripo3d.ai/canvas/s/abc" in calls[0]
        assert (await doc_watch.updates(store))[0][1].startswith("Shared Canvas links")

    asyncio.run(run())

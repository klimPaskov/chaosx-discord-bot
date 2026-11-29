"""Community votes on jam ideas and submissions (Hoops, 2026-11-29)."""

import asyncio
from pathlib import Path
from types import SimpleNamespace

from chaosx_bot import community_vote as cv
from chaosx_bot.storage import Store


def _msg(channel_id, *, parent_id=None, mid=1, bot=False, content="A jam idea with enough words", reference=None):
    return SimpleNamespace(
        id=mid, content=content, attachments=[], reference=reference, webhook_id=None,
        author=SimpleNamespace(id=5, bot=bot), channel=SimpleNamespace(id=channel_id, parent_id=parent_id),
    )


def test_only_jam_ideas_and_submissions_get_a_vote():
    assert cv.vote_target(_msg(cv.JAM_IDEAS_CHANNEL_ID)) == "idea"
    assert cv.vote_target(_msg(cv.JAM_IDEAS_CHANNEL_ID, reference=object())) is None
    assert cv.vote_target(_msg(cv.JAM_IDEAS_CHANNEL_ID, content="lol")) is None
    assert cv.vote_target(_msg(cv.JAM_IDEAS_CHANNEL_ID, bot=True)) is None
    starter = _msg(777, parent_id=cv.JAM_SUBMISSIONS_FORUM_ID, mid=777)
    assert cv.vote_target(starter) == "submission"
    assert cv.vote_target(_msg(777, parent_id=cv.JAM_SUBMISSIONS_FORUM_ID, mid=778)) is None
    # suggestions, issues and everything else stay automatic
    assert cv.vote_target(_msg(1395465288698298479)) is None
    assert cv.vote_target(_msg(1490285093955309850)) is None


def test_tier_weights_follow_the_chaos_ladder():
    assert cv.weight_for_tier("Calm World") == 1
    assert cv.weight_for_tier("World Collapse") == 6
    assert cv.weight_for_tier(None) == 1
    assert cv.tally([(1, 6), (1, 1), (-1, 2)])["score"] == 5


def test_votes_toggle_switch_and_decide(tmp_path: Path):
    store = Store(tmp_path / "db.sqlite")

    async def run():
        await store.init()
        await cv.ensure_schema(store)
        await cv.record_item(store, panel_message_id=10, channel_id=1, target_message_id=9, author_id=5, kind="idea")
        assert await cv.has_panel(store, 9)
        assert await cv.cast(store, panel_message_id=10, voter_id=7, value=1, tier="Total Chaos") == "added"
        assert (await cv.totals(store, 10))["score"] == 5
        assert await cv.cast(store, panel_message_id=10, voter_id=7, value=-1, tier="Total Chaos") == "switched"
        assert (await cv.totals(store, 10))["score"] == -5
        assert await cv.cast(store, panel_message_id=10, voter_id=7, value=-1, tier="Total Chaos") == "removed"
        assert (await cv.totals(store, 10))["score"] == 0
        await cv.decide(store, panel_message_id=10, status="accepted", decided_by=1)
        assert (await cv.item(store, 10))["status"] == "accepted"

    asyncio.run(run())


def test_panel_text_states_the_final_say():
    text = cv.panel_text("submission", cv.tally([(1, 3)]))
    assert "score **+3**" in text and "Final decision: Hoops McCann" in text
    assert "Accepted" in cv.panel_text("idea", cv.tally([]), "accepted")
    view = cv.panel_view(5, closed=True)
    assert len(view.children) == 4 and all(child.item.disabled for child in view.children)

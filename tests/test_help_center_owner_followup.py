"""Hoops' question right under a ChaosX answer in #help-center is answered; his help for members is not."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from chaosx_bot.bot import owner_followup_parent, owner_line_is_for_bot

BOT, OWNER, MEMBER = 1, 2, 3
NOW = datetime(2026, 12, 6, 10, 9, 44, tzinfo=timezone.utc)


class _Channel:
    def __init__(self, previous):
        self.previous = previous

    def history(self, *, limit, before):
        async def gen():
            for item in self.previous[:limit]:
                yield item

        return gen()


def _msg(content, previous, *, mentions=(), reference=None):
    return SimpleNamespace(
        content=content, author=SimpleNamespace(id=OWNER), mentions=list(mentions), reference=reference,
        created_at=NOW, channel=_Channel(previous),
    )


def _bot_answer(minutes_ago=2, mid=77, author=BOT):
    return SimpleNamespace(id=mid, author=SimpleNamespace(id=author), created_at=NOW - timedelta(minutes=minutes_ago))


def _run(message):
    return asyncio.run(owner_followup_parent(message, BOT))


def test_owner_question_under_the_bot_answer_is_a_followup():
    text = "i meant how do the agents work there? explain the layers, who are the players, who are the executors"
    assert _run(_msg(text, [_bot_answer()])) == 77


def test_owner_helping_a_member_stays_unanswered():
    assert _run(_msg("Also restart the app after that.", [_bot_answer()])) is None  # a note, not a question
    assert _run(_msg("what OS are you on?", [_bot_answer()], mentions=[SimpleNamespace(id=MEMBER)])) is None
    assert _run(_msg("what OS are you on?", [_bot_answer()], reference=SimpleNamespace(message_id=5))) is None
    assert _run(_msg("what OS are you on?", [_bot_answer(author=MEMBER)])) is None  # member spoke last
    assert _run(_msg("what OS are you on?", [_bot_answer(minutes_ago=45)])) is None  # stale answer
    assert _run(_msg("what OS are you on?", [])) is None


def test_owner_line_detection():
    assert owner_line_is_for_bot("explain the campaign layers")
    assert owner_line_is_for_bot("no, I meant the executors")
    assert owner_line_is_for_bot("does it work on linux?")
    assert not owner_line_is_for_bot("yeah that's right")
    assert not owner_line_is_for_bot("Also restart the app after that.")

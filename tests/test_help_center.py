"""#help-center behaviour (Hoops, 2026-11-29)."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from chaosx_bot import help_center as hc  # noqa: E402


def test_real_questions_from_vibe_coding_are_help():
    for text in (
        "what model is the best for modding?",
        "hey i got claude. what model is preferable for it?",
        "should i click this?",
        "how do i make it so comfyui actually places the portraits in the right file",
        "the mcp server is different from the mod setup?",
        "i believe i already ran the whole setup scan when updating to claude in the mod setup, but i don't see anywhere to continue",
        "transaction error: readiness is blocked; success lock was not written",
    ):
        assert hc.classify(text, has_attachments=False, in_followup=False) == "help", text


def test_screenshot_alone_is_help():
    assert hc.classify("", has_attachments=True, in_followup=False) == "help"


def test_acknowledgements_are_silent():
    for text in ("ok", "thanks!", "thank you man", "got it 👍", "ok cool", "hm"):
        kind = hc.classify(text, has_attachments=False, in_followup=False)
        assert kind in {"ack", "casual"}, text
    assert hc.classify("thanks!", has_attachments=False, in_followup=True) == "ack"


def test_short_followup_inside_a_conversation_is_help():
    assert hc.classify("the second one", has_attachments=False, in_followup=True) == "help"
    assert hc.classify("the second one", has_attachments=False, in_followup=False) == "casual"


def test_banter_is_casual():
    for text in ("lol", "hello", "yo chaosx", "gg ez", "damn boi he thick"):
        assert hc.classify(text, has_attachments=False, in_followup=False) == "casual", text


def test_casual_redirects_once_then_removes_repeats():
    centre = hc.HelpCenter()
    assert centre.casual_action(1, now=0) == "redirect"
    assert centre.casual_action(1, now=10) == "ignore"
    assert centre.casual_action(1, now=20) == "remove"
    # window passes: counts reset, redirect cooldown still holds for an hour
    assert centre.casual_action(1, now=2000) == "ignore"
    assert centre.casual_action(1, now=2000 + 3600) == "redirect"


def test_is_help_center_matches_channel_and_threads():
    assert hc.is_help_center(SimpleNamespace(id=5), 5)
    assert hc.is_help_center(SimpleNamespace(id=9, parent_id=5), 5)
    assert not hc.is_help_center(SimpleNamespace(id=9, parent_id=6), 5)
    assert not hc.is_help_center(SimpleNamespace(id=5), 0)


def _msg(text, files=()):
    return SimpleNamespace(
        content=text,
        attachments=[SimpleNamespace(filename=f) for f in files],
        channel=SimpleNamespace(id=5),
        author=SimpleNamespace(id=7),
    )


def test_burst_is_answered_once_with_every_line():
    centre = hc.HelpCenter()
    fired: list[list] = []

    async def fire(batch):
        fired.append(batch)

    async def run():
        centre.queue(_msg("ok actually what would be the best way to do this"), fire, delay=0.05)
        await asyncio.sleep(0.01)
        centre.queue(_msg("i got into this thing", ["image.png"]), fire, delay=0.05)
        await asyncio.sleep(0.01)
        centre.queue(_msg("should i click this?"), fire, delay=0.05)
        await asyncio.sleep(0.2)

    asyncio.run(run())
    assert len(fired) == 1 and len(fired[0]) == 3
    request = hc.batch_request(fired[0])
    assert "[attached: image.png]" in request and request.endswith("should i click this?")


def test_support_guide_carries_the_playbook_and_no_banter_rule():
    guide = hc.support_guide(bot_spam_channel_id=42)
    assert "No banter" in guide and "<#42>" in guide
    assert "readiness is blocked" in guide and "v0.9.7" in guide  # the Mod Setup bug, fixed in 0.9.7
    assert "Sonnet" in guide


def test_guidelines_point_casual_chat_to_bot_spam():
    text = hc.guidelines_text(42)
    assert "<#42>" in text and "no need to mention ChaosX" in text


def test_laughing_is_never_answered():
    assert hc.classify("lol", has_attachments=False, in_followup=True) == "ack"
    assert hc.classify("lmao", has_attachments=False, in_followup=False) == "casual"
    assert hc.classify("😂😂", has_attachments=False, in_followup=False) == "casual"

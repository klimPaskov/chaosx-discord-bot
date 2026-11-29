"""Quick-action buttons on "Unsure — no action taken" moderator notices (Hoops, 2026-11-28)."""

from __future__ import annotations

import asyncio
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import discord  # noqa: E402

from chaosx_bot import moderation_cases  # noqa: E402
from chaosx_bot import moderation_guard as guard  # noqa: E402
from chaosx_bot.bot import (  # noqa: E402
    ModerationQuickAction,
    apply_moderation_quick_action,
    mod_quick_allowed,
    mod_quick_reason,
    moderation_quick_actions_view,
)

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)


def _msg(content: str) -> guard.Message:
    return guard.Message(id=1, channel_id=2, author_id=3, content=content, created_at=NOW)


def test_pasted_tool_error_with_exit_code_is_not_personal_information():
    text = (
        "transaction error: readiness is blocked; success lock was not written: mcp.hoi4: MCP package setup "
        "failed (exit=1, timed_out=false): A reviewed MCP setup command failed with exit code 2316632080."
    )
    assert guard.analyse([_msg(text)]).action == "none"


def test_real_phone_numbers_still_flagged():
    for text in ("call me on +1 555 123 4567 tonight", "my number is 5551234567", "555-123-4567 is my cell"):
        verdict = guard.analyse([_msg(text)])
        assert verdict.rule == "5.1" and verdict.unsure, text


def test_view_has_five_actions_and_a_jump_link():
    view = moderation_quick_actions_view(
        user_id=11, channel_id=22, message_id=33, rule="5.1", jump_url="https://discord.com/channels/1/22/33"
    )
    ids = [getattr(item, "custom_id", None) for item in view.children]
    assert ids[:5] == [f"cxmod:{a}:11:22:33:5.1" for a in ("del", "warn", "mute", "ban", "ok")]
    assert view.children[5].url.endswith("/22/33")
    assert view.timeout is None
    assert all(len(i) <= 100 for i in ids[:5])


def test_custom_id_round_trips_through_the_dynamic_factory():
    item = ModerationQuickAction("mute", 123456789012345678, 987654321098765432, 112233445566778899, "5.1")
    match = item.template.fullmatch(item.item.custom_id)
    rebuilt = asyncio.run(ModerationQuickAction.from_custom_id(None, None, match))
    assert (rebuilt.act, rebuilt.user_id, rebuilt.channel_id, rebuilt.message_id, rebuilt.rule) == (
        "mute",
        123456789012345678,
        987654321098765432,
        112233445566778899,
        "5.1",
    )


def test_reason_is_read_back_from_the_notice():
    notice = guard.unsure_request(
        guard.Verdict(action="delete", rule="5.1", reason="looks like someone's personal information", confidence=0.75),
        author="x",
        author_id=1,
        sample="s",
    )
    assert mod_quick_reason(notice) == "looks like someone's personal information"
    assert "pick an action below" in notice


def test_permissions_owner_or_matching_permission():
    owner = SimpleNamespace(user=SimpleNamespace(id=9, guild_permissions=None))
    assert mod_quick_allowed(owner, "ban", 9)
    mod = SimpleNamespace(
        user=SimpleNamespace(
            id=5, guild_permissions=SimpleNamespace(manage_messages=True, moderate_members=False, ban_members=False)
        )
    )
    assert mod_quick_allowed(mod, "del", 9)
    assert not mod_quick_allowed(mod, "mute", 9)
    assert not mod_quick_allowed(mod, "ban", 9)


class _Partial:
    def __init__(self, log):
        self.log = log

    async def delete(self):
        self.log.append("delete")


class _Channel:
    def __init__(self, log):
        self.log = log

    def get_partial_message(self, mid):
        return _Partial(self.log)

    async def send(self, text, **kwargs):
        self.log.append(("notice", text))


class _Member:
    def __init__(self, log):
        self.log = log

    async def send(self, text):
        self.log.append(("dm", text))

    async def timeout(self, delta, reason=""):
        self.log.append(("timeout", delta.total_seconds()))


class _Guild:
    def __init__(self, log):
        self.log = log

    def get_member(self, uid):
        return None

    async def fetch_member(self, uid):
        return _Member(self.log)


def _bot(tmp_path, log):
    return SimpleNamespace(
        settings=SimpleNamespace(db_path=str(tmp_path / "db.sqlite"), owner_id=9),
        get_channel=lambda cid: _Channel(log),
    )


def test_timeout_deletes_dms_mutes_notices_and_records(tmp_path):
    log: list = []
    bot = _bot(tmp_path, log)
    steps = asyncio.run(
        apply_moderation_quick_action(
            bot, _Guild(log), act="mute", user_id=3, channel_id=2, message_id=1, rule="5.1", reason="pii", actor_id=9
        )
    )
    assert steps == ["message deleted", "DM sent", "1h timeout applied", "channel notice posted"]
    assert ("timeout", 3600.0) in log
    assert moderation_cases.recent_actions(bot.settings.db_path, limit=1)[0][2] == "timeout"


def test_no_action_only_records(tmp_path):
    log: list = []
    bot = _bot(tmp_path, log)
    steps = asyncio.run(
        apply_moderation_quick_action(
            bot, _Guild(log), act="ok", user_id=3, channel_id=2, message_id=1, rule="5.1", reason="pii", actor_id=9
        )
    )
    assert steps == ["recorded as no action"] and log == []
    row = moderation_cases.recent_actions(bot.settings.db_path, limit=1)[0]
    assert row[2] == "dismissed"
    assert moderation_cases.warning_count(bot.settings.db_path, 3) == 0

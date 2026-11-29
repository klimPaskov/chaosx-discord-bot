"""Native owner ops that replaced Hermes CLI agent runs (the host has no Hermes CLI)."""

from __future__ import annotations

import ast
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import discord
import pytest
import yaml

from chaosx_bot import owner_ops
from chaosx_bot.event_note_ops import build_admin_event_idea_prompt, event_idea_reference_context
from chaosx_bot.hermes_bridge import (
    HERMES_UNAVAILABLE_MESSAGE,
    HERMES_UNAVAILABLE_RC,
    _temporary_reasoning_effort,
    active_hermes_runs,
    hermes_cli_available,
    run_hermes,
)
from chaosx_bot.storage import Store

BOT_SOURCE = Path(__file__).resolve().parents[1] / "src" / "chaosx_bot" / "bot.py"


# ------------------------------------------------------------------------------------- hermes bridge
@pytest.mark.asyncio
async def test_run_hermes_missing_cli_returns_one_line_instead_of_raising(tmp_path: Path):
    result = await run_hermes(
        hermes_bin=tmp_path / "no-such-hermes",
        profile="profile-without-config",
        repo=tmp_path,
        prompt="anything",
        timeout_seconds=5,
        reasoning_effort="high",  # used to read the missing profile config.yaml and raise FileNotFoundError
    )
    assert result.returncode == HERMES_UNAVAILABLE_RC
    assert not result.ok
    assert result.stderr == HERMES_UNAVAILABLE_MESSAGE
    assert "\n" not in result.stderr and "Traceback" not in result.stderr
    assert active_hermes_runs() == ()


def test_hermes_cli_available_checks_executable(tmp_path: Path):
    assert not hermes_cli_available(tmp_path / "missing")
    assert not hermes_cli_available("")
    script = tmp_path / "hermes"
    script.write_text("#!/bin/sh\n", encoding="utf-8")
    assert not hermes_cli_available(script)  # not executable
    script.chmod(0o755)
    assert hermes_cli_available(script)


@pytest.mark.asyncio
async def test_reasoning_effort_override_skips_missing_profile_config(tmp_path: Path):
    missing = tmp_path / "profiles" / "x" / "config.yaml"
    async with _temporary_reasoning_effort(missing, "high"):
        pass
    assert not missing.exists()
    present = tmp_path / "config.yaml"
    present.write_text(yaml.safe_dump({"agent": {"reasoning_effort": "low"}}), encoding="utf-8")
    async with _temporary_reasoning_effort(present, "high"):
        assert yaml.safe_load(present.read_text())["agent"]["reasoning_effort"] == "high"
    assert yaml.safe_load(present.read_text())["agent"]["reasoning_effort"] == "low"


# ------------------------------------------------------------------------------------- command wiring
def _function_source(name: str) -> str:
    source = BOT_SOURCE.read_text(encoding="utf-8")
    tree = ast.parse(source)
    nodes = [n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and n.name == name]
    assert len(nodes) == 1, name
    return ast.get_source_segment(source, nodes[0]) or ""


def test_text_commands_use_direct_model_and_ops_commands_are_native():
    for name in ("playtest_schedule", "admin_event_idea"):
        body = _function_source(name)
        assert "use_ask_model=True" in body, name
    for name in ("playtest_cancel", "admin_sync", "admin_reindex", "admin_permissions_audit", "admin_jobs"):
        body = _function_source(name)
        assert "run_owner_hermes" not in body and "run_hermes" not in body, name
        assert "run_owner_op" in body, name
    command = _function_source("run_hermes_command")
    assert "owner_direct = owner_only and use_ask_model and not owner_stream" in command
    assert "or owner_direct:" in command


def test_playtest_schedule_prompt_states_current_time():
    from chaosx_bot.bot import build_playtest_schedule_prompt

    prompt = build_playtest_schedule_prompt(
        request="Test Fury tomorrow 8pm",
        playtest_id="pt-1",
        now=datetime(2026, 11, 29, 15, 0, tzinfo=timezone.utc),
    )
    assert "Current time: Sunday 2026-11-29 15:00 UTC" in prompt
    assert "18:00 in Hoops' local time, UTC+3" in prompt
    assert '"start_iso"' in prompt


# ------------------------------------------------------------------------------------- event idea
def test_event_idea_direct_prompt_inlines_vault_and_catalog(tmp_path: Path):
    vault = tmp_path / "vault"
    specs = vault / "Events" / "Event Specs"
    specs.mkdir(parents=True)
    (specs / "020 - Black Plague.md").write_text("# Black Plague\nRats.\n\n## Your Task\nsecret footer", encoding="utf-8")
    (specs / "021 - Moon Base.md").write_text("# Moon Base\nLunar.\n", encoding="utf-8")
    (vault / "Events" / "Events.md").write_text("# Events\nOverview of events.\n", encoding="utf-8")
    context = event_idea_reference_context(
        vault, "Events/Event Specs", catalog_lines=["1 Zombie Outbreak (Major)", "2 Fury (Repeatable)"]
    )
    assert "020 - Black Plague" in context and "021 - Moon Base" in context
    assert "Overview of events." in context
    assert "2 Fury (Repeatable)" in context
    assert "secret footer" not in context  # style references drop the owner's task footer

    prompt = build_admin_event_idea_prompt(
        event_id=22, vault_path=vault, event_specs_folder="Events/Event Specs", reference_context=context
    )
    assert "this run has no tools" in prompt
    assert "Broadly inspect the live Chaos Redux repo" not in prompt
    assert "event ID 22" in prompt and "## Reference material" in prompt
    assert "2 Fury (Repeatable)" in prompt
    assert "## Evolution stages" in prompt  # the output contract is unchanged
    # Without reference context the tool-agent prompt stays exactly as before.
    legacy = build_admin_event_idea_prompt(event_id=22, vault_path=vault, event_specs_folder="Events/Event Specs")
    assert "Broadly inspect the live Chaos Redux repo" in legacy and "## Reference material" not in legacy


# ------------------------------------------------------------------------------------- sync / reindex
class FakeSystemd:
    """Scripted `systemctl`/`systemd-run` runner."""

    def __init__(self, states: dict[str, list[str]], start_rc: int = 0, start_err: str = "") -> None:
        self.states = states
        self.calls: list[list[str]] = []
        self.start_rc = start_rc
        self.start_err = start_err

    async def __call__(self, argv, timeout):
        argv = list(argv)
        self.calls.append(argv)
        if argv[:2] == ["systemctl", "show"]:
            unit = argv[2]
            if "--value" in argv:
                return 0, "Mon 2026-11-30 03:31:23 UTC\n", ""
            seq = self.states.get(unit) or ["LoadState=not-found\nActiveState=inactive\nSubState=dead\n"]
            text = seq.pop(0) if len(seq) > 1 else seq[0]
            return 0, text, ""
        if argv[:2] == ["sudo", "-n"]:
            return self.start_rc, "", self.start_err
        return 1, "", "unexpected"

    def started(self) -> list[list[str]]:
        return [c for c in self.calls if c[:2] == ["sudo", "-n"]]


def _show(active="inactive", sub="dead", result="success", started="Sun 2026-11-29 13:13:00 UTC"):
    return (
        f"LoadState=loaded\nActiveState={active}\nSubState={sub}\nResult={result}\n"
        f"ExecMainStartTimestamp={started}\nExecMainExitTimestamp=\nActiveEnterTimestamp=\n"
        "ExecStart={ path=/home/ubuntu/chaosx/bin/chaosx-knowledge-refresh.sh ; argv[]=/x ; }\n"
    )


def test_plan_mode_detection():
    for text in ("plan", "plan only - do not run", "dry run", "PREVIEW"):
        assert owner_ops.is_plan_mode(text)
    for text in ("incremental", "all", "", "full"):
        assert not owner_ops.is_plan_mode(text)


def test_refresh_log_tail_returns_last_run(tmp_path: Path):
    log = tmp_path / "knowledge-refresh.log"
    log.write_text(
        "=== 2026-11-28T03:30:00Z refresh start\nold line\n=== 2026-11-28T03:30:12Z refresh done\n"
        "=== 2026-11-29T13:13:00Z refresh start\nnothing changed\n=== 2026-11-29T13:13:12Z refresh done\n",
        encoding="utf-8",
    )
    tail = owner_ops.refresh_log_tail(log)
    assert tail[0].endswith("refresh start") and "2026-11-29" in tail[0]
    assert "old line" not in tail
    assert owner_ops.refresh_log_tail(tmp_path / "missing.log") == []


@pytest.mark.asyncio
async def test_sync_plan_mode_starts_nothing(tmp_path: Path):
    fake = FakeSystemd({owner_ops.REFRESH_UNIT: [_show()]})
    report = await owner_ops.knowledge_refresh(force=False, plan=True, log_path=tmp_path / "x.log", runner=fake)
    assert report.action == "plan"
    assert fake.started() == []
    text = owner_ops.format_refresh_report(report)
    assert "plan only, nothing started" in text and owner_ops.REFRESH_UNIT in text
    assert "next nightly run: Mon 2026-11-30" in text


@pytest.mark.asyncio
async def test_sync_starts_unit_and_reports_finish(tmp_path: Path):
    log = tmp_path / "k.log"
    log.write_text("=== 2026-11-29T15:00:00Z refresh start\nnothing changed\n=== done\n", encoding="utf-8")
    fake = FakeSystemd(
        {
            owner_ops.REFRESH_UNIT: [
                _show(),  # pre-check
                _show(active="activating", sub="start", started="Sun 2026-11-29 15:00:00 UTC"),
                _show(result="success", started="Sun 2026-11-29 15:00:00 UTC"),
            ]
        }
    )
    report = await owner_ops.knowledge_refresh(
        force=False, plan=False, log_path=log, runner=fake, wait_seconds=5, poll_seconds=0
    )
    assert fake.started() == [["sudo", "-n", "systemctl", "start", "--no-block", owner_ops.REFRESH_UNIT]]
    assert report.action == "started" and report.finished
    text = owner_ops.format_refresh_report(report)
    assert "Result: `success`" in text and "nothing changed" in text


@pytest.mark.asyncio
async def test_sync_refuses_while_running(tmp_path: Path):
    fake = FakeSystemd({owner_ops.REFRESH_UNIT: [_show(active="activating", sub="start")]})
    report = await owner_ops.knowledge_refresh(force=False, plan=False, log_path=tmp_path / "x", runner=fake)
    assert report.action == "busy" and fake.started() == []


@pytest.mark.asyncio
async def test_reindex_runs_transient_unit_with_force_rebuild(tmp_path: Path):
    fake = FakeSystemd(
        {
            owner_ops.REFRESH_UNIT: [_show()],
            owner_ops.REINDEX_UNIT: [
                "LoadState=not-found\nActiveState=inactive\nSubState=dead\n",
                _show(active="activating", sub="start"),
            ],
        }
    )
    report = await owner_ops.knowledge_refresh(
        force=True, plan=False, log_path=tmp_path / "x", runner=fake, wait_seconds=5, poll_seconds=0
    )
    (call,) = fake.started()
    assert "systemd-run" in call and "--setenv=FORCE_REBUILD=1" in call
    assert f"--unit={owner_ops.REINDEX_UNIT}" in call
    assert call[-1] == "/home/ubuntu/chaosx/bin/chaosx-knowledge-refresh.sh"
    assert report.action == "started" and not report.finished
    assert "~25 min" in owner_ops.format_refresh_report(report)


@pytest.mark.asyncio
async def test_start_failure_is_reported_in_one_line(tmp_path: Path):
    fake = FakeSystemd({owner_ops.REFRESH_UNIT: [_show()]}, start_rc=1, start_err="sudo: a password is required\n")
    report = await owner_ops.knowledge_refresh(force=False, plan=False, log_path=tmp_path / "x", runner=fake)
    assert report.action == "failed" and report.detail == "sudo: a password is required"


# ------------------------------------------------------------------------------------- permissions audit
def _role(rid, name, pos, perms=None, managed=False):
    return SimpleNamespace(id=rid, name=name, position=pos, permissions=perms or discord.Permissions.none(), managed=managed)


class _Channel:
    def __init__(self, cid, name, overwrite):
        self.id, self.name, self._ow = cid, name, overwrite

    def overwrites_for(self, _target):
        return self._ow


def test_permissions_audit_flags_roles_overwrites_and_bot_hierarchy():
    everyone = _role(1, "@everyone", 0, discord.Permissions(mention_everyone=True))
    admin = _role(2, "Admins", 10, discord.Permissions(administrator=True))
    mods = _role(3, "Mods", 8, discord.Permissions(ban_members=True, kick_members=True))
    bot_role = _role(4, "ChaosX", 6, discord.Permissions(manage_roles=True))
    tier_low = _role(5, "Spark", 2)
    tier_high = _role(6, "Apocalypse", 7)
    plain = _role(7, "Cosmetic", 1)
    guild = SimpleNamespace(default_role=everyone, roles=[everyone, admin, mods, bot_role, tier_low, tier_high, plain])
    channels = [
        _Channel(100, "general", discord.PermissionOverwrite(send_messages=True)),
        _Channel(101, "open-mod", discord.PermissionOverwrite(manage_channels=True, mention_everyone=True)),
    ]
    me = SimpleNamespace(top_role=bot_role, guild_permissions=discord.Permissions(manage_roles=True))
    text = owner_ops.audit_from_guild(
        guild,
        bot_member=me,
        channels=channels,
        managed_role_ids=[999],
        managed_role_names=["Spark", "Apocalypse"],
    )
    assert "⚠️ @everyone · pos 0 — Mention Everyone" in text
    assert "⚠️ @Admins · pos 10 — Administrator" in text
    assert "@Mods · pos 8 — Ban, Kick" in text
    assert "Cosmetic" not in text
    assert "<#101> — Manage Channels, Mention Everyone" in text and "<#100>" not in text
    assert "top role @ChaosX · pos 6 — Manage Roles" in text
    assert "at/above the bot (assignments fail with 403): @Apocalypse (pos 7)" in text
    assert "manages 1 role(s) below it: @Spark" in text
    assert "configured but missing: role id 999" in text


# ------------------------------------------------------------------------------------- jobs
def test_cancel_target_only_allows_safe_jobs():
    assert owner_ops.cancel_target("refresh") == ("unit", owner_ops.REFRESH_UNIT)
    assert owner_ops.cancel_target("reindex") == ("unit", owner_ops.REINDEX_UNIT)
    assert owner_ops.cancel_target("history-backfill") == ("task", "chaosx-history-backfill")
    kind, reason = owner_ops.cancel_target("chaosx-memory-maintenance")
    assert kind == "unsupported" and "not safe to stop" in reason
    assert owner_ops.cancel_target("")[0] == "unsupported"
    assert owner_ops.cancel_target("whatever")[0] == "unsupported"


def test_format_jobs_lists_everything_compactly():
    snapshot = owner_ops.JobsSnapshot(
        tasks=[("chaosx-routine-posts", False), ("chaosx-memory-maintenance", False), ("chaosx-mcp-warmup", True)],
        automations=[("playtest_reminders", True), ("weekly_digest", False)],
        routines=[("routine_dev_digest", "posted", "2026-11-28T10:00")],
        units=[owner_ops.parse_unit_show(owner_ops.REFRESH_UNIT, _show())],
        timer_next="Mon 2026-11-30 03:31:23 UTC",
        processes=[(4242, "MCP server (hoi4-agent-tools)", 3700.0)],
    )
    text = owner_ops.format_jobs(snapshot)
    assert "Bot loops/tasks (2)" in text and "chaosx-mcp-warmup" not in text
    assert "on (1): `playtest_reminders`" in text and "off (1): `weekly_digest`" in text
    assert "`routine_dev_digest` posted @ 2026-11-28T10:00" in text
    assert "idle (last run Sun 2026-11-29 13:13:00 UTC → `success`)" in text
    assert "MCP server (hoi4-agent-tools) (pid 4242, 1h1m)" in text
    assert "action:cancel" in text and len(text) < 1900


@pytest.mark.asyncio
async def test_stop_unit_only_when_running():
    idle = FakeSystemd({owner_ops.REFRESH_UNIT: [_show()]})
    ok, message = await owner_ops.stop_unit(owner_ops.REFRESH_UNIT, runner=idle)
    assert not ok and "nothing to stop" in message and idle.started() == []
    busy = FakeSystemd({owner_ops.REFRESH_UNIT: [_show(active="activating", sub="start")]})
    ok, message = await owner_ops.stop_unit(owner_ops.REFRESH_UNIT, runner=busy)
    assert ok and busy.started() == [["sudo", "-n", "systemctl", "stop", "--no-block", owner_ops.REFRESH_UNIT]]


def test_scan_processes_reports_labels_not_command_lines(tmp_path: Path):
    proc = tmp_path / "proc"
    (proc / "123").mkdir(parents=True)
    (proc / "123" / "cmdline").write_bytes(b"node\0/opt/x/dist/bin/stdio.js\0--secret-prompt\0")
    (proc / "123" / "stat").write_text("123 (node) S " + " ".join(["0"] * 18) + " 100 0 0", encoding="utf-8")
    (proc / "456").mkdir()
    (proc / "456" / "cmdline").write_bytes(b"bash\0")
    (proc / "uptime").write_text("1000.0 0.0", encoding="utf-8")
    found = owner_ops.scan_processes(proc)
    assert [(pid, label) for pid, label, _age in found] == [(123, "MCP server (hoi4-agent-tools)")]


# ------------------------------------------------------------------------------------- playtest cancel
def test_playtest_record_and_event_matching():
    rows = [
        {"playtest_id": "playtest-abc123", "target": "Test Fury tomorrow", "start_time": "2026-12-01T17:00:00+00:00", "status": "draft"},
        {"playtest_id": "playtest-def456", "target": "Zombie weekend", "start_time": "AI draft", "status": "draft"},
        {"playtest_id": "playtest-old", "target": "Fury report", "start_time": "", "status": "reported"},
    ]
    assert [c.id for c in owner_ops.match_playtest_records("playtest-abc123", rows)] == ["playtest-abc123"]
    assert [c.id for c in owner_ops.match_playtest_records("playtest-def", rows)] == ["playtest-def456"]
    assert [c.id for c in owner_ops.match_playtest_records("fury", rows)] == ["playtest-abc123"]
    assert owner_ops.match_playtest_records("nothing", rows) == []
    events = [
        SimpleNamespace(id=11, name="Fury playtest", status=discord.EventStatus.scheduled, start_time=None),
        SimpleNamespace(id=12, name="Fury (old)", status=discord.EventStatus.completed, start_time=None),
    ]
    assert [c.id for c in owner_ops.match_scheduled_events("fury", events)] == ["11"]
    assert [c.id for c in owner_ops.match_scheduled_events("11", events)] == ["11"]


@pytest.mark.asyncio
async def test_store_cancel_playtest_stops_reminders(tmp_path: Path):
    store = Store(tmp_path / "chaosx.db")
    await store.init()
    await store.create_playtest(
        playtest_id="pt-1", actor_id=1, guild_id=99, channel_id=5, target="Test Fury",
        start_time="2026-12-01T17:00:00+00:00", duration_minutes=90, voice="", build="",
    )
    assert [r["playtest_id"] for r in await store.open_playtests(guild_id=99)] == ["pt-1"]
    assert len(await store.list_scheduled_playtests(guild_id=99)) == 1
    assert await store.cancel_playtest(playtest_id="pt-1") is True
    assert await store.cancel_playtest(playtest_id="pt-1") is False
    assert await store.list_scheduled_playtests(guild_id=99) == []
    assert await store.open_playtests(guild_id=99) == []


class _FakeEvent:
    def __init__(self, eid, name, status=discord.EventStatus.scheduled):
        self.id, self.name, self.status, self.start_time = eid, name, status, None
        self.cancelled = False

    async def cancel(self, *, reason=None):
        self.cancelled = True

    async def end(self, *, reason=None):
        self.cancelled = True


class _FakeGuild:
    def __init__(self, events):
        self.events = events

    async def fetch_scheduled_events(self):
        return self.events


async def _cancel(tmp_path, query, events, rows):
    from chaosx_bot import bot as bot_module

    tmp_path.mkdir(parents=True, exist_ok=True)
    store = Store(tmp_path / "c.db")
    await store.init()
    for row in rows:
        await store.create_playtest(
            playtest_id=row[0], actor_id=1, guild_id=99, channel_id=5, target=row[1],
            start_time="2026-12-01T17:00:00+00:00", duration_minutes=60, voice="", build="",
        )
    guild = _FakeGuild(events)
    bot = SimpleNamespace(store=store, settings=SimpleNamespace(allowed_guild_id=99, command_guild_id=99))
    interaction = SimpleNamespace(guild=guild, guild_id=99, user=SimpleNamespace(id=7))
    text, audit = await bot_module.playtest_cancel_text(bot, interaction, query)
    return store, text, audit


@pytest.mark.asyncio
async def test_playtest_cancel_cancels_unique_match(tmp_path: Path):
    event = _FakeEvent(11, "Fury playtest")
    store, text, audit = await _cancel(tmp_path, "fury", [event], [("pt-1", "Test Fury")])
    assert event.cancelled
    assert "Playtest cancelled" in text and "pt-1" in text and "Discord event `11`" in text
    assert "pt-1" in audit
    assert await store.open_playtests(guild_id=99) == []


@pytest.mark.asyncio
async def test_playtest_cancel_ambiguous_or_missing_changes_nothing(tmp_path: Path):
    a, b = _FakeEvent(11, "Fury playtest"), _FakeEvent(12, "Fury rematch")
    store, text, audit = await _cancel(tmp_path, "fury", [a, b], [("pt-1", "Test Fury")])
    assert not a.cancelled and not b.cancelled
    assert "nothing was cancelled" in text and "`11`" in text and "`12`" in text
    assert len(await store.open_playtests(guild_id=99)) == 1
    _store, text, audit = await _cancel(tmp_path / "2", "smoke-test-nonexistent", [], [("pt-9", "Zombie weekend")])
    assert "No open playtest draft or scheduled Discord event matches" in text
    assert "pt-9" in text and audit.startswith("no match")


def test_raw_channels_read_everyone_overwrite_of_unknown_channel_types():
    payload = [
        {"id": "10", "name": "new-type", "type": 20, "permission_overwrites": [
            {"id": "99", "type": 0, "allow": str(discord.Permissions(mention_everyone=True).value), "deny": "0"},
            {"id": "5", "type": 1, "allow": str(discord.Permissions(administrator=True).value), "deny": "0"},
        ]},
        {"id": "11", "name": "plain", "type": 0, "permission_overwrites": []},
    ]
    channels = owner_ops.raw_channels(payload, 99)
    assert owner_ops.risky_overwrite_flags(channels[0].overwrites_for(None)) == ["Mention Everyone"]
    assert owner_ops.risky_overwrite_flags(channels[1].overwrites_for(None)) == []


def test_event_note_ids_count_notes_without_a_dash():
    from chaosx_bot import event_note_ops

    assert event_note_ops._NEW_ID_RE.match("167 The Second Coming.md")["id"] == "167"
    assert event_note_ops._NEW_ID_RE.match("166 - The Custerdome.md")["id"] == "166"
    assert event_note_ops._NEW_ID_RE.match("Temp.md") is None

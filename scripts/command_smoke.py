"""Drive every registered ChaosX slash command through its real callback, on a COPY of the live database.

Usage (on the bot host, from the repo root):
    .venv/bin/python scripts/command_smoke.py [--only name,name] [--skip name] [--member-id ID] [--out FILE]

* HTTP-only login (no gateway): the running bot keeps receiving events, nothing is handled twice.
* All interaction replies are captured by a fake interaction — nothing is posted to Discord.
* DB writes go to a temporary copy; vault writes go to a temporary copy of the vault.
* Each case prints PASS/FAIL with the first reply, and a JSON report is written for diffing runs.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
import traceback
import warnings
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

warnings.filterwarnings("ignore", category=DeprecationWarning)
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

try:  # the harness must lose an OOM fight against the live bot, never win it
    Path("/proc/self/oom_score_adj").write_text("1000")
except Exception:
    pass

import discord  # noqa: E402
from discord import app_commands  # noqa: E402


# --------------------------------------------------------------------------------------------- fakes
class FakeMessage:
    _next = 1

    def __init__(self, sink: list, content: str | None, kwargs: dict, channel_id: int, kind: str) -> None:
        FakeMessage._next += 1
        self.id = 9_000_000_000_000_000_000 + FakeMessage._next
        self.content = content or ""
        self.kwargs = kwargs
        self.channel = SimpleNamespace(id=channel_id)
        self.jump_url = f"https://discord.com/channels/0/{channel_id}/{self.id}"
        self.attachments = []
        self.embeds = []
        self.components = []
        self._sink = sink
        sink.append({"kind": kind, "content": self.content, **_describe(kwargs)})

    async def edit(self, **kwargs):
        self._sink.append({"kind": "edit", "content": kwargs.get("content", None), **_describe(kwargs)})
        if kwargs.get("content") is not None:
            self.content = kwargs["content"]
        return self

    async def delete(self, **_kwargs):
        self._sink.append({"kind": "delete"})

    async def add_reaction(self, emoji):
        self._sink.append({"kind": "reaction", "emoji": str(emoji)})

    async def reply(self, content=None, **kwargs):
        return FakeMessage(self._sink, content, kwargs, self.channel.id, "reply")

    async def fetch(self):
        return self


def _describe(kwargs: dict) -> dict:
    out: dict = {}
    view = kwargs.get("view")
    if view is not None:
        out["buttons"] = [
            getattr(i, "label", None) or getattr(i, "placeholder", None) or type(i).__name__
            for i in getattr(view, "children", [])
        ]
    files = kwargs.get("files") or ([kwargs["file"]] if kwargs.get("file") else [])
    if files:
        out["files"] = [getattr(f, "filename", "?") for f in files]
    if kwargs.get("ephemeral"):
        out["ephemeral"] = True
    if kwargs.get("embed") is not None or kwargs.get("embeds"):
        out["embeds"] = True
    return out


class FakeResponse:
    def __init__(self, outer: "FakeInteraction") -> None:
        self.outer = outer
        self._done = False
        self.type = None

    def is_done(self) -> bool:
        return self._done

    async def defer(self, **kwargs):
        if self._done:
            raise discord.InteractionResponded(self.outer)  # type: ignore[arg-type]
        self._done = True
        self.outer.sink.append({"kind": "defer", **{k: v for k, v in kwargs.items() if isinstance(v, bool)}})

    async def send_message(self, content=None, **kwargs):
        if self._done:
            raise discord.InteractionResponded(self.outer)  # type: ignore[arg-type]
        self._done = True
        msg = FakeMessage(self.outer.sink, content, kwargs, self.outer.channel_id, "response")
        self.outer._original = msg
        return None

    async def send_modal(self, modal):
        if self._done:
            raise discord.InteractionResponded(self.outer)  # type: ignore[arg-type]
        self._done = True
        fields = [getattr(c, "label", None) or type(c).__name__ for c in getattr(modal, "children", [])]
        self.outer.sink.append({"kind": "modal", "title": getattr(modal, "title", ""), "fields": fields})
        self.outer.modal = modal

    async def edit_message(self, **kwargs):
        self._done = True
        self.outer.sink.append({"kind": "edit_message", "content": kwargs.get("content"), **_describe(kwargs)})


class FakeFollowup:
    def __init__(self, outer: "FakeInteraction") -> None:
        self.outer = outer

    async def send(self, content=None, **kwargs):
        return FakeMessage(self.outer.sink, content, kwargs, self.outer.channel_id, "followup")


class FakeChannel:
    def __init__(self, outer: "FakeInteraction", channel_id: int, guild) -> None:
        self.outer = outer
        self.id = channel_id
        self.guild = guild
        self.name = "smoke-test"
        self.mention = f"<#{channel_id}>"
        self.type = discord.ChannelType.text

    async def send(self, content=None, **kwargs):
        return FakeMessage(self.outer.sink, content, kwargs, self.id, "channel.send")

    def typing(self):
        class _T:
            async def __aenter__(self_inner):
                return None

            async def __aexit__(self_inner, *exc):
                return False

        return _T()

    def get_partial_message(self, mid):
        return FakeMessage(self.outer.sink, "", {}, self.id, "partial")

    async def fetch_message(self, mid):
        raise discord.NotFound(SimpleNamespace(status=404, reason="smoke"), "smoke")  # type: ignore[arg-type]

    def history(self, **_kw):
        async def gen():
            if False:
                yield None

        return gen()

    def permissions_for(self, _who):
        return discord.Permissions.all()


class FakeInteraction:
    _next = 1

    def __init__(self, bot, guild, user, channel_id: int, command) -> None:
        FakeInteraction._next += 1
        self.id = 8_000_000_000_000_000_000 + FakeInteraction._next
        self.client = bot
        self.guild = guild
        self.guild_id = guild.id
        self.user = user
        self.channel_id = channel_id
        self.sink: list = []
        self.response = FakeResponse(self)
        self.followup = FakeFollowup(self)
        self.channel = FakeChannel(self, channel_id, guild)
        self.message = None
        self.command = command
        self.created_at = datetime.now(timezone.utc)
        self.locale = discord.Locale.british_english
        self.app_permissions = discord.Permissions.all()
        self.permissions = discord.Permissions.all()
        self.namespace = SimpleNamespace()
        self.modal = None
        self._original = None

    async def original_response(self):
        if self._original is None:
            self._original = FakeMessage(self.sink, "", {}, self.channel_id, "original")
        return self._original

    async def edit_original_response(self, **kwargs):
        msg = await self.original_response()
        return await msg.edit(**kwargs)

    async def delete_original_response(self):
        self.sink.append({"kind": "delete_original"})


# --------------------------------------------------------------------------------------------- cases
# (qualified name, kwargs, persona). Choice parameters are passed as app_commands.Choice.
def C(name: str, value: str):
    return app_commands.Choice(name=name, value=value)


CASES: list[tuple[str, dict, str]] = [
    ("help", {}, "member"),
    ("ask", {"question": "What is Chaos Redux?"}, "member"),
    ("ask", {"question": "How many events are in the mod?", "visibility": "private"}, "owner"),
    ("memory", {}, "member"),
    ("modding", {}, "member"),
    ("event", {"event": "1"}, "member"),
    ("event", {"event": "Fury"}, "member"),
    ("event", {"event": "999999"}, "member"),
    ("preview", {"type": C("Focus tree", "focus"), "query": "GER"}, "member"),
    ("preview", {"type": C("Event chain", "chain"), "query": "1"}, "member"),
    ("preview", {"type": C("Tech tree", "tech"), "query": ""}, "member"),
    ("preview", {"type": C("Scripted GUI", "gui"), "query": "chaos"}, "member"),
    ("preview", {"type": C("Interface window", "window"), "query": "topbar"}, "member"),
    ("docs", {"query": "country_event"}, "member"),
    ("scenario", {"scenario": "1"}, "member"),
    ("cluster", {"cluster": "1"}, "member"),
    ("status", {}, "member"),
    ("tiers", {"scope": None}, "member"),
    ("tiers", {"scope": C("This week", "week")}, "member"),
    ("playtest queue", {}, "member"),
    ("suggestion", {"suggestion": "Smoke test: let players vote on the next world-end scenario."}, "member"),
    ("ideas", {}, "member"),
    ("event-idea", {}, "member"),
    ("issue", {}, "member"),
    ("issue", {"project": C("HOI4 Agentic Setup", "mod-setup"), "issue_type": C("Bug", "bug")}, "member"),
    ("playtest schedule", {"request": "Test Fury next Saturday 8pm for 90 minutes in voice, latest build"}, "owner"),
    ("playtest report", {"observation": "Smoke test observation, ignore.", "event_id": "1"}, "member"),
    ("playtest summary", {"limit": 3}, "member"),
    ("playtest cancel", {"event": "smoke-test-nonexistent"}, "owner"),
    ("admin help", {}, "owner"),
    ("admin ask", {"request": "Smoke test: reply with one short sentence saying the admin path works. Do not change anything."}, "owner"),
    ("admin ideas", {}, "owner"),
    ("admin event-idea", {}, "owner"),
    ("admin event-improvement", {"event_id": "999999"}, "owner"),
    ("admin model", {}, "owner"),
    ("admin health", {}, "owner"),
    ("admin processes", {}, "owner"),
    ("admin sync", {"mode": "plan"}, "owner"),
    ("admin reindex", {"scope": "plan only - do not run"}, "owner"),
    ("admin validate-workbook", {}, "owner"),
    ("admin tiers", {}, "owner"),
    ("admin automation", {}, "owner"),
    ("admin routine", {}, "owner"),
    ("admin announce", {"action": "draft", "topic": "Smoke test draft - do not post"}, "owner"),
    ("admin intel", {}, "owner"),
    ("admin do", {"action": "plan", "request": "rename no channels; just describe what you would check"}, "owner"),
    ("admin autoscan", {}, "owner"),
    ("admin warned-users", {}, "owner"),
    ("admin user-memory", {"user": "Hoops"}, "owner"),
    ("admin memory-search", {"term": "chaos"}, "owner"),
    ("admin permissions-audit", {}, "owner"),
    ("admin jobs", {}, "owner"),
    ("admin jobs", {"action": "cancel", "job": "chaosx-memory-maintenance"}, "owner"),  # refused: not safe to stop
    # Deliberately NOT executed (side effects on the live service): admin restart, admin scan-history.
    ("member-denied: admin health", {}, "member"),
]
NOT_RUN = {"admin restart": "would restart the live service", "admin scan-history": "full-history backfill job"}


def _first_text(sink: list) -> str:
    for entry in sink:
        if entry.get("kind") in {"response", "followup", "channel.send", "edit", "edit_message"} and entry.get("content"):
            return str(entry["content"])
    for entry in sink:
        if entry.get("kind") == "modal":
            return f"[modal] {entry.get('title')} fields={entry.get('fields')}"
    return ""


FAIL_MARKERS = (
    "Something went wrong running",
    "That did not go through",
    "Traceback (most recent call last)",
    "I could not read my memory",
    "could not finish (",  # native owner ops report an exception this way
    "that did not actually happen",  # the action-claim guard replaced the answer
    "Hermes CLI is not installed",
    "Hermes CLI fallback is not installed",
    "The generated idea was not saved",
)


async def run_case(bot, guild, users, channel_id, name, kwargs, persona, timeout):
    lookup = name.split(": ", 1)[-1]
    command = bot.tree.get_command(lookup.split(" ")[0])
    if command is not None and " " in lookup:
        command = command.get_command(lookup.split(" ", 1)[1])  # type: ignore[union-attr]
    if command is None:
        return {"case": name, "status": "FAIL", "error": "command not in tree"}
    interaction = FakeInteraction(bot, guild, users[persona], channel_id, command)
    before = set(asyncio.all_tasks())  # long-lived bot loops are not part of this case
    started = time.monotonic()
    error = ""
    try:
        await asyncio.wait_for(command.callback(interaction, **kwargs), timeout=timeout)  # type: ignore[union-attr]
    except asyncio.TimeoutError:
        error = f"timeout after {timeout}s"
    except Exception as exc:  # noqa: BLE001
        error = f"{type(exc).__name__}: {exc}\n" + "".join(traceback.format_exc().splitlines(True)[-6:])
    reply_elapsed = time.monotonic() - started
    # let fire-and-forget tasks this case started (visual attachments, answer panels) finish
    pending = [t for t in asyncio.all_tasks() - before if t is not asyncio.current_task() and not t.done()]
    if pending:
        await asyncio.wait(pending, timeout=min(480, timeout))
    elapsed = time.monotonic() - started
    error = error or ""
    still = [t for t in pending if not t.done()]
    if still:
        interaction.sink.append({"kind": "note", "content": f"{len(still)} follow-up task(s) still running"})
    text = _first_text(interaction.sink)
    status = "PASS"
    if error:
        status = "FAIL"
    elif not interaction.sink or not any(e["kind"] != "defer" for e in interaction.sink):
        status = "FAIL"
        error = "no reply sent"
    elif any(marker in json.dumps(interaction.sink, default=str) for marker in FAIL_MARKERS):
        status = "FAIL"
        error = "failure text in reply"
    if name.startswith("member-denied") and status == "PASS":
        if not any(w in text.lower() for w in ("only", "owner", "permission", "restricted", "operator")):
            status = "FAIL"
            error = "protected command did not deny a member"
    return {
        "case": name,
        "persona": persona,
        "status": status,
        "seconds": round(elapsed, 1),
        "error": error,
        "first": text[:400],
        "events": interaction.sink,
        "_interaction": interaction,
    }


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", default="")
    parser.add_argument("--skip", default="")
    parser.add_argument("--member-id", type=int, default=0)
    parser.add_argument("--timeout", type=int, default=420)
    parser.add_argument("--out", default="/tmp/chaosx-command-smoke.json")
    parser.add_argument("--keep-db", default="", help="reuse an existing DB copy at this path")
    args = parser.parse_args()

    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")
    from chaosx_bot.config import load_settings

    settings = load_settings()
    work = Path(tempfile.mkdtemp(prefix="chaosx-smoke-"))
    db_copy = Path(args.keep_db) if args.keep_db else work / "chaosx.db"
    if not db_copy.exists():
        t = time.monotonic()
        src = sqlite3.connect(f"file:{settings.db_path}?mode=ro", uri=True, timeout=60)
        dst = sqlite3.connect(str(db_copy))
        src.backup(dst, pages=4096, sleep=0.005)
        dst.close()
        src.close()
        print(f"[smoke] DB copied in {time.monotonic() - t:.0f}s -> {db_copy}", flush=True)
    vault_copy = work / "vault"
    shutil.copytree(settings.obsidian_vault_path, vault_copy, ignore=shutil.ignore_patterns(".git"))
    settings = settings.model_copy(update={"db_path": db_copy, "obsidian_vault_path": vault_copy})
    for field in ("webhook_enabled", "github_webhook_enabled"):
        if hasattr(settings, field):
            settings = settings.model_copy(update={field: False})

    from chaosx_bot import bot as botmod

    bot = botmod.ChaosXBot(settings)

    async def _no_setup_hook() -> None:  # the real hook syncs commands, starts the webhook server and tasks
        return None

    bot.setup_hook = _no_setup_hook  # type: ignore[method-assign]
    await bot.login(settings.discord_token)
    await bot.store.init()
    botmod.register_commands(bot)
    guild = await bot.fetch_guild(settings.allowed_guild_id)
    owner = await guild.fetch_member(settings.owner_id)
    member_id = args.member_id
    if not member_id:
        conn = sqlite3.connect(str(db_copy))
        row = conn.execute(
            "SELECT author_id, COUNT(*) c FROM message_archive WHERE author_id != ? GROUP BY author_id "
            "ORDER BY c DESC LIMIT 1 OFFSET 2",
            (settings.owner_id,),
        ).fetchone()
        conn.close()
        member_id = int(row[0])
    try:
        member = await guild.fetch_member(member_id)
    except Exception:
        member = await bot.fetch_user(member_id)
    users = {"owner": owner, "member": member}
    channel_id = int(getattr(settings, "bot_spam_channel_id", 0) or 1395459672139497605)
    tree_names = sorted(
        c.qualified_name if not isinstance(c, app_commands.Group) else c.name for c in bot.tree.get_commands()
    )
    all_names = []
    for c in bot.tree.get_commands():
        if isinstance(c, app_commands.Group):
            all_names.extend(sub.qualified_name for sub in c.commands)
        else:
            all_names.append(c.qualified_name)
    covered = {name.split(": ", 1)[-1] for name, _k, _p in CASES} | set(NOT_RUN)
    missing = sorted(set(all_names) - covered)
    print(f"[smoke] tree: {len(all_names)} commands ({tree_names}); uncovered: {missing}", flush=True)
    print(f"[smoke] owner={owner.id} member={member_id}", flush=True)

    only = {s.strip() for s in args.only.split(",") if s.strip()}
    skip = {s.strip() for s in args.skip.split(",") if s.strip()}
    results = []
    for name, kwargs, persona in CASES:
        if only and name not in only:
            continue
        if name in skip:
            continue
        result = await run_case(bot, guild, users, channel_id, name, kwargs, persona, args.timeout)
        result.pop("_interaction", None)
        results.append(result)
        line = f"[{result['status']}] /{name} ({persona}, {result.get('seconds', 0)}s) — {result['first'][:160]!r}"
        if result["error"]:
            line += f"\n        error: {result['error'][:600]}"
        print(line, flush=True)
        Path(args.out).write_text(json.dumps({"missing": missing, "not_run": NOT_RUN, "results": results}, indent=1, default=str))
    passed = sum(r["status"] == "PASS" for r in results)
    print(f"[smoke] {passed}/{len(results)} passed; not run: {NOT_RUN}; report {args.out}; db {db_copy}", flush=True)
    await bot.close()
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))

"""Native owner operations that used to be delegated to a Hermes CLI agent run.

The interim host has no Hermes CLI, so `/admin sync`, `/admin reindex`, `/admin permissions-audit`,
`/admin jobs` and `/playtest cancel` are implemented here directly: systemd for the knowledge refresh,
the Discord guild model for the permissions audit, the bot's own task/automation state for jobs, and the
playtest table + Discord scheduled events for cancellations. Everything that formats output is pure so it
is testable without a gateway or a systemd.
"""

from __future__ import annotations

import asyncio
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Iterable, Sequence

REFRESH_UNIT = "chaosx-knowledge-refresh.service"
REFRESH_TIMER = "chaosx-knowledge-refresh.timer"
# Forced rebuilds run the same script in a transient unit, because a oneshot service cannot be handed
# FORCE_REBUILD=1 per start without touching the global systemd manager environment.
REINDEX_UNIT = "chaosx-knowledge-reindex.service"
DEFAULT_REFRESH_LOG = Path.home() / "chaosx" / "knowledge-refresh.log"

_PLAN_RE = re.compile(r"\b(plan|dry|dry-run|preview|describe|what would|do not run|don't run|no action)\b", re.I)

Runner = Callable[[Sequence[str], float], Awaitable[tuple[int, str, str]]]


def is_plan_mode(text: str | None) -> bool:
    """`mode:plan`, `scope:plan only - do not run`, `dry run` ... => describe only, change nothing."""
    return bool(_PLAN_RE.search(text or ""))


async def run_command(argv: Sequence[str], timeout: float = 20.0) -> tuple[int, str, str]:
    """Run one short host command; never raises (a missing binary is rc 127)."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, stdin=asyncio.subprocess.DEVNULL
        )
    except (FileNotFoundError, PermissionError) as exc:
        return 127, "", f"{argv[0]}: {type(exc).__name__}"
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        await proc.wait()
        return 124, "", f"{argv[0]}: timed out after {timeout:g}s"
    return proc.returncode or 0, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


# ----------------------------------------------------------------------------------------- systemd units
@dataclass(frozen=True)
class UnitState:
    name: str
    load: str = ""
    active: str = ""
    sub: str = ""
    result: str = ""
    started: str = ""
    exited: str = ""
    exec_path: str = ""

    @property
    def exists(self) -> bool:
        return self.load not in {"", "not-found"}

    @property
    def running(self) -> bool:
        return self.active in {"active", "activating", "reloading", "deactivating"} and self.sub != "exited"

    def summary(self) -> str:
        if not self.exists:
            return f"`{self.name}` not installed"
        if self.running:
            return f"`{self.name}` running since {self.started or '?'}"
        last = f"last run {self.started or 'never'}"
        if self.result:
            last += f" → `{self.result}`"
        return f"`{self.name}` idle ({last})"


def parse_unit_show(name: str, text: str) -> UnitState:
    values: dict[str, str] = {}
    for line in (text or "").splitlines():
        key, sep, value = line.partition("=")
        if sep:
            values[key.strip()] = value.strip()
    exec_match = re.search(r"path=(\S+)", values.get("ExecStart", ""))
    return UnitState(
        name=name,
        load=values.get("LoadState", ""),
        active=values.get("ActiveState", ""),
        sub=values.get("SubState", ""),
        result=values.get("Result", ""),
        started=values.get("ExecMainStartTimestamp", "") or values.get("ActiveEnterTimestamp", ""),
        exited=values.get("ExecMainExitTimestamp", ""),
        exec_path=exec_match.group(1) if exec_match else "",
    )


async def unit_state(name: str, *, runner: Runner = run_command) -> UnitState:
    rc, out, _err = await runner(
        [
            "systemctl",
            "show",
            name,
            "-p",
            "LoadState,ActiveState,SubState,Result,ExecMainStartTimestamp,ExecMainExitTimestamp,ActiveEnterTimestamp,ExecStart",
        ],
        10,
    )
    if rc != 0:
        return UnitState(name=name)
    return parse_unit_show(name, out)


async def timer_next(name: str = REFRESH_TIMER, *, runner: Runner = run_command) -> str:
    rc, out, _err = await runner(["systemctl", "show", name, "-p", "NextElapseUSecRealtime", "--value"], 10)
    return out.strip() if rc == 0 else ""


def refresh_log_tail(path: Path = DEFAULT_REFRESH_LOG, *, lines: int = 8) -> list[str]:
    """The last run's lines from the refresh log (the script appends a `=== ... refresh start` block per run)."""
    try:
        with open(path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - 16_384))
            text = handle.read().decode("utf-8", "replace")
    except OSError:
        return []
    rows = [line.rstrip() for line in text.splitlines() if line.strip()]
    start = max((i for i, line in enumerate(rows) if "refresh start" in line), default=0)
    return rows[start:][-lines:]


@dataclass
class RefreshReport:
    action: str  # "plan" | "started" | "busy" | "failed"
    force: bool
    detail: str = ""
    states: list[UnitState] = field(default_factory=list)
    log: list[str] = field(default_factory=list)
    next_run: str = ""
    finished: bool = False


def _refresh_description(force: bool) -> str:
    if force:
        return (
            f"start transient unit `{REINDEX_UNIT}` with `FORCE_REBUILD=1`: pull the mod (LFS skipped), vault and "
            "tooling repos, then ALWAYS rebuild the search index (~25 min at nice 15)"
        )
    return (
        f"start `{REFRESH_UNIT}`: pull the mod (LFS skipped), vault and tooling repos; rebuild the search index "
        "only if one of them changed (~10 s when nothing changed, ~25 min with a rebuild)"
    )


def format_refresh_report(report: RefreshReport) -> str:
    title = "Reindex" if report.force else "Knowledge sync"
    if report.action == "plan":
        head = f"**{title} — plan only, nothing started.** It would {_refresh_description(report.force)}."
    elif report.action == "busy":
        head = f"**{title} not started** — a refresh is already running. {report.detail}".rstrip()
    elif report.action == "failed":
        head = f"**{title} could not start.** {report.detail}".rstrip()
    else:
        state = "finished" if report.finished else "running"
        head = f"**{title} started** ({state}). {report.detail}".rstrip()
    lines = [head]
    for state in report.states:
        lines.append(f"- {state.summary()}")
    if report.next_run:
        lines.append(f"- next nightly run: {report.next_run}")
    if report.log:
        lines.append("Last log lines:\n```text\n" + "\n".join(line[:180] for line in report.log) + "\n```")
    if report.action == "started" and not report.finished:
        lines.append("Check progress with `/admin jobs`.")
    return "\n".join(lines)


async def knowledge_refresh(
    *,
    force: bool,
    plan: bool,
    log_path: Path = DEFAULT_REFRESH_LOG,
    runner: Runner = run_command,
    wait_seconds: float = 40.0,
    poll_seconds: float = 2.0,
) -> RefreshReport:
    """Plan, or start, the knowledge refresh (forced = index rebuild) and report what systemd says."""
    refresh = await unit_state(REFRESH_UNIT, runner=runner)
    reindex = await unit_state(REINDEX_UNIT, runner=runner)
    states = [refresh] + ([reindex] if reindex.exists or force else [])
    report = RefreshReport(action="plan", force=force, states=states, next_run=await timer_next(runner=runner))
    report.log = refresh_log_tail(log_path, lines=6)
    if plan:
        return report
    if not refresh.exists:
        report.action = "failed"
        report.detail = f"`{REFRESH_UNIT}` is not installed on this host."
        return report
    busy = [state for state in (refresh, reindex) if state.running]
    if busy:
        report.action = "busy"
        report.detail = f"{busy[0].summary()}."
        return report
    if force:
        script = refresh.exec_path
        if not script:
            report.action = "failed"
            report.detail = f"Could not read the ExecStart script of `{REFRESH_UNIT}`."
            return report
        argv = [
            "sudo", "-n", "systemd-run", f"--unit={REINDEX_UNIT}", "--collect", "--no-block",
            f"--uid={os.getuid()}", "--nice=15", "--setenv=FORCE_REBUILD=1",
            "--description=ChaosX forced knowledge reindex (from /admin reindex)", script,
        ]
        unit = REINDEX_UNIT
    else:
        argv = ["sudo", "-n", "systemctl", "start", "--no-block", REFRESH_UNIT]
        unit = REFRESH_UNIT
    rc, _out, err = await runner(argv, 20)
    if rc != 0:
        report.action = "failed"
        report.detail = (err.strip().splitlines() or [f"exit {rc}"])[-1][:300]
        return report
    report.action = "started"
    before = refresh.started if not force else ""
    deadline = time.monotonic() + max(0.0, wait_seconds if not force else min(wait_seconds, 8.0))
    state = await unit_state(unit, runner=runner)
    while time.monotonic() < deadline:
        if force and state.running:
            break  # the forced rebuild takes ~25 min: confirming it runs is enough
        if not force and state.started and state.started != before and not state.running:
            report.finished = True
            break
        await asyncio.sleep(poll_seconds)
        state = await unit_state(unit, runner=runner)
    report.states = [state]
    report.log = refresh_log_tail(log_path, lines=8)
    if report.finished:
        report.detail = f"Result: `{state.result or 'unknown'}`."
    elif force:
        report.detail = "The index rebuild runs in the background (~25 min); answers keep using the current index meanwhile."
    return report


# ----------------------------------------------------------------------------------- permissions audit
RISKY_PERMISSIONS: tuple[tuple[str, str], ...] = (
    ("administrator", "Administrator"),
    ("manage_guild", "Manage Server"),
    ("manage_roles", "Manage Roles"),
    ("manage_channels", "Manage Channels"),
    ("ban_members", "Ban"),
    ("kick_members", "Kick"),
    ("mention_everyone", "Mention Everyone"),
)


def risky_flags(permissions: Any) -> list[str]:
    return [label for attr, label in RISKY_PERMISSIONS if getattr(permissions, attr, False)]


def risky_overwrite_flags(overwrite: Any) -> list[str]:
    """Risky permissions an overwrite explicitly ALLOWS (None/False = not granted by this overwrite)."""
    return [label for attr, label in RISKY_PERMISSIONS if getattr(overwrite, attr, None) is True]


@dataclass(frozen=True)
class AuditRole:
    id: int
    name: str
    position: int
    flags: tuple[str, ...]
    managed: bool = False
    is_default: bool = False


@dataclass(frozen=True)
class AuditChannel:
    id: int
    name: str
    flags: tuple[str, ...]


def build_permissions_report(
    *,
    roles: Sequence[AuditRole],
    risky_channels: Sequence[AuditChannel],
    bot_top: AuditRole | None,
    bot_flags: Sequence[str],
    managed_roles: Sequence[AuditRole],
    missing_managed: Sequence[str] = (),
    channel_note: str = "",
) -> str:
    lines = ["## Permissions audit"]
    risky_roles = sorted((r for r in roles if r.flags), key=lambda r: -r.position)
    lines.append(f"**Roles with risky permissions ({len(risky_roles)})**")
    for role in risky_roles[:25]:
        name = "@everyone" if role.is_default else f"@{role.name}"
        warn = "⚠️ " if role.is_default or "Administrator" in role.flags else ""
        tag = " (integration)" if role.managed else ""
        lines.append(f"- {warn}{name}{tag} · pos {role.position} — {', '.join(role.flags)}")
    if len(risky_roles) > 25:
        lines.append(f"- … {len(risky_roles) - 25} more")
    if not risky_roles:
        lines.append("- none")
    lines.append(f"**@everyone overwrites allowing risky permissions ({len(risky_channels)})**")
    for channel in list(risky_channels)[:20]:
        lines.append(f"- ⚠️ <#{channel.id}> — {', '.join(channel.flags)}")
    if len(risky_channels) > 20:
        lines.append(f"- … {len(risky_channels) - 20} more")
    if not risky_channels:
        lines.append("- none" + (f" ({channel_note})" if channel_note else ""))
    lines.append("**Bot role**")
    if bot_top is None:
        lines.append("- could not resolve the bot's member/roles")
    else:
        lines.append(
            f"- top role @{bot_top.name} · pos {bot_top.position} — {', '.join(bot_flags) or 'no risky permissions'}"
        )
        blocked = [r for r in managed_roles if r.position >= bot_top.position]
        ok = [r for r in managed_roles if r.position < bot_top.position]
        if blocked:
            lines.append(
                "- ⚠️ at/above the bot (assignments fail with 403): "
                + ", ".join(f"@{r.name} (pos {r.position})" for r in blocked)
            )
        if ok:
            lines.append(f"- manages {len(ok)} role(s) below it: " + ", ".join(f"@{r.name}" for r in ok[:15]))
        if missing_managed:
            lines.append("- configured but missing: " + ", ".join(missing_managed))
    return "\n".join(lines)


class RawChannel:
    """A channel read from the raw REST payload.

    discord.py rejects whole channel lists when one channel has a type it does not know yet
    (`InvalidData: Unknown channel type 20`), so the audit reads the raw JSON and only needs the
    @everyone overwrite.
    """

    def __init__(self, data: dict, guild_id: int) -> None:
        import discord

        self.id = int(data.get("id") or 0)
        self.name = str(data.get("name") or "?")
        self._overwrite = discord.PermissionOverwrite()
        for ow in data.get("permission_overwrites") or []:
            if int(ow.get("id") or 0) == guild_id and int(ow.get("type") or 0) == 0:
                self._overwrite = discord.PermissionOverwrite.from_pair(
                    discord.Permissions(int(ow.get("allow") or 0)), discord.Permissions(int(ow.get("deny") or 0))
                )

    def overwrites_for(self, _target: Any) -> Any:
        return self._overwrite


def raw_channels(payload: Iterable[dict], guild_id: int) -> list[RawChannel]:
    return [RawChannel(item, guild_id) for item in payload or [] if isinstance(item, dict)]


def audit_from_guild(
    guild: Any,
    *,
    bot_member: Any,
    channels: Iterable[Any],
    managed_role_ids: Iterable[int] = (),
    managed_role_names: Iterable[str] = (),
    channel_note: str = "",
) -> str:
    """Audit a discord.Guild (works on the gateway cache and on REST-fetched objects alike)."""
    default_role = guild.default_role
    roles = [
        AuditRole(
            id=role.id,
            name=role.name,
            position=role.position,
            flags=tuple(risky_flags(role.permissions)),
            managed=bool(getattr(role, "managed", False)),
            is_default=role.id == default_role.id,
        )
        for role in guild.roles
    ]
    risky_channels: list[AuditChannel] = []
    for channel in channels:
        try:
            overwrite = channel.overwrites_for(default_role)
        except Exception:
            continue
        flags = risky_overwrite_flags(overwrite)
        if flags:
            risky_channels.append(AuditChannel(id=channel.id, name=getattr(channel, "name", "?"), flags=tuple(flags)))
    bot_top = None
    bot_flags: list[str] = []
    if bot_member is not None and getattr(bot_member, "top_role", None) is not None:
        top = bot_member.top_role
        bot_top = next((r for r in roles if r.id == top.id), None)
        bot_flags = risky_flags(bot_member.guild_permissions)
    wanted_ids = {int(i) for i in managed_role_ids if i}
    wanted_names = {n.casefold() for n in managed_role_names if n}
    managed = [r for r in roles if r.id in wanted_ids or r.name.casefold() in wanted_names]
    found_ids = {r.id for r in managed}
    found_names = {r.name.casefold() for r in managed}
    missing = [f"role id {i}" for i in sorted(wanted_ids - found_ids)] + [
        n for n in sorted(wanted_names - found_names)
    ]
    return build_permissions_report(
        roles=roles,
        risky_channels=risky_channels,
        bot_top=bot_top,
        bot_flags=bot_flags,
        managed_roles=sorted(managed, key=lambda r: -r.position),
        missing_managed=missing,
        channel_note=channel_note,
    )


# ------------------------------------------------------------------------------------------------- jobs
# In-process tasks that are one-shot and safe to stop: cancelling them loses only their own progress.
CANCELLABLE_TASKS: dict[str, str] = {
    "chaosx-history-backfill": "history backfill scan",
    "chaosx-playtest-result-synthesis": "playtest result synthesis",
}
# Host processes worth listing; only the label + pid are shown (command lines can contain prompts).
WATCHED_PROCESSES: tuple[tuple[str, str], ...] = (
    ("stdio.js", "MCP server (hoi4-agent-tools)"),
    ("rebuild_index.py", "index rebuild"),
    ("chaosx-knowledge-refresh.sh", "knowledge refresh script"),
    ("full_memory_backfill.py", "memory backfill"),
    ("rebuild_truncated_profiles.py", "profile rebuild"),
    ("command_smoke.py", "command smoke harness"),
)
JOB_ALIASES: dict[str, str] = {
    "refresh": REFRESH_UNIT,
    "sync": REFRESH_UNIT,
    "knowledge-refresh": REFRESH_UNIT,
    REFRESH_UNIT: REFRESH_UNIT,
    "chaosx-knowledge-refresh": REFRESH_UNIT,
    "reindex": REINDEX_UNIT,
    "rebuild": REINDEX_UNIT,
    REINDEX_UNIT: REINDEX_UNIT,
    "chaosx-knowledge-reindex": REINDEX_UNIT,
}


def scan_processes(proc_root: Path = Path("/proc")) -> list[tuple[int, str, float]]:
    """(pid, label, age seconds) for watched host processes. Reads cmdlines only to match, never prints them."""
    found: list[tuple[int, str, float]] = []
    try:
        boot_ticks = os.sysconf("SC_CLK_TCK")
        uptime = float((proc_root / "uptime").read_text().split()[0])
    except (OSError, ValueError, IndexError):
        boot_ticks, uptime = 100, 0.0
    own = os.getpid()
    for entry in proc_root.iterdir() if proc_root.is_dir() else []:
        if not entry.name.isdigit() or int(entry.name) == own:
            continue
        try:
            cmdline = (entry / "cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
        except OSError:
            continue
        label = next((label for needle, label in WATCHED_PROCESSES if needle in cmdline), None)
        if label is None:
            continue
        age = 0.0
        try:
            stat = (entry / "stat").read_text()
            start_ticks = int(stat.rsplit(")", 1)[1].split()[19])
            age = max(0.0, uptime - start_ticks / boot_ticks) if uptime else 0.0
        except (OSError, ValueError, IndexError):
            pass
        found.append((int(entry.name), label, age))
    return sorted(found)


def _age(seconds: float) -> str:
    seconds = int(seconds)
    if seconds >= 86400:
        return f"{seconds // 86400}d{(seconds % 86400) // 3600}h"
    if seconds >= 3600:
        return f"{seconds // 3600}h{(seconds % 3600) // 60}m"
    return f"{seconds // 60}m{seconds % 60}s"


@dataclass
class JobsSnapshot:
    tasks: list[tuple[str, bool]] = field(default_factory=list)  # (name, done)
    model_runs: list[str] = field(default_factory=list)
    automations: list[tuple[str, bool]] = field(default_factory=list)
    routines: list[tuple[str, str, str]] = field(default_factory=list)  # (name, status, when)
    units: list[UnitState] = field(default_factory=list)
    timer_next: str = ""
    processes: list[tuple[int, str, float]] = field(default_factory=list)


def format_jobs(snapshot: JobsSnapshot) -> str:
    lines = ["## ChaosX jobs"]
    running = sorted({name for name, done in snapshot.tasks if not done})
    lines.append(f"**Bot loops/tasks ({len(running)})**: " + (", ".join(f"`{n}`" for n in running) or "none"))
    if snapshot.model_runs:
        lines.append("**Model runs**: " + "; ".join(snapshot.model_runs))
    if snapshot.automations:
        on = [n for n, enabled in snapshot.automations if enabled]
        off = [n for n, enabled in snapshot.automations if not enabled]
        lines.append(f"**Automations** on ({len(on)}): " + (", ".join(f"`{n}`" for n in on) or "none"))
        if off:
            lines.append(f"off ({len(off)}): " + ", ".join(f"`{n}`" for n in off))
    if snapshot.routines:
        lines.append(
            "**Routine posts**: "
            + "; ".join(f"`{n}` {status or 'never'}{f' @ {when}' if when else ''}" for n, status, when in snapshot.routines)
        )
    lines.append("**systemd**")
    for state in snapshot.units:
        lines.append(f"- {state.summary()}")
    if snapshot.timer_next:
        lines.append(f"- `{REFRESH_TIMER}` next: {snapshot.timer_next}")
    if snapshot.processes:
        lines.append(
            "**Host processes**: "
            + ", ".join(f"{label} (pid {pid}, {_age(age)})" for pid, label, age in snapshot.processes)
        )
    else:
        lines.append("**Host processes**: no MCP/rebuild/backfill processes running")
    stoppable = sorted(CANCELLABLE_TASKS) + ["refresh", "reindex"]
    lines.append("Cancel: `/admin jobs action:cancel job:<" + "|".join(stoppable) + ">` (only these are safe to stop).")
    return "\n".join(lines)


async def stop_unit(unit: str, *, runner: Runner = run_command) -> tuple[bool, str]:
    state = await unit_state(unit, runner=runner)
    if not state.running:
        return False, f"{state.summary()} — nothing to stop."
    rc, _out, err = await runner(["sudo", "-n", "systemctl", "stop", "--no-block", unit], 20)
    if rc != 0:
        return False, f"Could not stop `{unit}`: {(err.strip().splitlines() or [f'exit {rc}'])[-1][:200]}"
    return True, (
        f"Stopping `{unit}`. The index stays valid (SQLite rolls back the open write); "
        "run `/admin sync` later to finish the refresh."
    )


def cancel_target(job: str) -> tuple[str, str]:
    """Classify a cancel request: ("task", name) | ("unit", unit) | ("unsupported", reason)."""
    key = (job or "").strip().lower()
    if not key:
        return "unsupported", "Name the job to cancel."
    if key in CANCELLABLE_TASKS:
        return "task", key
    for name in CANCELLABLE_TASKS:
        if key == name.removeprefix("chaosx-"):
            return "task", name
    if key in JOB_ALIASES:
        return "unit", JOB_ALIASES[key]
    if key.startswith("chaosx-"):
        return "unsupported", (
            f"`{key}` is part of the bot's runtime and is not safe to stop on its own. "
            "Disable its automation with `/admin automation` or use `/admin restart`."
        )
    return "unsupported", f"Unknown job `{job}`. Cancellable: {', '.join(sorted(CANCELLABLE_TASKS))}, refresh, reindex."


# ------------------------------------------------------------------------------------------ playtests
@dataclass(frozen=True)
class CancelCandidate:
    kind: str  # "record" | "event"
    id: str
    label: str
    when: str = ""
    obj: Any = None


_DEFAULT_CLOSED = {"cancelled", "reported"}


def match_playtest_records(query: str, rows: Iterable[dict]) -> list[CancelCandidate]:
    """Open playtest drafts matching an exact id, an id prefix (6+ chars) or a target substring."""
    needle = (query or "").strip()
    low = needle.casefold()
    rows = [r for r in rows if str(r.get("status") or "") not in _DEFAULT_CLOSED]

    def cand(row: dict) -> CancelCandidate:
        return CancelCandidate(
            kind="record",
            id=str(row.get("playtest_id")),
            label=str(row.get("target") or "")[:120],
            when=str(row.get("start_time") or ""),
        )

    exact = [r for r in rows if str(r.get("playtest_id")) == needle]
    if exact:
        return [cand(r) for r in exact]
    if len(needle) >= 6:
        prefix = [r for r in rows if str(r.get("playtest_id") or "").startswith(needle)]
        if prefix:
            return [cand(r) for r in prefix]
    if not low:
        return []
    return [cand(r) for r in rows if low in str(r.get("target") or "").casefold()]


def match_scheduled_events(query: str, events: Iterable[Any]) -> list[CancelCandidate]:
    """Discord scheduled events (scheduled/active only) matching an exact id or a name substring."""
    needle = (query or "").strip()
    low = needle.casefold()
    live = [
        e for e in events if str(getattr(getattr(e, "status", None), "name", getattr(e, "status", ""))).lower()
        in {"scheduled", "active"}
    ]

    def cand(event: Any) -> CancelCandidate:
        start = getattr(event, "start_time", None)
        return CancelCandidate(
            kind="event",
            id=str(event.id),
            label=str(getattr(event, "name", ""))[:120],
            when=start.isoformat(timespec="minutes") if start is not None and hasattr(start, "isoformat") else "",
            obj=event,
        )

    exact = [e for e in live if str(e.id) == needle]
    if exact:
        return [cand(e) for e in exact]
    if not low:
        return []
    return [cand(e) for e in live if low in str(getattr(e, "name", "")).casefold()]


def describe_candidates(candidates: Sequence[CancelCandidate], limit: int = 8) -> list[str]:
    out = []
    for c in list(candidates)[:limit]:
        kind = "playtest draft" if c.kind == "record" else "Discord event"
        when = f" · {c.when}" if c.when and c.when not in {"AI draft", "draft"} else ""
        out.append(f"- {kind} `{c.id}` — {c.label}{when}")
    if len(candidates) > limit:
        out.append(f"- … {len(candidates) - limit} more")
    return out

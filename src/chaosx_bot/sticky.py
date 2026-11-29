"""Sticky panels: keep one bot panel at the bottom of a channel.

Hoops, 2026-11-29: #issues must only ever hold ChaosX's latest "Report an issue" panel. Pinning it produced "pinned a
message" notices and the panel still scrolled away, so instead the bot waits for the channel to go quiet (~90 s after
the last message), deletes its previous panel(s) and posts the panel again at the bottom. No pins.

The helper is generic: a `StickySpec` names the channel, the panel text, the persistent view to attach, and how to
recognise the bot's own panels. Register more specs to make other panels sticky.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Callable

HISTORY_SCAN_LIMIT = 50


@dataclass(frozen=True)
class StickySpec:
    key: str
    channel_id: int
    content: str
    view_factory: Callable[[], Any]
    marker: str  # first line of the panel; identifies the bot's own panels in history
    quiet_seconds: float = 90.0


def is_panel(message: Any, spec: StickySpec, bot_user_id: int | None) -> bool:
    author = getattr(message, "author", None)
    if author is None or bot_user_id is None or int(getattr(author, "id", 0) or 0) != int(bot_user_id):
        return False
    return str(getattr(message, "content", "") or "").lstrip().startswith(spec.marker)


class StickyPanels:
    """Debounced re-posting of sticky panels. One instance per bot."""

    def __init__(self, specs: list[StickySpec] | tuple[StickySpec, ...] = (), *, log: Callable[[str], None] = print):
        self.specs: dict[int, StickySpec] = {spec.channel_id: spec for spec in specs}
        self._timers: dict[int, asyncio.Task] = {}
        self._locks: dict[int, asyncio.Lock] = {}
        self._log = log

    def add(self, spec: StickySpec) -> None:
        self.specs[spec.channel_id] = spec

    def spec_for(self, channel_id: int | None) -> StickySpec | None:
        return self.specs.get(int(channel_id or 0))

    def note_message(self, message: Any, *, bot_user_id: int | None) -> bool:
        """Called for every message: (re)start the quiet timer when a sticky channel got a new non-panel message."""
        channel = getattr(message, "channel", None)
        spec = self.spec_for(getattr(channel, "id", None))
        if spec is None or is_panel(message, spec, bot_user_id):
            return False
        self.schedule(spec, channel, bot_user_id=bot_user_id)
        return True

    def schedule(self, spec: StickySpec, channel: Any, *, bot_user_id: int | None, delay: float | None = None) -> None:
        previous = self._timers.get(spec.channel_id)
        if previous is not None and not previous.done():
            previous.cancel()
        wait = spec.quiet_seconds if delay is None else delay
        self._timers[spec.channel_id] = asyncio.create_task(
            self._after_quiet(spec, channel, bot_user_id, wait), name=f"chaosx-sticky-{spec.key}"
        )

    async def _after_quiet(self, spec: StickySpec, channel: Any, bot_user_id: int | None, wait: float) -> None:
        try:
            await asyncio.sleep(wait)
        except asyncio.CancelledError:
            return
        try:
            await self.ensure_bottom(spec, channel, bot_user_id=bot_user_id)
        except Exception as exc:  # noqa: BLE001 - a failed re-post must never break message handling
            self._log(f"[sticky] {spec.key}: re-post failed: {type(exc).__name__}: {exc}")

    async def ensure_bottom(self, spec: StickySpec, channel: Any, *, bot_user_id: int | None) -> str:
        """Make the panel the newest message in the channel, with no older copies. Returns what it did."""
        lock = self._locks.setdefault(spec.channel_id, asyncio.Lock())
        async with lock:
            recent = [message async for message in channel.history(limit=HISTORY_SCAN_LIMIT)]  # newest first
            panels = [message for message in recent if is_panel(message, spec, bot_user_id)]
            newest_is_panel = bool(recent) and is_panel(recent[0], spec, bot_user_id)
            if newest_is_panel and len(panels) == 1 and not getattr(panels[0], "pinned", False):
                return "unchanged"
            stale = panels
            if newest_is_panel and not getattr(recent[0], "pinned", False):
                # Already at the bottom: only clear older copies.
                stale = panels[1:]
                action = "deduplicated"
            else:
                await channel.send(spec.content, view=spec.view_factory(), allowed_mentions=_no_mentions())
                action = "reposted"
            deleted = 0
            for message in stale:
                try:
                    await message.delete()
                    deleted += 1
                except Exception as exc:  # noqa: BLE001
                    self._log(f"[sticky] {spec.key}: could not delete {getattr(message, 'id', '?')}: {type(exc).__name__}")
            self._log(f"[sticky] {spec.key}: {action}, removed {deleted} old panel(s)")
            return action


def _no_mentions() -> Any:
    try:
        import discord

        return discord.AllowedMentions.none()
    except Exception:  # pragma: no cover - discord is always installed in the bot
        return None

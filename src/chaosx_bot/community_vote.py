"""Community votes on jam ideas and jam submissions (Hoops, 2026-11-29).

"there should also be public poll for every idea and submission (can't vote for yourself, and the chaos ladder
position matters) ... the voting is democratic, however the final verdicts are still left to me", and later: suggestions,
issues and the rest stay automatic — only jam ideas and jam submissions get a vote.

* Every top-level post in #jam-ideas and every new #jam-submissions forum post gets one vote panel from ChaosX.
* 👍 / 👎, one vote per member; pressing the same button again takes the vote back, the other one switches it.
* No voting on your own post. Bots cannot vote.
* A vote's weight is the voter's chaos tier: Calm World 1, Gathering Storm 2, … World Collapse 6.
* The vote is advice. Only Hoops McCann (or someone with Manage Server) can mark it ✅ accepted or ❌ declined, which
  locks the panel.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

import discord

from .activity import TIERS

JAM_IDEAS_CHANNEL_ID = 1576588373093777408
JAM_SUBMISSIONS_FORUM_ID = 1576588376063348808
MIN_IDEA_CHARS = 15

TIER_WEIGHTS: dict[str, int] = {name: index + 1 for index, (name, _xp) in enumerate(TIERS)}
DEFAULT_WEIGHT = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS community_vote_items (
    panel_message_id INTEGER PRIMARY KEY,
    channel_id INTEGER NOT NULL,
    target_message_id INTEGER NOT NULL,
    author_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    decided_by INTEGER,
    decided_at TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS community_votes (
    panel_message_id INTEGER NOT NULL,
    voter_id INTEGER NOT NULL,
    value INTEGER NOT NULL,
    weight INTEGER NOT NULL,
    tier TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (panel_message_id, voter_id)
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def weight_for_tier(tier: str | None) -> int:
    return TIER_WEIGHTS.get(str(tier or ""), DEFAULT_WEIGHT)


def vote_target(message: Any) -> str | None:
    """'idea' / 'submission' when this message should get a vote panel, else None."""
    author = getattr(message, "author", None)
    if author is None or getattr(author, "bot", False) or getattr(message, "webhook_id", None):
        return None
    channel = getattr(message, "channel", None)
    channel_id = int(getattr(channel, "id", 0) or 0)
    if channel_id == JAM_IDEAS_CHANNEL_ID:
        if getattr(message, "reference", None) is not None:
            return None  # replies are discussion, not new ideas
        text = (getattr(message, "content", "") or "").strip()
        if len(text) < MIN_IDEA_CHARS and not getattr(message, "attachments", None):
            return None
        return "idea"
    parent_id = int(getattr(channel, "parent_id", 0) or 0)
    if parent_id == JAM_SUBMISSIONS_FORUM_ID and int(getattr(message, "id", 0)) == channel_id:
        return "submission"  # the forum post's starter message
    return None


def tally(votes: list[tuple[int, int]]) -> dict[str, int]:
    """votes: (value, weight) pairs -> totals."""
    up = sum(weight for value, weight in votes if value > 0)
    down = sum(weight for value, weight in votes if value < 0)
    return {
        "score": up - down,
        "up_voters": sum(1 for value, _w in votes if value > 0),
        "down_voters": sum(1 for value, _w in votes if value < 0),
        "up": up,
        "down": down,
    }


def panel_text(kind: str, totals: dict[str, int], status: str = "open") -> str:
    noun = "idea" if kind == "idea" else "entry"
    score = totals["score"]
    sign = "+" if score > 0 else ""
    line = (
        f"**Community vote** on this {noun} · score **{sign}{score}** "
        f"(👍 {totals['up_voters']} · 👎 {totals['down_voters']})"
    )
    if status == "accepted":
        return line + "\n✅ **Accepted** by Hoops McCann. Voting is closed."
    if status == "declined":
        return line + "\n❌ **Declined** by Hoops McCann. Voting is closed."
    return line + "\n-# Votes count more the higher your chaos tier. You cannot vote on your own post. Final decision: Hoops McCann."


def panel_view(author_id: int, *, closed: bool = False) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    for action in ("up", "down", "accept", "decline"):
        item = VoteButton(action, int(author_id))
        item.item.disabled = closed
        view.add_item(item)
    return view


_BUTTONS = {
    "up": ("👍", None, discord.ButtonStyle.secondary),
    "down": ("👎", None, discord.ButtonStyle.secondary),
    "accept": (None, "Accept", discord.ButtonStyle.success),
    "decline": (None, "Decline", discord.ButtonStyle.danger),
}


class VoteButton(discord.ui.DynamicItem[discord.ui.Button], template=r"cxvote:(?P<action>up|down|accept|decline):(?P<author>\d+)"):
    def __init__(self, action: str, author_id: int) -> None:
        emoji, label, style = _BUTTONS[action]
        super().__init__(
            discord.ui.Button(emoji=emoji, label=label, style=style, custom_id=f"cxvote:{action}:{int(author_id)}")
        )
        self.action = action
        self.author_id = int(author_id)

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Item[Any], match: re.Match[str], /):
        return cls(match["action"], int(match["author"]))

    async def callback(self, interaction: discord.Interaction) -> None:  # pragma: no cover - Discord only
        bot = interaction.client
        handler = getattr(bot, "handle_community_vote", None)
        if handler is None:
            await interaction.response.send_message("Voting is not available right now.", ephemeral=True)
            return
        await handler(interaction, self.action, self.author_id)


# ------------------------------------------------------------------ storage (async, on the bot's Storage connection)
async def ensure_schema(store: Any) -> None:
    async with store._connect() as db:
        await db.executescript(SCHEMA)
        await db.commit()


async def record_item(store: Any, *, panel_message_id: int, channel_id: int, target_message_id: int, author_id: int, kind: str) -> None:
    async with store._connect() as db:
        await db.execute(
            "INSERT OR IGNORE INTO community_vote_items(panel_message_id, channel_id, target_message_id, author_id, kind, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (int(panel_message_id), int(channel_id), int(target_message_id), int(author_id), kind, _now()),
        )
        await db.commit()


async def has_panel(store: Any, target_message_id: int) -> bool:
    async with store._connect() as db:
        cur = await db.execute(
            "SELECT 1 FROM community_vote_items WHERE target_message_id = ? LIMIT 1", (int(target_message_id),)
        )
        return await cur.fetchone() is not None


async def item(store: Any, panel_message_id: int) -> dict[str, Any] | None:
    async with store._connect() as db:
        cur = await db.execute(
            "SELECT kind, status, author_id FROM community_vote_items WHERE panel_message_id = ?", (int(panel_message_id),)
        )
        row = await cur.fetchone()
    return {"kind": row[0], "status": row[1], "author_id": int(row[2])} if row else None


async def cast(store: Any, *, panel_message_id: int, voter_id: int, value: int, tier: str | None) -> str:
    """Toggle/switch a vote. Returns 'added', 'switched' or 'removed'."""
    async with store._connect() as db:
        cur = await db.execute(
            "SELECT value FROM community_votes WHERE panel_message_id = ? AND voter_id = ?",
            (int(panel_message_id), int(voter_id)),
        )
        row = await cur.fetchone()
        if row and int(row[0]) == value:
            await db.execute(
                "DELETE FROM community_votes WHERE panel_message_id = ? AND voter_id = ?",
                (int(panel_message_id), int(voter_id)),
            )
            outcome = "removed"
        else:
            await db.execute(
                "INSERT INTO community_votes(panel_message_id, voter_id, value, weight, tier, updated_at) VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(panel_message_id, voter_id) DO UPDATE SET value = excluded.value, weight = excluded.weight, "
                "tier = excluded.tier, updated_at = excluded.updated_at",
                (int(panel_message_id), int(voter_id), int(value), weight_for_tier(tier), str(tier or "Calm World"), _now()),
            )
            outcome = "switched" if row else "added"
        await db.commit()
    return outcome


async def totals(store: Any, panel_message_id: int) -> dict[str, int]:
    async with store._connect() as db:
        cur = await db.execute(
            "SELECT value, weight FROM community_votes WHERE panel_message_id = ?", (int(panel_message_id),)
        )
        rows = await cur.fetchall()
    return tally([(int(value), int(weight)) for value, weight in rows])


async def decide(store: Any, *, panel_message_id: int, status: str, decided_by: int) -> None:
    async with store._connect() as db:
        await db.execute(
            "UPDATE community_vote_items SET status = ?, decided_by = ?, decided_at = ? WHERE panel_message_id = ?",
            (status, int(decided_by), _now(), int(panel_message_id)),
        )
        await db.commit()

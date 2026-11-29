"""Autonomous moderation: decide, cite the rule, and explain.

Hoops, 2026-10-25: the bot should protect the server on its own — catch spam and raids, warn, time out, and ban
obvious spam accounts, with every action explained to the member by DM and to the channel. Established members'
bans go to the owner; unsure cases go to #moderator-only.

This module is deliberately pure: no Discord imports, no I/O. It turns a batch of recent messages into a
verdict with a rule citation from § 7 of the server rules, so the decision can be tested and audited. The wiring
lives in bot.py; the vision check for NSFW/gore is a separate call that feeds `has_sexual_or_gore`.

Blocking is not implementable here: Discord's API lets a *user* block another user, never a bot on their behalf.
A permanent ban is the bot-side equivalent, and the owner gets a one-tap reminder to block.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Iterable

# § 7 ladder, in order. `warnings` counts previous warnings on record for the member.
LADDER: tuple[tuple[int, str, str], ...] = (
    (1, "warn", "7.1"),
    (2, "timeout", "7.2"),
    (3, "timeout_and_kick", "7.3"),
    (4, "ban", "7.4"),
)

IMMEDIATE_BAN_RULES = ("2.2", "4.1", "5.1", "4.3", "5.4")  # slurs, NSFW, doxxing, malware, ban evasion

# Flood limits (Hoops, 2026-11-05: "flooding one channel also counts as spam"). The raid detector
# above needs three channels, so a member who posts the same line 169 times in #bot-spam never
# tripped anything at all.
#
# 2026-11-28: the burst rule fired on ordinary fast chat — a member answering a support question in short lines
# ("yes", "so now i just close it?", a pasted error log) posted 8 messages in a minute, was warned for "the same
# message (8 times)" and lost 7 messages. A burst is now bot speed (12 lines in 20 seconds) and mostly
# low-content, and a repeat needs 4 identical lines of real text.
FLOOD_REPEAT_COUNT = 4
FLOOD_REPEAT_WINDOW_MINUTES = 10
FLOOD_REPEAT_MIN_CHARS = 8
FLOOD_BURST_COUNT = 12
FLOOD_BURST_WINDOW_SECONDS = 20

_LINK_RE = re.compile(r"(?:https?://|www\.)\S+", re.I)
_INVITE_RE = re.compile(r"(?:discord\.gg|discord(?:app)?\.com/invite)/\S+", re.I)
_SHORTENER_RE = re.compile(r"(?:bit\.ly|tinyurl\.com|t\.co|goo\.gl|is\.gd|cutt\.ly|shorturl\.at)/\S+", re.I)
_NITRO_RE = re.compile(r"(?i)free\s+nitro|steam[\s-]?gift|nitro\s+gift|airdrop")

# Blunt on purpose: a false positive here is a warning that a human can undo, a false negative is a member left
# with a slur in the channel.
_SLUR_RE = re.compile(
    r"(?i)\b(n[i1]gg(?:er|a)|f[a4]g(?:g[o0]t)?|k[i1]ke|sp[i1]c|ch[i1]nk|tr[a4]nny|ret[a4]rd|"
    r"r[a4]pe\s+(?:you|her|him|them))\b"
)
_THREAT_RE = re.compile(
    r"(?i)\b(?:i(?:'m| am)? (?:going to|gonna) (?:kill|hurt|find) you|kill yourself|kys|"
    r"i will (?:dox|swat|raid) (?:you|your))\b"
)
# Personal data: phone numbers, addresses with a house number, email addresses, ID-like numbers.
# Separators are spaces/dashes on one line: a newline between "HTTP 405" and a log timestamp is not a number.
_PHONE_RE = re.compile(r"(?<![\d:.])(?:\+\d{1,3}[ \t-]?)?(?:\d[ \t-]?){9,14}\d(?![\d:])")
# A bare digit run is only a phone number when something says so: a `+` prefix, phone-style grouping, or phone
# wording nearby. Error codes, ids and timestamps are long digit runs too — "exit code 2316632080" in a pasted
# tool error was escalated as doxxing (2026-11-28).
_PHONE_CONTEXT_RE = re.compile(
    r"(?i)\b(?:phone|call|text me|whats\s?app|telegram|signal|number|tel|mobile|cell|dial|ring me|contact)\b"
)
_TECH_NUMBER_CONTEXT_RE = re.compile(
    r"(?i)(?:\b(?:exit|error|code|status|errno|id|pid|hash|commit|build|version|seed|port|timestamp|"
    r"steam|workshop|line|offset|size|bytes|ms|checksum|http|https|utc|gmt)\b|0x)"
)
_EMAIL_RE = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.]{2,}\b")
def _looks_like_phone(text: str) -> bool:
    for match in _PHONE_RE.finditer(text or ""):
        raw = match.group(0).strip()
        before = text[max(0, match.start() - 40) : match.start()]
        phone_words = bool(_PHONE_CONTEXT_RE.search(before) or _PHONE_CONTEXT_RE.search(text[match.end() : match.end() + 20]))
        if _TECH_NUMBER_CONTEXT_RE.search(before) and not phone_words:
            continue
        if raw.startswith("+") or re.search(r"[\s-]", raw) or phone_words:
            return True
    return False


_ADDRESS_RE = re.compile(
    r"(?i)\b\d{1,4}\s+[A-Za-z][A-Za-z'.-]*(?:\s+[A-Za-z][A-Za-z'.-]*){0,3}\s+"
    r"(?:street|st|avenue|ave|road|rd|lane|ln|drive|dr|boulevard|blvd|court|ct|way)\b"
)

# Reputation cost per action, mirroring activity.MODERATION_XP_PENALTY so the member is told the same number the
# tier calculation charges.
XP_COST: dict[str, int] = {"warn": 40, "timeout": 100, "timeout_and_kick": 250, "kick": 250, "ban": 1000}

INSULT_WORDS = {
    "idiot", "moron", "retard", "dumbass", "imbecile", "faggot", "nigger", "kys", "loser", "clown",
    "worthless", "pathetic", "trash", "scum",
}


@dataclass
class Message:
    id: int
    channel_id: int
    author_id: int
    content: str
    created_at: datetime
    attachment_kinds: tuple[str, ...] = ()  # "image", "video", "file"
    has_sexual_or_gore: bool | None = None  # filled by the image check


@dataclass
class Verdict:
    """What the bot should do, why, and which rule says so."""

    action: str  # "none" | "delete" | "warn" | "timeout" | "timeout_and_kick" | "ban" | "escalate"
    rule: str = ""
    reason: str = ""
    confidence: float = 0.0
    delete_message_ids: list[int] = field(default_factory=list)
    needs_owner_approval: bool = False
    unsure: bool = False


def _is_raid(messages: Iterable[Message], *, window_minutes: int = 10, channels: int = 3) -> bool:
    """Same author, similar content, many channels, minutes."""
    by_author: dict[int, list[Message]] = {}
    for message in messages:
        by_author.setdefault(message.author_id, []).append(message)
    for group in by_author.values():
        if len(group) < channels:
            continue
        window = timedelta(minutes=window_minutes)
        group = sorted(group, key=lambda m: m.created_at)
        for start in group:
            recent = [m for m in group if start.created_at <= m.created_at <= start.created_at + window]
            distinct = {m.channel_id for m in recent}
            if len(distinct) >= channels and len({m.content[:80] for m in recent}) <= max(1, len(recent) // 2):
                return True
    return False


def _link_spam(messages: list[Message], *, window_minutes: int = 10, channels: int = 2) -> bool:
    window = timedelta(minutes=window_minutes)
    with_links = [m for m in messages if _LINK_RE.search(m.content)]
    if len(with_links) < channels:
        return False
    for start in with_links:
        recent = [m for m in with_links if start.created_at <= m.created_at <= start.created_at + window]
        if len({m.channel_id for m in recent}) >= channels:
            return True
    return False


def _flood(messages: list[Message]) -> tuple[str, int, list[int]] | None:
    """Same line repeated, or a bot-speed burst in one channel.

    Returns (kind, count, ids of the extra copies) where kind is "repeat" or "burst"."""
    from .chat_gate import normalize

    ordered = sorted(messages, key=lambda m: m.created_at)
    # Repeated identical text inside the window.
    window = timedelta(minutes=FLOOD_REPEAT_WINDOW_MINUTES)
    for start in ordered:
        recent = [m for m in ordered if start.created_at <= m.created_at <= start.created_at + window]
        groups: dict[str, list[Message]] = {}
        for entry in recent:
            key = normalize(entry.content)
            if len(key) < FLOOD_REPEAT_MIN_CHARS:  # "hi", "gg", "yes" and "lol" are conversation, not a flood
                continue
            groups.setdefault(key, []).append(entry)
        for _key, group in groups.items():
            if len(group) >= FLOOD_REPEAT_COUNT:
                return "repeat", len(group), [m.id for m in group[1:]]
    # A burst inside a few seconds, one channel — faster than a person types — made mostly of short lines.
    burst_window = timedelta(seconds=FLOOD_BURST_WINDOW_SECONDS)
    per_channel: dict[int, list[Message]] = {}
    for entry in ordered:
        per_channel.setdefault(entry.channel_id, []).append(entry)
    for rows in per_channel.values():
        for start in rows:
            recent = [m for m in rows if start.created_at <= m.created_at <= start.created_at + burst_window]
            if len(recent) < FLOOD_BURST_COUNT:
                continue
            short = sum(1 for m in recent if len(normalize(m.content)) < 15)
            if short * 2 >= len(recent):
                return "burst", len(recent), [m.id for m in recent[1:]]
    return None


def analyse(
    messages: list[Message],
    *,
    warnings_on_record: int = 0,
    member_is_established: bool = True,
    staff: bool = False,
) -> Verdict:
    """Turn recent activity by one member into an action, a rule and an explanation."""
    if staff or not messages:
        return Verdict(action="none", confidence=1.0, reason="staff or nothing to judge")
    messages = sorted(messages, key=lambda m: m.created_at, reverse=True)
    latest = messages[0]

    if _is_raid(messages) or _link_spam(messages):
        return Verdict(
            action="ban",
            rule="3.4",
            reason="posting the same link across several channels in minutes",
            confidence=0.95,
            delete_message_ids=[m.id for m in messages if _LINK_RE.search(m.content)][:100],
            needs_owner_approval=member_is_established,
        )

    if _INVITE_RE.search(latest.content) or _SHORTENER_RE.search(latest.content):
        return Verdict(
            action="delete",
            rule="3.5" if _INVITE_RE.search(latest.content) else "4.2",
            reason="unsolicited invite or shortened link",
            confidence=0.8,
            delete_message_ids=[latest.id],
        )

    # A scam needs a link: "stop sending that free nitro link" is a member warning others, and it drew a ban.
    if _NITRO_RE.search(latest.content) and (
        _LINK_RE.search(latest.content)
        or _INVITE_RE.search(latest.content)
        or re.search(r"\b[\w-]+\.[a-z]{2,6}/\S", latest.content, re.I)
    ):
        return Verdict(
            action="ban",
            rule="4.3",
            reason="scam link (free Nitro / fake gift)",
            confidence=0.97,
            delete_message_ids=[latest.id],
            needs_owner_approval=member_is_established,
        )

    if _SLUR_RE.search(latest.content) or _THREAT_RE.search(latest.content):
        return Verdict(
            action="ban",
            rule="2.2",
            reason="slur or threat aimed at a member",
            confidence=0.96,
            delete_message_ids=[latest.id],
            needs_owner_approval=member_is_established,
        )

    if _looks_like_phone(latest.content) or _EMAIL_RE.search(latest.content) or _ADDRESS_RE.search(latest.content):
        return Verdict(
            action="delete",
            rule="5.1",
            reason="looks like someone's personal information",
            confidence=0.75,
            delete_message_ids=[latest.id],
            unsure=True,
        )

    if latest.has_sexual_or_gore:
        return Verdict(
            action="ban",
            rule="4.1",
            reason="sexual or gory attachment",
            confidence=0.95,
            delete_message_ids=[latest.id],
            needs_owner_approval=member_is_established,
        )

    lowered = f" {latest.content.lower()} "
    insults = [word for word in INSULT_WORDS if f" {word} " in lowered]
    if insults:
        # Aimed at somebody beats merely rude: "shut up you moron" is a decision the bot can take alone, while a
        # stray insult word with no target stays a question for the moderators (Hoops, 2026-10-25: automatic).
        targeted = (" you " in lowered) or ("<@" in latest.content) or any(
            marker in lowered for marker in (" shut up ", " stfu ", " nobody asked ", " kys ")
        )
        return Verdict(
            action="warn",
            rule="2.1",
            reason=f"insulting another member ({insults[0]})",
            confidence=0.75 if targeted else 0.55,
            unsure=(not targeted) and len(insults) < 2 and len(latest.content) < 120,
        )

    flood = _flood(messages)
    if flood is not None:
        kind, count, extra_ids = flood
        reason = (
            f"flooding one channel with the same message ({count} times)"
            if kind == "repeat"
            else f"flooding one channel ({count} messages in {FLOOD_BURST_WINDOW_SECONDS} seconds)"
        )
        return Verdict(
            action="warn",
            rule="7.1",
            reason=reason,
            confidence=0.9,
            delete_message_ids=extra_ids,
        )

    return Verdict(action="none", confidence=1.0, reason="nothing actionable")


def next_step(warnings_on_record: int) -> tuple[str, str]:
    """§ 7 ladder: which action and which rule follows the Nth warning."""
    for count, action, rule in LADDER:
        if warnings_on_record + 1 <= count:
            return action, rule
    return "ban", "7.4"


def explain(
    verdict: Verdict, *, author_id: int | None = None, rules_channel_mention: str = "#📕┃rules"
) -> tuple[str, str]:
    """(DM to the member, channel notice). Both cite the rule, so nobody has to guess."""
    if verdict.action == "none":
        return "", ""
    citation = f"§ {verdict.rule}" if verdict.rule else "the server rules"
    cost = XP_COST.get(verdict.action, 1)
    reputation = (
        f"This also costs **{cost} XP** on your chaos tier — warnings, timeouts and kicks lower your tier value.\n"
        if cost
        else ""
    )
    dm = (
        f"**{verdict.action.replace('_', ' ').title()}** — {verdict.reason}.\n"
        f"Rule: **{citation}** in {rules_channel_mention}.\n"
        f"{reputation}"
        "If you think this is wrong, reply here or appeal to a moderator."
    )
    who = f"<@{author_id}> — " if author_id else ""
    channel = f"{who}message removed: {verdict.reason} ({citation})."
    return dm, channel


def approval_request(verdict: Verdict, *, author: str, author_id: int, sample: str = "") -> str:
    """The escalation the owner reads in #moderator-only."""
    verb = verdict.action.replace("_", " ")
    text = (
        f"**Approval needed** — `{author}` (<@{author_id}>) looks like **{verb}**.\n"
        f"Rule: **§ {verdict.rule}** · confidence {verdict.confidence:.0%}\n"
        f"Why: {verdict.reason}\n"
    )
    if sample:
        text += f"Sample: `{sample[:200]}`\n"
    text += "Press ✅ to approve, ❌ to leave them alone."
    return text


def unsure_request(verdict: Verdict, *, author: str, author_id: int, sample: str = "") -> str:
    return (
        f"**Unsure — no action taken** — `{author}` (<@{author_id}>).\n"
        f"Possible rule: **§ {verdict.rule or '?'}** · confidence {verdict.confidence:.0%}\n"
        f"What I saw: {verdict.reason}\n"
        f"Sample: `{sample[:200]}`\n"
        "I did not want to punish a joke — pick an action below."
    )

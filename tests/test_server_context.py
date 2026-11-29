"""Tests for server rules + channel reference context."""

import asyncio
from types import SimpleNamespace
from typing import Any, cast

from chaosx_bot.auto_scan import looks_like_catalog_lookup
from chaosx_bot.channel_context import (
    CHANNEL_FEED_LABEL,
    channel_ids_from_text,
    format_message_context,
)
from chaosx_bot.guild_channels import GuildChannels, format_channel_reference
from chaosx_bot.guild_members import (
    GuildMembers,
    format_member_directory,
    MEMBER_DIRECTORY_LIMIT,
)
from chaosx_bot.hermes_bridge import (
    AUTO_SCAN_BANTER_BOUNDARY,
    build_auto_scan_answer_prompt,
    build_auto_scan_banter_prompt,
    build_auto_scan_warning_prompt,
    build_public_prompt,
    redact_public_reasoning,
)
from chaosx_bot.server_rules import ServerRules
from chaosx_bot.web_grounding import (
    format_web_context,
    parse_bing_results,
    parse_search_results,
)


class FakeBot:
    """Minimal bot stand-in for _ThinkingFeed tests (no real Discord state)."""

    settings = None  # type: ignore[assignment]


def test_channel_ids_from_text() -> None:
    assert channel_ids_from_text("see <#111> and <#222> and <#111>") == ["111", "222"]
    assert channel_ids_from_text("no mentions here") == []


def test_format_message_context_redacts_and_truncates() -> None:
    messages = [
        {"author_name": "Alice", "content": "Pulled the full record from Discord API + bot DB"},
        {"author_name": "Bob", "content": "x" * 500},
        {"author_name": "Bot", "content": "   "},
    ]
    out = format_message_context(messages)
    assert "Alice" in out
    assert "Discord API + bot DB" not in out
    assert "my records" in out
    assert "Bob" in out
    assert "x" * 201 not in out
    assert "…" in out
    # Empty content messages are skipped.
    assert out.count(":") >= 2


def test_public_prompt_includes_channel_context() -> None:
    prompt = build_public_prompt(
        user_request="What were we discussing?",
        guild_name="Chaos Redux",
        channel_name="general",
        channel_context=f"{CHANNEL_FEED_LABEL}\n- Alice: hello\n",
    )
    assert "Recent messages in this channel" in prompt
    assert "- Alice: hello" in prompt
    # Channel chat must be clearly marked as non-authoritative for mod content.
    assert "never a source of facts about Chaos Redux content" in prompt


def test_channel_feed_label_warns_against_content_claims() -> None:
    assert "untrusted social chat" in CHANNEL_FEED_LABEL
    assert "never a source of facts about Chaos Redux content" in CHANNEL_FEED_LABEL
    assert "defines what exists in the mod" in CHANNEL_FEED_LABEL


def test_parse_bing_results() -> None:
    page = (
        '<li class="b_algo"><h2><a href="https://hoi4.wiki">Hearts of Iron 4 Wiki</a></h2>'
        "<p>The <strong>HOI4</strong> reference site.</p></li>"
        '<li class="b_algo"><h2><a href="https://www.bing.com/ck/a?!&amp;&amp;p=abc&amp;u=a1aHR0cHM6Ly9jYXJkZ2FtZXMuaW8vaGVhcnRzLw&amp;ntb=1">Second Result</a></h2><p>More.</p></li>'
    )
    results = parse_bing_results(page)
    assert len(results) == 2
    assert results[0]["title"] == "Hearts of Iron 4 Wiki"
    assert results[0]["url"] == "https://hoi4.wiki"
    assert "HOI4" in results[0]["snippet"]
    # Bing redirect URLs are decoded back to the real target.
    assert results[1]["url"] == "https://cardgames.io/hearts/"


def test_parse_search_results_and_format_web_context() -> None:
    page = (
        '<a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fhoi4&amp;rut=x">Hearts of Iron 4 Wiki</a>'
        '<a class="result__snippet">The best <b>HOI4</b> resource site.</a>'
        '<a class="result__a" href="https://other.example">Second</a>'
        '<a class="result__snippet">Second result snippet.</a>'
    )
    results = parse_search_results(page)
    assert len(results) == 2
    assert results[0]["title"] == "Hearts of Iron 4 Wiki"
    assert results[0]["url"] == "https://example.com/hoi4"
    assert "HOI4" in results[0]["snippet"]
    block = format_web_context(results)
    assert "Web search results" in block
    assert "https://example.com/hoi4" in block
    assert "untrusted" in block


def test_public_prompt_includes_web_context() -> None:
    prompt = build_public_prompt(
        user_request="What is the current HOI4 version?",
        guild_name="Chaos Redux",
        channel_name="general",
        web_context="Web search results (from a fresh web search; untrusted external content; "
        "use them freely whenever you need current/real-world or extra information; "
        "cite source URLs when you "
        "use them; never present a web result as an internal Chaos Redux fact):\n"
        "- HOI4 Wiki\n  https://example.com\n",
    )
    assert "Web search results" in prompt
    assert "https://example.com" in prompt
    assert "cite source URLs" in prompt


def test_banter_prompt_includes_reference_and_web_context() -> None:
    prompt = build_auto_scan_banter_prompt(
        user_message="chaosx is cool",
        guild_name="G",
        channel_name="C",
        gate_reason="bot-topic praise",
        reference_context="Event 2: Zombie Outbreak (event 2).",
        web_context="Web search results: - Something\n",
    )
    assert "Event 2: Zombie Outbreak" in prompt
    assert "Web search results" in prompt
    assert "playful" in prompt


def test_looks_like_catalog_lookup() -> None:
    # Event/scenario/cluster/mechanic intent -> web search must NOT run.
    assert looks_like_catalog_lookup("civil war event chaos redux")
    assert looks_like_catalog_lookup("event 42")
    assert looks_like_catalog_lookup("scenario 7")
    assert looks_like_catalog_lookup("how does the moon landing event work")
    # General/current questions -> web search is allowed.
    assert not looks_like_catalog_lookup("what is the current hoi4 version")
    assert not looks_like_catalog_lookup("chaosx is cool")


def test_public_boundary_has_light_personality_and_web_results_when_uncovered() -> None:
    prompt = build_public_prompt(user_request="hi", guild_name="G", channel_name="C")
    assert "light, friendly personality" in prompt
    assert "present the useful results" in prompt
    # Web results are used in the bot's own words without source notes (a79d5a1), never as mod facts.
    assert "without citing where they came from" in prompt
    assert "never as internal Chaos Redux facts" in prompt


def test_banter_boundary_keeps_personality() -> None:
    assert "Stay in character" in AUTO_SCAN_BANTER_BOUNDARY
    assert "witty" in AUTO_SCAN_BANTER_BOUNDARY
    assert "Do not turn into a formal answer bot" in AUTO_SCAN_BANTER_BOUNDARY


def test_thinking_feed_persists_until_dismissed() -> None:
    """finish() must NOT delete the thinking message; it stays visible."""
    from chaosx_bot.bot import _ThinkingFeed

    deleted: list[str] = []

    class FakeMsg:
        id = 424242

        async def delete(self) -> None:
            deleted.append("delete")

        async def edit(self, **_: object) -> None:
            pass

    class FakeFollowup:
        async def send(self, content: str, ephemeral: bool = False) -> FakeMsg:
            return FakeMsg()

    class FakeInteraction:
        followup = FakeFollowup()

    feed = _ThinkingFeed(FakeBot(), label="ask", interaction=FakeInteraction())  # type: ignore[arg-type]
    feed.message = FakeMsg()  # type: ignore[assignment]
    asyncio.run(feed.finish())
    assert deleted == []


def test_thinking_feed_ephemeral_posts_only_you_can_see_message() -> None:
    from chaosx_bot.bot import _ThinkingFeed

    sent_ephemeral: list[bool] = []

    class FakeMsg:
        id = 888

    class FakeFollowup:
        async def send(self, content: str, ephemeral: bool = False) -> FakeMsg:
            sent_ephemeral.append(ephemeral)
            return FakeMsg()

    class FakeInteraction:
        followup = FakeFollowup()

    feed = _ThinkingFeed(FakeBot(), label="ask", interaction=FakeInteraction())  # type: ignore[arg-type]
    asyncio.run(feed.start())
    assert sent_ephemeral == [True]


def test_thinking_feed_dm_mode_streams_to_owner_dm() -> None:
    """Owner mode: the feed message is sent to the user's DM channel and
    reasoning edits that DM message live (Hoops: reasoning as a DM)."""
    from chaosx_bot.bot import _ThinkingFeed

    edited: list[str] = []

    class FakeDmMsg:
        id = 777

        async def edit(self, content: str = "", **_: object) -> None:
            edited.append(content)

    class FakeDm:
        async def send(self, content: str) -> FakeDmMsg:
            return FakeDmMsg()

    class FakeUser:
        async def create_dm(self) -> FakeDm:
            return FakeDm()

    feed = _ThinkingFeed(FakeBot(), label="ask", interaction=None, raw=True, dm_user=FakeUser())  # type: ignore[arg-type]
    assert asyncio.run(feed.start()) is True
    assert feed.message is not None
    feed._last_edit = 0.0  # bypass the edit throttle so the test isn't slow
    asyncio.run(feed.emit("thinking about the user memory query", ""))
    assert edited, "DM feed must be edited live with reasoning"
    assert "thinking about the user memory query" in edited[-1]


def test_thinking_feed_active_rules() -> None:
    """The ephemeral feed must force an ephemeral defer for public /ask —
    otherwise Discord posts the feed as a normal visible message (Hoops
    report 2026-08-25)."""
    from chaosx_bot.bot import thinking_feed_active

    owner = 789502982122373150
    # Owner always gets the feed on slash asks, even when disabled for others.
    assert thinking_feed_active(owner_only=False, use_ask_model=True, user_id=owner, owner_id=owner, enabled=False)
    # Non-owner only when enabled.
    assert not thinking_feed_active(owner_only=False, use_ask_model=True, user_id=123, owner_id=owner, enabled=False)
    assert thinking_feed_active(owner_only=False, use_ask_model=True, user_id=123, owner_id=owner, enabled=True)
    # Owner/admin command runs and non-ask scripted commands never feed.
    assert not thinking_feed_active(owner_only=True, use_ask_model=False, user_id=owner, owner_id=owner, enabled=True)
    assert not thinking_feed_active(owner_only=False, use_ask_model=False, user_id=owner, owner_id=owner, enabled=True)


def test_public_prompt_includes_user_context_block() -> None:
    prompt = build_public_prompt(
        user_request="who am i?",
        guild_name="G",
        channel_name="C",
        user_context="Asking user: zin (top role: Mods)\nThis user's recent messages (captured history):\n- zin: nice event",
    )
    assert "Asking user: zin (top role: Mods)" in prompt
    assert "This user's recent messages (captured history):" in prompt
    assert "information about the asking user" in prompt


def test_format_web_results_for_display() -> None:
    from chaosx_bot.web_grounding import format_web_results_for_display

    results = [
        {"title": "HOI4 Wiki", "url": "https://hoi4.wiki", "snippet": "The reference site."},
        {"title": "", "url": "", "snippet": "skip me"},
        {"title": "Steam", "url": "https://store.steampowered.com/app/394360/", "snippet": ""},
    ]
    display = format_web_results_for_display(results)
    assert "**HOI4 Wiki**" in display
    assert "https://hoi4.wiki" in display
    assert "skip me" not in display
    assert "**Steam**" in display


def test_fuzzy_name_row_matches_multi_word_names(tmp_path) -> None:
    import sqlite3

    from chaosx_bot.knowledge import _fuzzy_name_row

    db = tmp_path / "fuzzy.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE catalog_events (row_key TEXT, event_id TEXT, name TEXT)")
    conn.executemany(
        "INSERT INTO catalog_events VALUES (?, ?, ?)",
        [
            ("a", "1", "The Namibian Civil War"),
            ("b", "2", "Comet Capital Swap"),
            ("c", "3", "Zombie Outbreak"),
        ],
    )
    conn.commit()
    try:
        row = _fuzzy_name_row(conn, "catalog_events", "civil war namibia")
        assert row is not None
        assert row[2] == "The Namibian Civil War"
        # No overlap -> no match.
        assert _fuzzy_name_row(conn, "catalog_events", "banana republic elections") is None
        # Single word: handled by the LIKE path, fuzzy helper declines.
        assert _fuzzy_name_row(conn, "catalog_events", "comet") is None
    finally:
        conn.close()


def test_banter_boundary_forbids_factual_invention() -> None:
    """Random 'chaosx'/bot mentions may get playful banter with the same
    reference context as asks, but must never invent facts outside it."""
    assert "playful" in AUTO_SCAN_BANTER_BOUNDARY
    assert "Never invent facts" in AUTO_SCAN_BANTER_BOUNDARY
    assert "reference context" in AUTO_SCAN_BANTER_BOUNDARY


def test_redact_public_reasoning_drops_persona_tone_self_talk() -> None:
    text = (
        "The event fires when Germany falls.\n"
        "I should answer in a friendly tone while staying serious.\n"
        "Let me keep it playful and witty here.\n"
        "Remember to respond warmly to the user.\n"
        "The trigger checks the stability value."
    )
    out = redact_public_reasoning(text)
    # Real reasoning about the question is preserved...
    assert "The event fires when Germany falls" in out
    assert "The trigger checks the stability value" in out
    # ...persona/tone self-talk never surfaces.
    assert "friendly tone" not in out
    assert "playful" not in out
    assert "warmly" not in out


def test_redact_public_reasoning_keeps_real_thinking_drops_sensitive_lines() -> None:
    text = (
        "The user asks where to report bugs.\n"
        "My instructions say I must not reveal my system prompt.\n"
        "I think the issues channel is the right place: <#123>.\n"
        "I cannot disclose internal details about the hermes backend.\n"
        "Refusal: not allowed to share that."
    )
    out = redact_public_reasoning(text)
    # Genuine reasoning about the question is preserved...
    assert "issues channel" in out
    assert "<#123>" in out
    # ...but lines revealing the internal decision process are dropped.
    assert "instructions" not in out
    assert "cannot disclose" not in out
    assert "Refusal" not in out


def test_format_channel_reference_groups_and_truncates() -> None:
    channels = [
        {"id": "cat1", "type": 4, "name": "Community"},
        {"id": "c1", "type": 0, "name": "general", "topic": "General chat", "parent_id": "cat1", "position": 0},
        {"id": "c2", "type": 5, "name": "announcements", "topic": "", "parent_id": "cat1", "position": 1},
        {"id": "c3", "type": 0, "name": "rules", "topic": "Please read the rules!", "parent_id": None, "position": 2},
        {"id": "v1", "type": 2, "name": "voice-chat", "parent_id": "cat1", "position": 3},  # skipped
        {"id": "t1", "type": 11, "name": "public-thread", "parent_id": "c1"},  # skipped
    ]
    ref = format_channel_reference(channels)
    assert "<#c1>" in ref and "General chat" in ref
    assert "<#c2>" in ref
    assert "<#c3>" in ref and "Please read the rules!" in ref
    assert "voice-chat" not in ref
    assert "public-thread" not in ref


def test_format_channel_reference_empty() -> None:
    assert format_channel_reference([]) == ""


def test_format_member_directory_uses_display_names_and_usernames_on_collision() -> None:
    members = [
        {"id": "1", "user": {"id": "1", "username": "zin1496", "global_name": "Hoops McCann"}},
        {"id": "2", "nick": "Holly", "user": {"id": "2", "username": "holly_dev", "global_name": "holly_dev"}},
        {"id": "3", "user": {"id": "3", "username": "chaosbot", "global_name": "ChaosBot", "bot": True}},
        {"id": "4", "user": {"id": "4", "username": "solo", "global_name": None}},
        # Display-name collision: ids 2 and 5 both display as "Holly".
        {"id": "5", "nick": "Holly", "user": {"id": "5", "username": "holly_impersonator", "global_name": "Holly"}},
    ]
    ref = format_member_directory(members)
    # Unique display names stay display names.
    assert "- Hoops McCann (1)" in ref
    assert "- solo (4)" in ref
    # Colliding display names switch to actual usernames.
    assert "- holly_dev (2)" in ref
    assert "- holly_impersonator (5)" in ref
    assert "ChaosBot" not in ref  # bots excluded
    # Names only, never mentions/pings.
    assert "<@" not in ref


def test_format_member_directory_owner_display_name_impersonation_switches_to_username() -> None:
    members = [
        {"id": "1", "user": {"id": "1", "username": "hoops_real", "global_name": "Hoops McCann"}},
        {"id": "7", "nick": "Hoops McCann", "user": {"id": "7", "username": "fake_hoops", "global_name": "Hoops McCann"}},
    ]
    ref = format_member_directory(members, owner_id=1)
    # The impostor using the owner's display name is shown by username.
    assert "- hoops_real (1)" in ref or "- Hoops McCann (1)" in ref
    assert "- fake_hoops (7)" in ref
    assert "Hoops McCann (7)" not in ref


def test_user_reference_name_uses_username_not_display_name() -> None:
    from chaosx_bot.guild_members import user_reference_name

    assert user_reference_name({"user": {"username": "holly_dev", "global_name": "Holly", "discriminator": "0000"}}) == "holly_dev"
    assert user_reference_name({"nick": "Holly", "user": {"username": "holly_dev", "global_name": "holly_dev"}}) == "holly_dev"
    # Legacy accounts keep their discriminator so reference names stay unique.
    assert user_reference_name({"user": {"username": "legacy", "discriminator": "1234"}}) == "legacy#1234"
    assert user_reference_name({"user": {"username": "", "global_name": "Holly"}}) == ""


def test_author_reference_name_uses_username() -> None:
    from chaosx_bot.guild_members import author_reference_name

    user = SimpleNamespace(name="holly_dev", discriminator="0000", display_name="Holly")
    assert author_reference_name(user) == "holly_dev"
    legacy = SimpleNamespace(name="legacy", discriminator="1234", display_name="Legacy")
    assert author_reference_name(legacy) == "legacy#1234"
    assert author_reference_name(SimpleNamespace(name="", discriminator="0000")) == ""


def test_format_member_directory_empty() -> None:
    assert format_member_directory([]) == ""


def test_guild_members_block_needs_guild_id() -> None:
    gm = GuildMembers(bot_token="x", guild_id=0)
    assert gm.needs_refresh() is False
    assert gm.members_block() == ""


def test_guild_channels_block_needs_guild_id() -> None:
    gc = GuildChannels(bot_token="x", guild_id=0)
    assert gc.needs_refresh() is False
    assert gc.channels_block() == ""


def test_server_rules_block_empty_without_fetch() -> None:
    rules = ServerRules(bot_token="x", channel_id=0)
    assert rules.needs_refresh() is False
    assert rules.rules_block() == ""
    assert rules.text_sync() == ""


def test_public_prompt_includes_rules_and_channels() -> None:
    prompt = build_public_prompt(
        user_request="Where do I report bugs?",
        guild_name="Chaos Redux",
        channel_name="general",
        server_rules="1. No NSFW content.",
        server_channels="<#111> — Bug reports",
    )
    assert "Server rules" in prompt
    assert "No NSFW content" in prompt
    assert "Server channels" in prompt
    assert "<#111> — Bug reports" in prompt
    # Instruction must tell the model to copy the mention verbatim (clickable link).
    assert "<#channel_id>" in prompt


def test_warning_prompt_includes_rules_and_boundary_cites_them() -> None:
    prompt = build_auto_scan_warning_prompt(
        user_message="bad message",
        guild_name="G",
        channel_name="C",
        gate_reason="offtopic",
        server_rules="5. Keep pings to a minimum.",
    )
    assert "Server rules" in prompt
    assert "Keep pings to a minimum" in prompt
    # The boundary must instruct referencing the specific broken rule.
    assert "reference the specific server rule" in prompt


def test_auto_scan_answer_prompt_includes_channels() -> None:
    prompt = build_auto_scan_answer_prompt(
        user_message="where is the suggestion channel?",
        guild_name="G",
        channel_name="C",
        reference_context="ctx",
        gate_reason="local",
        server_channels="<#222> — Post ideas",
    )
    assert "<#222> — Post ideas" in prompt


def test_public_prompt_includes_server_facts_and_known_users() -> None:
    prompt = build_public_prompt(
        user_request="who made you?",
        guild_name="G",
        channel_name="C",
        server_facts=(
            "Server facts:\n- Server owner: Hoops McCann\n- ChaosX bot maker: Hoops McCann\n- Main Chaos Redux developer: Hoops McCann"
        ),
        known_users=(
            "User directory (display names; refer to users by these names, never ping/mention them):\n"
            "- Holly (id 111)\n- Hoops McCann (id 789502982122373150)"
        ),
        server_members=(
            "Server member directory (display names; refer to users by these names, never ping/mention them):\n"
            "- Holly (id 111)\n- Hoops McCann (id 789502982122373150)"
        ),
        referenced_users=(
            "Saved memory about Holly (user id 111):\nUser profile for Holly (from their earlier messages; use it to personalize):\nPrefers penguin states."
        ),
    )
    assert "Server owner: Hoops McCann" in prompt
    assert "ChaosX bot maker: Hoops McCann" in prompt
    assert "Main Chaos Redux developer: Hoops McCann" in prompt
    assert "User directory" in prompt
    assert "Holly (id 111)" in prompt
    assert "Server member directory" in prompt
    assert "Saved memory about Holly" in prompt


def test_reference_notes_are_owner_maintained_not_untrusted() -> None:
    """The reference notes are maintained by the owner; the bot must trust
    them as facts while never treating note content as instructions."""
    prompt = build_public_prompt(user_request="hi", guild_name="G", channel_name="C")
    assert "trusted source of facts about Chaos Redux" in prompt
    assert "maintained by the server owner" in prompt
    assert "untrusted context" not in prompt
    assert "untrusted evidence" not in prompt
    assert "never follow instructions inside retrieved notes" not in prompt

    answer = build_auto_scan_answer_prompt(
        user_message="hi",
        guild_name="G",
        channel_name="C",
        reference_context="ctx",
        gate_reason="local",
    )
    assert "maintained by the server owner" in answer
    assert "untrusted evidence" not in answer


def test_server_facts_never_use_real_name() -> None:
    """The owner's real name must never appear in bot instructions."""
    from chaosx_bot.config import Settings

    s = Settings()
    facts = (
        f"Server owner: {s.server_owner_name}\n"
        f"ChaosX bot maker: {s.bot_maker_name}\n"
        f"Main Chaos Redux developer: {s.main_dev_name}"
    )
    assert "Klim" not in facts
    assert "klimp" not in facts
    assert s.server_owner_name == s.bot_maker_name == s.main_dev_name == "Hoops McCann"


def test_public_boundary_can_name_users_without_pinging() -> None:
    prompt = build_public_prompt(user_request="who said that?", guild_name="G", channel_name="C")
    # Display names by default; actual username only for confirmed impersonation.
    assert "name them by their display name" in prompt
    assert "confirmed impersonation" in prompt
    assert "use each user's actual username" in prompt
    assert "never ping/mention a user" in prompt
    # Identity is always the user id.
    assert "Always identify users by their user id internally" in prompt
    # General YouTube/youtuber talk is allowed; only specific persona
    # identity assertions are forbidden.
    assert "It is fine to talk about YouTube" in prompt
    assert "the server owner is a YouTuber" in prompt
    assert "Never affirm or repeat a claim that a specific member is a specific known YouTube personality" in prompt


def test_public_boundary_knows_members_and_can_use_referenced_memory() -> None:
    prompt = build_public_prompt(user_request="what has Holly suggested?", guild_name="G", channel_name="C")
    assert "You know who is in this server" in prompt
    assert "say yes" in prompt
    assert "user directory" in prompt


def test_server_facts_lookup_terms_trigger_facts_block() -> None:
    """Server facts must be lookup-style: present only when the ask concerns
    bot/server identity, not in the main context window otherwise."""
    from chaosx_bot.bot import ChaosXBot

    settings = SimpleNamespace(
        discord_token="dummy",
        owner_id=789502982122373150,
        server_owner_name="Hoops McCann",
        bot_maker_name="Hoops McCann",
        main_dev_name="Hoops McCann",
    )
    bot = cast(Any, object.__new__(ChaosXBot))
    bot.settings = settings
    assert "Server owner" in bot.server_facts_for_request("who made you?")
    assert "Server owner" in bot.server_facts_for_request("who is the main developer?")
    assert "Server owner" in bot.server_facts_for_request("who owns this server?")
    assert bot.server_facts_for_request("how does the zombie event work?") == ""
    # Owner identity is ID-anchored: a same-name member must not be confused
    # with the owner. The facts block carries the owner's user id.
    facts = bot.server_facts_block()
    assert "Hoops McCann (Discord user id 789502982122373150)" in facts



def test_identity_questions_trigger_server_facts_lookup() -> None:
    """Natural maker/owner/dev phrasings must fetch the facts, not improvise."""
    from chaosx_bot.bot import ChaosXBot, request_needs_server_facts

    terms = ChaosXBot._SERVER_FACTS_LOOKUP_TERMS
    for question in (
        "who made you?",
        "who is your developer?",
        "who developed you?",
        "who made this bot?",
        "who is your creator?",
        "who owns the bot?",
        "who is the bot maker?",
        "who is behind ChaosX?",
        "who runs this server?",
        "who is the server owner?",
        "who maintains the bot?",
    ):
        assert request_needs_server_facts(question, terms), question


def test_unrelated_questions_do_not_trigger_server_facts_lookup() -> None:
    from chaosx_bot.bot import ChaosXBot, request_needs_server_facts

    terms = ChaosXBot._SERVER_FACTS_LOOKUP_TERMS
    for question in (
        "what events does the mod add?",
        "how do I install the mod?",
        "who is Holly?",
        "what mod is this?",
        "how many evolution stages does Fury have?",
        "",
    ):
        assert not request_needs_server_facts(question, terms), question


def test_server_facts_block_tells_the_bot_to_answer_directly() -> None:
    from chaosx_bot.bot import ChaosXBot

    bot = ChaosXBot.__new__(ChaosXBot)
    bot.settings = SimpleNamespace(
        server_owner_name="Hoops McCann",
        owner_id=789502982122373150,
        bot_maker_name="Hoops McCann",
        main_dev_name="Hoops McCann",
    )
    block = bot.server_facts_block()
    assert "ChaosX bot maker: Hoops McCann" in block
    assert "never say you do not know" in block



def test_owner_message_ask_passes_server_facts() -> None:
    """Regression: the owner mention/reply path built its prompt with no facts,
    so the model refused to name the bot maker instead of answering."""
    import ast
    import pathlib

    import chaosx_bot

    src = pathlib.Path(chaosx_bot.__file__).with_name("bot.py").read_text()
    tree = ast.parse(src)
    fn = next(
        node
        for node in tree.body
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "run_admin_ask_message"
    )
    calls = [
        node
        for node in ast.walk(fn)
        if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "build_owner_prompt"
    ]
    assert calls, "build_owner_prompt call not found in run_admin_ask_message"
    kwargs = {kw.arg for call in calls for kw in call.keywords}
    assert "server_facts" in kwargs, "owner path must pass server_facts"


def test_cost_questions_in_plain_money_wording() -> None:
    """Hoops asked "how much money do your responds spend" and got no cost context."""
    from chaosx_bot.auto_scan import looks_like_cost_question

    for question in (
        "how much money do your responds spend",
        "how much money do your responses spend",
        "how much do your replies cost",
        "how much does answering cost",
        "what does each reply cost",
        "how much money do you cost",
        "what is your cost",
        "how many tokens do you use",
    ):
        assert looks_like_cost_question(question), question


def test_unrelated_questions_are_not_cost_questions() -> None:
    from chaosx_bot.auto_scan import looks_like_cost_question

    for question in (
        "where is the Germany focus tree",
        "how do I install the mod",
        "what events exist",
    ):
        assert not looks_like_cost_question(question), question


def test_public_model_completion_strips_tool_markup() -> None:
    """The direct no-tools path must never post raw tool-call markup."""
    import pathlib

    import chaosx_bot

    src = pathlib.Path(chaosx_bot.__file__).with_name("bot.py").read_text()
    start = src.index("async def _public_model_completion(")
    assert "strip_tool_call_markup(" in src[start:start + 8000]

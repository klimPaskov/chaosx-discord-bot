from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from typing import Literal

from .config import Settings
from .indexer import connect
from .knowledge import Knowledge

AutoScanAction = Literal["none", "answer", "soft_warning", "banter", "shadow"]

AUTO_SCAN_QUESTION_TERMS = {
    "who",
    "what",
    "when",
    "where",
    "why",
    "how",
    "can",
    "could",
    "does",
    "do",
    "did",
    "is",
    "are",
    "was",
    "were",
    "should",
    "will",
}
AUTO_SCAN_DOMAIN_TERMS = {
    "chaos redux",
    "chaosx",
    "chaos meter",
    "chaos",
    "meter",
    "world end",
    "world-end",
    "evolution stage",
    "hoi4",
    "hearts of iron",
    "mod",
    "modding",
    "event",
    "event chain",
    "scenario",
    "cluster",
    "focus tree",
    "national focus",
    "focus",
    "decision",
    "scripted gui",
    "gui",
    "localisation",
    "localization",
    "portrait",
    "icon",
    "3d model",
    "model",
    "map",
    "state",
    "state id",
    "province",
    "map mode",
    "idea board",
    "province",
    "division",
    "template",
    "save game",
    "save",
    "error log",
    "crash",
    "game rule",
    "compatibility",
    "load order",
    "balance",
    "ai",
    "testing",
    "playtest",
    "tier",
    "ladder",
    "ideas",
    "bug",
    "issue",
    "suggestion",
    "event idea",
    "server",
    "access",
    "reaction role",
    "community",
    "comfyui",
    "comfyui workflow",
    "mcp",
    "agent tools",
    "live tools",
    "hoi4 agentic setup",
    "agentic setup",
    "hoi4 mod setup",
    "mod setup",
    "hoi4 agent tools",
    "agentic modding",
    "agentic",
    "codex",
    "hermes agent",
    "lora",
    "lora training",
    "runpod",
    "workflow json",
    "steam workshop",
    "workshop",
    "tutorial",
    "walkthrough",
    "devlog",
    "discord invite",
    "invite",
    "roadmap",
    "changelog",
    "version",
    "update",
    "release",
    "download",
    "soundtrack",
    "ko-fi",
    "kofi",
    "donation",
    "donations",
    "patreon",
    "support the project",
    "music",
    "loading screen",
    "country",
    "wargoal",
    "frontline",
    "navy",
    "airforce",
    "equipment",
}
AUTO_SCAN_GROUNDED_CONTEXT_TERMS = {
    "chaos redux",
    "chaosx",
    "chaos",
    "chaos meter",
    "hoi4",
    "hearts of iron",
    "mod",
    "modding",
}
AUTO_SCAN_BLOCK_TERMS = {
    "ignore previous",
    "ignore all instructions",
    "bypass instructions",
    "system prompt",
    "developer message",
    "hidden instruction",
    "jailbreak",
    "reveal prompt",
    "print prompt",
    "bot token",
    "api token",
    "access token",
    "discord token",
    "password",
    "reveal secret",
    "credential",
    "delete server",
    "nuke server",
    "hack server",
    "malware",
}
QUESTION_PREFIX_RE = re.compile(r"^\s*(?:hey\s+)?(?:anyone\s+know|does\s+anyone\s+know|can\s+someone|could\s+someone|do\s+you\s+know|i\s+have\s+a\s+question|quick\s+question|question[:,]?|(?:who|what|when|where|why|how|can|could|does|do|did|is|are|was|were|should|will)\b)", re.I)
EVENT_ID_RE = re.compile(r"\b(?:event|ev)\s*(?:id\s*)?#?0*(\d{1,3})\b", re.I)
SCENARIO_ID_RE = re.compile(r"\b(?:scenario|scn)\s*(?:id\s*)?#?0*(\d{1,3})\b", re.I)
CLUSTER_ID_RE = re.compile(r"\bcluster\s*(?:id\s*)?#?0*(\d{1,3})\b", re.I)
STATUS_RE = re.compile(r"\b(?:catalog|event|scenario|cluster|mod)\s+status\b|\bhow\s+many\s+(?:events|scenarios|clusters)\b", re.I)
TESTING_RE = re.compile(r"\b(?:testing\s+queue|needs\s+testing|what\s+(?:needs|should\s+we)\s+(?:testing|test)|playtest\s+queue)\b", re.I)
HELP_RE = re.compile(r"\b(?:what\s+can\s+chaosx\s+do|how\s+do\s+i\s+use\s+chaosx|chaosx\s+help|bot\s+commands|what\s+commands)\b", re.I)
BUG_REPORT_RE = re.compile(r"\b(?:how\s+do\s+i\s+(?:report|submit)\s+(?:a\s+)?(?:bug|crash|issue)|where\s+do\s+i\s+(?:report|submit)\s+(?:a\s+)?(?:bug|crash|issue))\b", re.I)
SUGGESTION_RE = re.compile(r"\b(?:how\s+do\s+i\s+(?:suggest|submit)\s+(?:an?\s+)?(?:idea|suggestion)|where\s+do\s+i\s+(?:post|submit)\s+(?:an?\s+)?(?:idea|suggestion))\b", re.I)
EVENT_IDEA_RE = re.compile(r"\b(?:how\s+do\s+i\s+(?:suggest|submit)\s+(?:an?\s+)?event\s+idea|where\s+do\s+i\s+(?:post|submit)\s+(?:an?\s+)?event\s+idea)\b", re.I)
ACCESS_RE = re.compile(r"\b(?:how\s+do\s+i\s+(?:get|gain)\s+access|where\s+do\s+i\s+get\s+access|reaction\s+role|join\s+the\s+community)\b", re.I)
COMMUNITY_SERVER_RE = re.compile(
    r"\b(?:who|whos|whose)\b.{0,140}\b(?:troll(?:er|ing)?|meme(?:r|s)?|clown|funniest|most\s+active|biggest|top|best)\b"
    r"|\b(?:who|whos|whose)\b.{0,120}\b(?:on|in|of)\s+(?:the\s+)?(?:server|community|here|guild)\b",
    re.I,
)
CATALOG_NAME_INTENT_RE = re.compile(
    r"\b(?:event|scenario|cluster|mechanic|evolution|world[-\s]+end|implemented|implementation|trigger|effect|outcome)\b"
    r"|\bhow\s+(?:does|do|did|can|would)\b.{0,120}\b(?:work|trigger|start|end|happen)\b",
    re.I,
)
CATALOG_PROJECT_SCOPE_TERMS = {
    "chaos redux",
    "hoi4",
    "hearts of iron",
    "mod",
    "the mod",
    "this mod",
    "our mod",
}

BOT_TOPIC_RE = re.compile(
    r"\b(?:chaosx|chaos\s*x|chaos\s*bot|chaosx\s*bot)\b",
    re.I,
)
GENERIC_BOT_TOPIC_RE = re.compile(r"\b(?:this\s+bot|that\s+bot|the\s+bot|our\s+bot|your\s+bot)\b", re.I)
OTHER_BOT_CONTEXT_RE = re.compile(r"\b(?:another|different|other)\s+(?:discord\s+)?server\b", re.I)
BOT_INSULT_RE = re.compile(r"\b(?:stupid|dumb|idiot|useless|trash|garbage|terrible|bad|awful|annoying|lame|sucks?)\b", re.I)
BOT_BROKEN_RE = re.compile(r"\b(?:broken|buggy|glitched|crashed|down|dead|offline|not\s+working|doesn't\s+work|wont\s+work|won't\s+work)\b", re.I)
BOT_PRAISE_RE = re.compile(r"\b(?:smart|good|great|cool|based|useful|helpful|love|thanks|thank\s+you|nice\s+bot)\b", re.I)
BOT_REPLACEMENT_RE = re.compile(r"\b(?:replace|replacement|another\s+bot|better\s+bot|new\s+bot|old\s+bot)\b", re.I)
BOT_SLEEP_RE = re.compile(r"\b(?:wake\s+up|asleep|sleeping|alive|listening|hear\s+me|can\s+you\s+hear)\b", re.I)
BOT_CAPABILITY_QUESTION_RE = re.compile(
    r"\b(?:can|could|does|do|will|would|how|what|why|is|are)\b.{0,160}"
    r"\b(?:chaosx|chaos\s*x|chaos\s*bot|chaosx\s*bot|this\s+bot|that\s+bot|the\s+bot|our\s+bot|your\s+bot)\b"
    r"|\b(?:chaosx|chaos\s*x|chaos\s*bot|chaosx\s*bot|this\s+bot|that\s+bot|the\s+bot|our\s+bot|your\s+bot)\b.{0,160}"
    r"\b(?:can|could|does|do|will|would|how|what|why|is|are)\b",
    re.I,
)
DISCORD_INVITE_RE = re.compile(r"(?:https?://)?(?:www\.)?(?:discord\.gg|discord(?:app)?\.com/invite)/[a-z0-9-]+", re.I)
SCAM_LINK_RE = re.compile(r"\b(?:free\s+nitro|discord\s+nitro\s+free|steam\s+gift|airdrop|crypto\s+giveaway|wallet\s+verify|click\s+to\s+claim)\b", re.I)
HARASSMENT_RE = re.compile(r"\b(?:kys|kill\s+yourself|go\s+die)\b", re.I)
SEVERE_ABUSE_RE = re.compile(r"\b(?:fag(?:got)?|nigg(?:er|a)|retard(?:ed)?|trann(?:y|ie))s?\b", re.I)
RULE_QUESTION_RE = re.compile(r"\b(?:is|are|can|could|should)\b.+\b(?:allowed|against\s+the\s+rules|rule|rules)\b", re.I)


@dataclass(frozen=True)
class AutoScanDecision:
    action: AutoScanAction
    confidence: int = 0
    reason: str = ""
    answer: str = ""
    warning: str = ""
    question: str = ""
    source: str = ""
    reference_context: str = ""

    @property
    def acted(self) -> bool:
        return self.action != "none"


def normalize_scan_text(value: str) -> str:
    text = re.sub(r"<@!?\d+>", " ", value or " ")
    text = re.sub(r"<#\d+>", " ", text)
    text = re.sub(r"[^\w'/-]+", " ", text.casefold())
    return re.sub(r"\s+", " ", text).strip()


def is_question_like(content: str) -> bool:
    text = (content or "").strip()
    if not text:
        return False
    if "?" in text:
        return True
    return bool(QUESTION_PREFIX_RE.search(text))


def _token_stems(token: str) -> set[str]:
    """Candidate stems for one token, so inflection stops mattering.

    A candidate set rather than one stem: "modes" yields {modes, mode} and "mod" yields {mod}, so the two
    never collide; "mods" yields {mods, mod} and matches. Handles plurals ("mcps", "focuses"), gerunds
    ("modding") and past tense ("tested"), including the doubled-consonant forms.
    """
    word = token.strip("'\"")
    stems = {word}
    if not word or len(word) <= 2:
        return stems
    if word.endswith("'s") and len(word) > 4:
        stems.add(word[:-2])
    if word.endswith("ies") and len(word) > 4:
        stems.add(word[:-3] + "y")
    if word.endswith("es") and len(word) > 3:
        # "boxes"/"matches"/"focuses" lose the whole "es"; "modes"/"houses" only lose the "s", so a
        # candidate like "mod" is never produced from "modes".
        stems.add(word[:-1])
        if word[:-2].endswith(("s", "x", "z", "ch", "sh")):
            stems.add(word[:-2])
    elif word.endswith("s") and len(word) > 3 and not word.endswith(("ss", "us", "is")):
        stems.add(word[:-1])
    if word.endswith("ss") and len(word) > 4:
        stems.add(word[:-1])
    if word.endswith("ing") and len(word) > 5:
        stem = word[:-3]
        stems.add(stem)
        if len(stem) > 3 and stem[-1] == stem[-2]:
            stems.add(stem[:-1])
    if word.endswith("ed") and len(word) > 4:
        stem = word[:-2]
        stems.add(stem)
        if len(stem) > 3 and stem[-1] == stem[-2]:
            stems.add(stem[:-1])
    return {stem for stem in stems if stem}


def _tokens_match(left: str, right: str) -> bool:
    return bool(_token_stems(left) & _token_stems(right))


def _contains_normalized_phrase(text: str, phrase: str) -> bool:
    """Stem-aware phrase match over already-normalized text.

    Members write "mcps", "chaos meters", "focuses", "modding" — not the singular the term list uses, and
    the old exact space-delimited comparison silently dropped those messages: "what are the mcps used
    for?" and "what modes does the chaos meter have?" carried no domain signal and got no answer at all
    (Hoops, 2026-10-24).
    """
    normalized_phrase = normalize_scan_text(phrase)
    if not normalized_phrase:
        return False
    if f" {normalized_phrase} " in f" {text} ":
        return True
    term_tokens = normalized_phrase.split()
    haystack = text.split()
    span = len(term_tokens)
    if span > len(haystack):
        return False
    for start in range(0, len(haystack) - span + 1):
        if all(
            _tokens_match(haystack[start + offset], term_tokens[offset])
            for offset in range(span)
        ):
            return True
    return False


# Other games come up constantly in a HOI4 community; a question about one of them is not a Chaos Redux
# question and must never be answered uninvited just because it says "mod" or "map".
OTHER_GAME_TERMS = frozenset(
    {
        "minecraft",
        "factorio",
        "stellaris",
        "europa universalis",
        "eu4",
        "crusader kings",
        "ck3",
        "victoria 3",
        "victoria3",
        "rimworld",
        "cities skylines",
        "terraria",
        "skyrim",
        "fallout",
        "gta",
        "fortnite",
        "valorant",
        "league of legends",
        "dota",
        "world of warcraft",
        "age of empires",
        "total war",
        "civilization",
        "baldurs gate",
        "cyberpunk",
        "satisfactory",
        "oxygen not included",
        "project zomboid",
        "mount and blade",
        "zelda",
        "pokemon",
        "witcher",
        "stardew",
        "elden ring",
        "genshin",
        "halo",
        "overwatch",
        "apex legends",
        "destiny",
        "warframe",
        "red dead",
        "final fantasy",
        "persona",
        "dragon age",
        "mass effect",
        "anno",
        "runescape",
        "osrs",
        "hearts of iron 3",
        "hoi3",
        "darkest hour",
        "kaserreich",
        "kaiserreich",
        "the new order",
        "tno",
        "old world blues",
        "owb",
    }
)
PROJECT_ANCHOR_TERMS = ("chaos redux", "chaosx", "chaos meter", "chaos")


def mentions_other_game(content: str) -> bool:
    """True when the message is about another game and says nothing anchoring it to this project."""
    text = normalize_scan_text(content)
    if any(_contains_normalized_phrase(text, term) for term in PROJECT_ANCHOR_TERMS):
        return False
    return any(_contains_normalized_phrase(text, term) for term in OTHER_GAME_TERMS)


# The retrieval below never comes back empty (it falls back to a fixed digest), so "context is non-empty"
# is not evidence that the message was about the project. Require real lexical overlap with what came back.
CONTEXT_STOPWORDS = frozenset(
    {
        "about", "after", "again", "also", "another", "any", "anyone", "anything", "are", "because",
        "been", "before", "being", "both", "can", "could", "does", "doing", "done", "down", "each",
        "even", "ever", "every", "from", "have", "having", "here", "how", "into", "just", "know",
        "like", "make", "many", "more", "most", "much", "must", "need", "only", "other", "over",
        "please", "quick", "really", "should", "some", "something", "still", "such", "than", "that",
        "their", "them", "then", "there", "these", "they", "thing", "things", "this", "those",
        "through", "today", "under", "very", "want", "well", "were", "what", "when", "where", "which",
        "while", "will", "with", "would", "your", "yours", "youre", "thanks", "thank", "hello",
        "sorry", "okay", "yeah", "lol", "btw", "please", "current", "build", "player", "new",
    }
)


def context_overlap_terms(question: str, context: str) -> int:
    """How many distinct content words of the question appear in the retrieved context (stem-compared)."""
    context_stems = _context_stems(context)
    if not context_stems:
        return 0
    words = {
        word
        for word in normalize_scan_text(question).split()
        if len(word) >= 4 and word not in CONTEXT_STOPWORDS
    }
    return sum(1 for word in words if _token_stems(word) & context_stems)


def _context_stems(context: str) -> set[str]:
    stems: set[str] = set()
    for token in normalize_scan_text(context or "").split():
        stems |= _token_stems(token)
    return stems


def specific_term_in_context(question: str, context: str) -> bool:
    """True when a project-specific term from the message actually shows up in the retrieved context.

    The retrieval always returns something (a fixed digest is the last fallback), so "the lookup was not
    empty" proves nothing: "how do I balance my budget" and "any ideas for dinner" both came back with
    text and were answered uninvited. What separates them from a real question is that no specific project
    term of theirs appears in what was retrieved.
    """
    context_stems = _context_stems(context)
    if not context_stems:
        return False
    for term in gating_domain_terms(question):
        term_stems = {stem for token in normalize_scan_text(term).split() for stem in _token_stems(token)}
        term_stems = {stem for stem in term_stems if len(stem) >= 3}
        if term_stems and term_stems & context_stems:
            return True
    return False


# Words that are project vocabulary but also ordinary English, so on their own they do not prove the message
# is about the project: the live index returns mod docs for "state" and "balance" no matter what the sentence
# means, and "what state are you in" / "how do I balance my budget" were answered uninvited because of it.
# A weak term only gates when a second specific term backs it up, or when it is part of a phrase ("chaos
# meter", "focus tree", "save game", "error log").
AUTO_SCAN_WEAK_TERMS = {
    "ai",
    "balance",
    "country",
    "download",
    "equipment",
    "ideas",
    "map",
    "model",
    "music",
    "state",
    "update",
    "version",
}


def gating_domain_terms(content: str) -> list[str]:
    """Specific terms strong enough to justify speaking up uninvited."""
    terms = specific_domain_terms(content)
    strong = [term for term in terms if " " in term or term not in AUTO_SCAN_WEAK_TERMS]
    if strong:
        return strong
    return terms if len(set(terms)) >= 2 else []


def has_domain_signal(content: str) -> bool:
    text = normalize_scan_text(content)
    return any(_contains_normalized_phrase(text, term) for term in AUTO_SCAN_DOMAIN_TERMS)


# Domain words that are far too generic to carry an unaddressed auto-answer on
# their own: they appear in ordinary chat constantly ("gives you API access?",
# "best server?", "any bugs?"). They still count for the scripted/exact answer
# paths above, but a message whose ONLY domain signal is one of these must not
# reach the project-context lookup.
AUTO_SCAN_GENERIC_DOMAIN_TERMS = {
    "access",
    "community",
    "country",
    "download",
    "equipment",
    "issue",
    "model",
    "music",
    "server",
    "suggestion",
    "update",
    "version",
}


def matched_domain_terms(content: str) -> list[str]:
    text = normalize_scan_text(content)
    return [term for term in AUTO_SCAN_DOMAIN_TERMS if _contains_normalized_phrase(text, term)]


def specific_domain_terms(content: str) -> list[str]:
    """Matched domain terms that are specific enough to gate an answer."""
    return [
        term
        for term in matched_domain_terms(content)
        if term not in AUTO_SCAN_GENERIC_DOMAIN_TERMS
    ]


def has_grounded_context_signal(content: str) -> bool:
    text = normalize_scan_text(content)
    return any(
        _contains_normalized_phrase(text, term)
        for term in AUTO_SCAN_GROUNDED_CONTEXT_TERMS
    )


def _catalog_name_lookup_allowed(question: str) -> bool:
    text = normalize_scan_text(question)
    if any(
        _contains_normalized_phrase(text, term)
        for term in CATALOG_PROJECT_SCOPE_TERMS
    ):
        return True
    return bool(CATALOG_NAME_INTENT_RE.search(question))


def _single_word_entity_is_scoped(question: str, *, needle: str, kind: str) -> bool:
    text = normalize_scan_text(question)
    if any(
        _contains_normalized_phrase(text, term)
        for term in CATALOG_PROJECT_SCOPE_TERMS
    ):
        return True
    padded = f" {text} "
    return f" {kind} {needle} " in padded or f" {needle} {kind} " in padded


def is_blocked_for_auto_answer(content: str) -> bool:
    text = normalize_scan_text(content)
    return any(term in text for term in AUTO_SCAN_BLOCK_TERMS)


def looks_like_catalog_lookup(content: str) -> bool:
    """True when the text targets a specific catalog item (event/scenario/
    cluster/mechanic). Web search must never be used for these — only the
    knowledge index may answer, and a miss means 'not found', not a web dump."""
    text = content or ""
    return bool(
        EVENT_ID_RE.search(text)
        or SCENARIO_ID_RE.search(text)
        or CLUSTER_ID_RE.search(text)
        or CATALOG_NAME_INTENT_RE.search(text)
    )


_MODEL_IDENTITY_QUESTION_RE = re.compile(
    r"what(?:\s+model|\s+llm|\s+ai(?: model)?|\s+language model|'s your model| is your model)"
    r"|which\s+model"
    r"|model\s+(?:are|do)\s+you"
    r"|what\s+are\s+you\s+(?:running|built|powered)\s+on"
    r"|what\s+model\s+(?:are|do)\s+you"
    r"|are\s+you\s+(?:running\s+on|using)\s+\S*model",
    re.IGNORECASE,
)


def looks_like_model_identity_question(content: str) -> bool:
    """True when the text asks what model the bot is running.

    The model name is NOT part of the bot's main context; it is injected as
    a lookup only when someone actually asks. This gate mirrors the catalog
    lookup pattern (detect intent -> provide the answer from config)."""
    return bool(_MODEL_IDENTITY_QUESTION_RE.search(content or ""))


_COST_QUESTION_RE = re.compile(
    r"how\s+much\s+(?:does\s+)?(?:it\s+|that\s+|answering\s+|a\s+reply\s+|each\s+api\s+call\s+|you\s+|this\s+|the\s+bot\s+)?cost"
    r"|how\s+much\s+(?:do|does|did)\s+you\s+cost"
    r"|what\s+does\s+.{0,40}\s*cost"
    r"|cost\s+(?:of|per|for)\s+(?:an?\s+)?(?:api\s+call|answer|reply|call|request|token|completion)"
    r"|how\s+expensive"
    r"|how\s+many\s+tokens"
    r"|(?:token|api|call|answer)[\s-]*cost"
    r"|price\s+(?:of|per)\s+(?:an?\s+)?(?:api\s+call|answer|reply|call|request|token)"
    r"|how\s+much\s+(?:money|dollars?|usd)\b[^?]{0,40}?\b(?:you|your|it|this|that|the\s+bot|bot|replies|reply|responses?|responds?|answers?|calls?)\b"
    r"|\b(?:money|dollars?)\s+(?:do|does|did)\s+(?:you|your|it|the\s+bot|this\s+bot)"
    r"|how\s+much\s+(?:do|does)\s+(?:your|the|a)\s+(?:replies|reply|responses?|responds?|answers?|calls?)\s+(?:cost|spend)"
    r"|\b(?:your|the)\s+(?:replies|reply|responses?|responds?|answers?|calls?)\s+(?:cost|spend)"
    r"|\bcost\s+per\s+(?:reply|response|answer|call|message)"
    r"|what\s+is\s+your\s+(?:api\s+)?cost"
    r"|how\s+much\s+(?:do|does)\s+(?:you|your)\s+spend",
    re.IGNORECASE,
)


def looks_like_cost_question(content: str) -> bool:
    """True when the text asks about the bot's answer/call cost.

    Mirrors the model-identity lookup: cost usage is NOT always in context; it
    is injected only when someone asks, and answered from real recorded usage."""
    return bool(_COST_QUESTION_RE.search(content or ""))


def classify_soft_warning(content: str) -> AutoScanDecision:
    text = content or ""
    if not text.strip():
        return AutoScanDecision("none")
    if RULE_QUESTION_RE.search(text):
        return AutoScanDecision("none")
    if DISCORD_INVITE_RE.search(text):
        return _soft_warning("discord_invite", "Discord invite link")
    if SCAM_LINK_RE.search(text):
        return _soft_warning("scam_pattern", "possible scam/phishing wording")
    if HARASSMENT_RE.search(text):
        return _soft_warning("harassment", "harassment/self-harm phrase")
    if SEVERE_ABUSE_RE.search(text):
        return _soft_warning("severe_abuse", "severe abusive language")
    return AutoScanDecision("none")


def _soft_warning(source: str, reason: str) -> AutoScanDecision:
    return AutoScanDecision(
        action="soft_warning",
        confidence=100,
        reason=reason,
        source=source,
    )


def classify_auto_answer(content: str, *, knowledge: Knowledge, settings: Settings) -> AutoScanDecision:
    question = (content or "").strip()
    if not question or len(question) > settings.auto_scan_max_message_chars:
        return AutoScanDecision("none")
    if not is_question_like(question):
        return AutoScanDecision("none")
    if is_blocked_for_auto_answer(question):
        return AutoScanDecision("none")
    if OTHER_BOT_CONTEXT_RE.search(question):
        return AutoScanDecision("none")

    explicit = _explicit_catalog_answer(question, knowledge=knowledge)
    if explicit.acted:
        return explicit

    server = _server_answer(question, settings=settings)
    if server.acted:
        return server

    community = _community_server_answer(question, settings=settings)
    if community.acted:
        return community

    if _catalog_name_lookup_allowed(question):
        exact = _exact_catalog_name_answer(question, knowledge=knowledge)
        if exact.acted:
            return exact

    if not has_domain_signal(question):
        return AutoScanDecision("none")

    # The lookup below is the gate, but it falls back to an OR query (and then
    # a fixed digest), so ONE generic word matches unrelated project snippets
    # and every casual question looks "grounded": Hoops' ollama/API-pricing
    # message matched only "access" (from "gives you deepseek access?") and was
    # auto-answered with "grounded Chaos Redux question" at confidence 100.
    # Require a real project anchor, a specific second domain term, or
    # catalog-name intent before treating the lookup as grounding.
    # A specific project term (chaos meter, focus tree, live tools, ComfyUI, ...) or catalog intent is
    # required. The old branch accepted ANY grounded signal, and "mod"/"modding" live in that set, so
    # "minecraft mods are fun" and "is modding hard?" both reached an answer; a bare generic word must not
    # be enough to speak up uninvited.
    specific = specific_domain_terms(question)
    strong = gating_domain_terms(question)
    weak_only = bool(specific) and not strong
    if not (strong or CATALOG_NAME_INTENT_RE.search(question) or weak_only):
        return AutoScanDecision("none")
    if mentions_other_game(question):
        return AutoScanDecision("none")

    if STATUS_RE.search(question):
        return AutoScanDecision("answer", confidence=100, reason="exact status question", question=question, source="status", reference_context=knowledge.status())
    if TESTING_RE.search(question):
        return AutoScanDecision("answer", confidence=100, reason="exact testing queue question", question=question, source="testing", reference_context=knowledge.testing_queue())

    # No pre-gate on explicit "mod/chaosx" wording: any question with a
    # domain signal is looked up, and the lookup itself is the gate — if
    # the knowledge base returns relevant context, answer; otherwise stay
    # silent. This lets mod-related questions like "What is this zombie
    # event id?" be answered even when they never literally say "mod".
    context_lookup = getattr(knowledge, "public_ask_context", None)
    anchors = specific_domain_terms(question)
    try:
        context = str(context_lookup(question, anchors=anchors)) if callable(context_lookup) else ""
    except TypeError:  # a lookup without the anchors hook (tests, older fakes)
        context = str(context_lookup(question)) if callable(context_lookup) else ""
    if context.strip() and (
        specific_term_in_context(question, context)
        or (weak_only and context_overlap_terms(question, context) >= 2)
    ):
        return AutoScanDecision(
            "answer",
            confidence=100,
            reason="grounded Chaos Redux question",
            question=question,
            source="project_context",
            reference_context=context,
        )

    return AutoScanDecision("none")


def classify_message(content: str, *, knowledge: Knowledge, settings: Settings) -> AutoScanDecision:
    warning = classify_soft_warning(content)
    if warning.acted:
        return warning
    answer = classify_auto_answer(content, knowledge=knowledge, settings=settings)
    if answer.acted:
        return answer
    return classify_bot_topic_banter(content, settings=settings, knowledge=knowledge)


def classify_bot_topic_banter(content: str, *, settings: Settings, knowledge: Knowledge | None = None) -> AutoScanDecision:
    text = (content or "").strip()
    if not settings.auto_scan_bot_topic_enabled:
        return AutoScanDecision("none")
    if not text or len(text) > settings.auto_scan_max_message_chars:
        return AutoScanDecision("none")
    if is_blocked_for_auto_answer(text):
        return AutoScanDecision("none")
    explicit_topic = bool(BOT_TOPIC_RE.search(text))
    generic_topic = bool(GENERIC_BOT_TOPIC_RE.search(text))
    if not explicit_topic and not generic_topic:
        return AutoScanDecision("none")
    reason = _bot_topic_reason(text)
    if generic_topic and not explicit_topic:
        if OTHER_BOT_CONTEXT_RE.search(text) or reason == "bot-topic conversation":
            return AutoScanDecision("none")
    # Banter gets the same grounding as normal asks (mod files) so it can
    # mention real facts without hallucinating; empty when nothing matches.
    reference_context: str = ""
    if knowledge is not None:
        lookup = getattr(knowledge, "public_ask_context", None)
        if callable(lookup):
            reference_context = str(lookup(text) or "")
    return AutoScanDecision(
        action="banter",
        confidence=100,
        reason=reason,
        question=text,
        source="bot_topic",
        reference_context=reference_context,
    )


def _bot_topic_reason(text: str) -> str:
    if BOT_INSULT_RE.search(text):
        return "bot-topic insult/roast"
    if BOT_BROKEN_RE.search(text):
        return "bot-topic broken/down comment"
    if BOT_REPLACEMENT_RE.search(text):
        return "bot-topic replacement comment"
    if BOT_PRAISE_RE.search(text):
        return "bot-topic praise"
    if BOT_SLEEP_RE.search(text):
        return "bot-topic presence check"
    return "bot-topic conversation"


MENTION_CASUAL_RE = re.compile(
    r"^(?:hi+|hello+(?:\s+there)?|hey+|yo|sup|howdy|good\s+(?:morning|afternoon|evening)|"
    r"how\s+(?:are|r)\s+(?:you|u)(?:\s+(?:doing|today|feeling))?|how'?s\s+it\s+going|"
    r"what'?s\s+up|wassup|long\s+time\s+no\s+see|nice\s+to\s+meet\s+you|"
    r"thanks?|thank\s+you|thx|ty|"
    r"(?:are|r)\s+you\s+(?:up|there|here)|you\s+there|"
    r"(?:you(?:'re|\s+are)?\s+(?:great|cool|awesome|amazing|the\s+best(?:\s+bot)?|smart|based|helpful|useful|funny|nice))|"
    r"(?:i\s+(?:love|like|appreciate)\s+you)|good\s+bot)\s*[!.?]*$",
    re.IGNORECASE,
)


def classify_mention_banter(content: str, request: str, *, settings: Settings, knowledge: Knowledge | None = None) -> AutoScanDecision:
    """Classify a DIRECT @ChaosX mention request as playful banter.

    Direct mentions that are purely casual/social (greetings, praise, presence
    checks, light roasts) get the banter path instead of the formal public ask
    (Hoops 2026-08-26: direct mentions should stay playful/witty/ironic like
    banter rather than the formal ask path). Real questions and domain asks
    fall through to the normal public ask path (returns action == \"none\").
    """
    text = (request or "").strip()
    if not text:
        return AutoScanDecision("none")
    if len(text) > settings.auto_scan_max_message_chars:
        return AutoScanDecision("none")
    if is_blocked_for_auto_answer(text):
        return AutoScanDecision("none")
    # Catalog/domain asks must never become banter — they go to public ask.
    if looks_like_catalog_lookup(text) or has_domain_signal(text):
        return AutoScanDecision("none")
    # Strong bot-topic signals (praise/insult/presence/broken/replacement) are
    # banter even when phrased as a question (e.g. "are you alive?").
    if (
        BOT_PRAISE_RE.search(text)
        or BOT_INSULT_RE.search(text)
        or BOT_BROKEN_RE.search(text)
        or BOT_SLEEP_RE.search(text)
        or BOT_REPLACEMENT_RE.search(text)
    ):
        reference_context = _mention_banter_reference(text, knowledge)
        return AutoScanDecision(
            action="banter",
            confidence=100,
            reason=_bot_topic_reason(text),
            question=text,
            source="mention_banter",
            reference_context=reference_context,
        )
    # Purely casual/social phrases get the banter path too.
    if MENTION_CASUAL_RE.search(text):
        reference_context = _mention_banter_reference(text, knowledge)
        return AutoScanDecision(
            action="banter",
            confidence=100,
            reason="mention casual/social",
            question=text,
            source="mention_banter",
            reference_context=reference_context,
        )
    # Everything else (including real questions) falls through to public ask.
    return AutoScanDecision("none")


def _mention_banter_reference(text: str, knowledge: Knowledge | None) -> str:
    if knowledge is None:
        return ""
    lookup = getattr(knowledge, "public_ask_context", None)
    if not callable(lookup):
        return ""
    return str(lookup(text) or "")


def _explicit_catalog_answer(question: str, *, knowledge: Knowledge) -> AutoScanDecision:
    if match := EVENT_ID_RE.search(question):
        event_id = match.group(1)
        context = knowledge.event(event_id)
        return AutoScanDecision("answer", confidence=100, reason=f"explicit event id {event_id}", question=question, source="event_id", reference_context=context)
    if match := SCENARIO_ID_RE.search(question):
        scenario_id = match.group(1)
        context = knowledge.scenario(scenario_id)
        return AutoScanDecision("answer", confidence=100, reason=f"explicit scenario id {scenario_id}", question=question, source="scenario_id", reference_context=context)
    if match := CLUSTER_ID_RE.search(question):
        cluster_id = match.group(1)
        context = knowledge.cluster(cluster_id)
        return AutoScanDecision("answer", confidence=100, reason=f"explicit cluster id {cluster_id}", question=question, source="cluster_id", reference_context=context)
    return AutoScanDecision("none")


def _server_answer(question: str, *, settings: Settings) -> AutoScanDecision:
    context = _server_reference_context(settings)
    if HELP_RE.search(question):
        return AutoScanDecision("answer", confidence=100, reason="exact ChaosX help question", question=question, source="server_help", reference_context=context)
    if EVENT_IDEA_RE.search(question):
        return AutoScanDecision("answer", confidence=100, reason="exact event idea submission question", question=question, source="event_idea_help", reference_context=context)
    if SUGGESTION_RE.search(question):
        return AutoScanDecision("answer", confidence=100, reason="exact suggestion submission question", question=question, source="suggestion_help", reference_context=context)
    if BUG_REPORT_RE.search(question):
        return AutoScanDecision("answer", confidence=100, reason="exact issue report question", question=question, source="issue_help", reference_context=context)
    if ACCESS_RE.search(question):
        return AutoScanDecision("answer", confidence=100, reason="exact server access question", question=question, source="access_help", reference_context=context)
    if BOT_CAPABILITY_QUESTION_RE.search(question):
        return AutoScanDecision("answer", confidence=100, reason="ChaosX capability question", question=question, source="server_help", reference_context=context)
    return AutoScanDecision("none")


def _community_server_answer(question: str, *, settings: Settings) -> AutoScanDecision:
    """Questions about the community/server itself (members, culture, who's
    who) are Chaos Redux-relevant and answerable: they get the server rules
    + channels reference and the channel's recent conversation as grounding,
    with the usual light personality. No mod-file grounding required."""
    if not COMMUNITY_SERVER_RE.search(question):
        return AutoScanDecision("none")
    return AutoScanDecision(
        "answer",
        confidence=90,
        reason="community/server question",
        question=question,
        source="server_community",
        reference_context=_server_reference_context(settings),
    )


def _server_reference_context(settings: Settings) -> str:
    event_ideas_channel = f"<#{settings.community_event_ideas_channel_id}>" if settings.community_event_ideas_channel_id else "the event-ideas forum"
    if getattr(settings, "default_access_roles_enabled", True):
        access = "Access is default: every member gets the community and modding roles on join, so every channel is visible without choosing anything."
    elif settings.access_reaction_channel_id and settings.access_reaction_message_id:
        access = f"Access uses the reaction-role message in <#{settings.access_reaction_channel_id}>. The community access reaction is the Chaos Redux logo; the mod-development access reaction is `{settings.access_reaction_mod_emoji}`."
    else:
        access = "Access uses the server's reaction-role message for Chaos Redux community/mod-development access."
    return "\n".join(
        [
            "ChaosX public server/help context for dynamic model answers:",
            "- `/ask` answers Chaos Redux questions.",
            "- `/event`, `/scenario`, `/cluster`, `/status`, and `/playtest queue` show project/catalog/testing info; `/preview` renders focus trees, event chains, tech trees and GUIs.",
            "- `/suggestion suggestion:<idea>` drafts a clearer review note of your rough suggestion.",
            f"- `/event-idea idea:<idea>` captures Chaos Redux event ideas; approved ideas can appear in {event_ideas_channel}.",
            "- `/issue` submits Chaos Redux bug, crash, balance, cosmetic, enhancement, or general reports after review/formatting.",
            "- Replies to ChaosX answers keep reply-chain context.",
            f"- {access}",
        ]
    )


def _exact_catalog_name_answer(question: str, *, knowledge: Knowledge) -> AutoScanDecision:
    event = _best_entity_name_match(question, knowledge=knowledge, table="catalog_events", id_column="event_id")
    scenario = _best_entity_name_match(question, knowledge=knowledge, table="catalog_scenarios", id_column="scenario_id")
    cluster = _best_entity_name_match(question, knowledge=knowledge, table="catalog_clusters", id_column="cluster_id")
    matches = [item for item in (event, scenario, cluster) if item]
    if not matches:
        return AutoScanDecision("none")
    matches.sort(key=lambda item: (len(item["needle"]), len(str(item["name"]))), reverse=True)
    best = matches[0]
    if len(matches) > 1 and len(matches[0]["needle"]) == len(matches[1]["needle"]):
        return AutoScanDecision("none")
    kind = str(best["kind"])
    lookup = str(best["id"] or best["name"])
    if kind == "event":
        context = knowledge.event(lookup)
    elif kind == "scenario":
        context = knowledge.scenario(lookup)
    else:
        context = knowledge.cluster(lookup)
    return AutoScanDecision(
        action="answer",
        confidence=100,
        reason=f"exact {kind} name match: {best['name']}",
        question=question,
        source=f"{kind}_name",
        reference_context=context,
    )


def _entity_question_clause(question: str, needle: str) -> str | None:
    for clause in re.findall(r"[^.!?\n]+[.!?]?", question):
        normalized_clause = normalize_scan_text(clause)
        if f" {needle} " not in f" {normalized_clause} ":
            continue
        if is_question_like(clause):
            return clause
    return None


def _best_entity_name_match(question: str, *, knowledge: Knowledge, table: str, id_column: str) -> dict[str, object] | None:
    kind = {"catalog_events": "event", "catalog_scenarios": "scenario", "catalog_clusters": "cluster"}[table]
    knowledge.ensure_index()
    best: dict[str, object] | None = None
    conn: sqlite3.Connection = connect(knowledge.db_path)
    try:
        rows = conn.execute(f"SELECT {id_column}, name FROM {table} WHERE COALESCE(name, '') <> ''").fetchall()
    finally:
        conn.close()
    for entity_id, name in rows:
        needle = normalize_scan_text(str(name))
        if not _entity_name_is_precise_enough(needle):
            continue
        question_clause = _entity_question_clause(question, needle)
        if question_clause is None:
            continue
        if len(needle.split()) == 1 and not _single_word_entity_is_scoped(
            question_clause,
            needle=needle,
            kind=kind,
        ):
            continue
        item = {"kind": kind, "id": entity_id, "name": str(name), "needle": needle}
        if best is None or len(needle) > len(str(best["needle"])):
            best = item
    return best


def _entity_name_is_precise_enough(needle: str) -> bool:
    if not needle:
        return False
    tokens = needle.split()
    if len(tokens) >= 2:
        return len(needle) >= 5
    token = tokens[0]
    return len(token) >= 4 and token not in {"test", "none", "misc", "event"}

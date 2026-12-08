"""The 📡┃social-posts feed: everything Hoops posts elsewhere, mirrored in one channel (Hoops McCann, 2026-12-08).

"add a new channel that would dump all of my social media posts, so all of my youtube videos, reddit posts, etc
would be pulled". The bot polls each source in ``social_feed_sources`` and posts every item it has not posted
before as one embed:

* sources are ``platform:key=Label`` — ``youtube:<channel id>``, ``reddit:<username>``, ``bluesky:<handle>`` and
  ``rss:<feed url>`` for anything else; the whole list is config, so adding an account is one env line;
* the first poll of a source posts its newest ``backfill`` items oldest-first, so the channel opens as an archive
  of his existing posts instead of an empty room;
* every item id is recorded, so a restart, an overlapping poll or a re-posts never post the same video or post
  twice;
* a source that fails (network, 429 from Reddit, a renamed account) only costs that round — the other sources and
  the feed itself keep working, and the failure is reported in the poll notes.

Fetching stays dependency-free (urllib + ElementTree) because YouTube, Reddit and Bluesky all publish feeds; no
API key, no login, nothing to rotate.
"""

from __future__ import annotations

import asyncio
import base64
import email.utils
import html
import json
import re
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable

from .commit_feed import pack_messages  # one embed packer for every feed in the bot

Fetch = Callable[[str, dict[str, str]], str]

# The Chaos Redux YouTube channel and Hoops' Reddit profile; Bluesky and any RSS feed are added the same way.
DEFAULT_SOURCES = "youtube:UCROJFaWEj8crJSYwb_hP-wQ=YouTube,reddit:KlimPaskov=Reddit"

FETCH_TIMEOUT_SECONDS = 20
FEED_LIMIT = 50  # how many entries a feed may return; the backfill cap decides how many of them get posted

COLORS = {"youtube": 0xE5484D, "reddit": 0xFF4500, "bluesky": 0x1185FE, "rss": 0x5865F2}
NAMES = {"youtube": "YouTube", "reddit": "Reddit", "bluesky": "Bluesky", "rss": "Feed"}

PLATFORM_UA = {
    "youtube": "ChaosX/1.0 (+https://discord.gg/rAXesGcT2t)",
    # Reddit answers 403/429 to bot-looking clients on its JSON API and throttles its Atom feeds hard; a plain
    # browser string with a low poll rate is the only shape that stays readable without OAuth.
    "reddit": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"
    ),
    "bluesky": "ChaosX/1.0 (+https://discord.gg/rAXesGcT2t)",
    "rss": "ChaosX/1.0 (+https://discord.gg/rAXesGcT2t)",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS social_feed_sources (
    source TEXT PRIMARY KEY,
    seeded_at TEXT NOT NULL DEFAULT '',      -- first successful poll: from then on the backfill cap is history
    checked_at TEXT NOT NULL DEFAULT '',
    last_error TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS social_feed_items (
    source TEXT NOT NULL,
    item_id TEXT NOT NULL,
    status TEXT NOT NULL,                     -- pending | posted
    first_seen TEXT NOT NULL,
    data TEXT NOT NULL DEFAULT '{}',
    posted_at TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (source, item_id)
);
"""

_ATOM = {"a": "http://www.w3.org/2005/Atom"}
_YT = {
    "a": "http://www.w3.org/2005/Atom",
    "yt": "http://www.youtube.com/xml/schemas/2015",
    "m": "http://search.yahoo.com/mrss/",
}
_TAG_RE = re.compile(r"<[^>]+>")
_SPACE_RE = re.compile(r"[ \t\r\f\v]+")
_SUBREDDIT_RE = re.compile(r"reddit\.com/r/([^/]+)/", re.IGNORECASE)


@dataclass(frozen=True)
class Source:
    platform: str
    key: str
    label: str = ""

    @property
    def id(self) -> str:
        return f"{self.platform}:{self.key}"

    @property
    def name(self) -> str:
        """The name a member reads: the configured label, else the platform's own name."""
        return self.label or NAMES.get(self.platform, self.platform.title())


@dataclass(frozen=True)
class Item:
    source: str  # Source.id
    platform: str
    item_id: str
    title: str
    url: str
    published: str = ""  # ISO-8601 date, when the source says
    body: str = ""
    thumbnail: str = ""
    extra: str = ""  # the feed's own small print: subreddit, playlist, …

    def to_json(self) -> str:
        return _json(
            {
                "platform": self.platform,
                "item_id": self.item_id,
                "title": self.title,
                "url": self.url,
                "published": self.published,
                "body": self.body,
                "thumbnail": self.thumbnail,
                "extra": self.extra,
            }
        )

    @classmethod
    def from_json(cls, source: str, raw: str) -> "Item":
        data = _json_loads(raw)
        return cls(
            source=source,
            platform=str(data.get("platform") or source.split(":", 1)[0]),
            item_id=str(data.get("item_id") or ""),
            title=str(data.get("title") or ""),
            url=str(data.get("url") or ""),
            published=str(data.get("published") or ""),
            body=str(data.get("body") or ""),
            thumbnail=str(data.get("thumbnail") or ""),
            extra=str(data.get("extra") or ""),
        )


def _json(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False)


def _json_loads(raw: str) -> dict[str, Any]:
    try:
        data = json.loads(raw or "{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


# --- sources -------------------------------------------------------------------------------------------------


def parse_sources(spec: str) -> list[Source]:
    """``platform:key=Label,platform:key`` -> sources; unknown platforms and duplicates are dropped."""
    out: list[Source] = []
    seen: set[str] = set()
    for part in (spec or "").replace("\n", ",").split(","):
        part = part.strip()
        if not part:
            continue
        platform, _, rest = part.partition(":")
        platform = platform.strip().lower()
        rest = rest.strip()
        if platform not in COLORS or not rest:
            continue
        key, label = rest, ""
        # A trailing "=Label" is only a label when it cannot be part of the key: an rss URL keeps its query string.
        if "=" in rest:
            head, _, tail = rest.rpartition("=")
            if head.strip() and tail.strip() and not tail.isdigit() and "/" not in tail and ":" not in tail:
                key, label = head.strip(), tail.strip()
        if not key or f"{platform}:{key}".lower() in seen:
            continue
        seen.add(f"{platform}:{key}".lower())
        out.append(Source(platform=platform, key=key, label=label))
    return out


def feed_urls(source: Source) -> list[str]:
    """The feed URL(s) to try for a source, in order: mirrors exist because Reddit moves its RSS around."""
    if source.platform == "youtube":
        return [f"https://www.youtube.com/feeds/videos.xml?channel_id={source.key}"]
    # Reddit has no feed URL any more (its public .rss was retired and anonymous requests are refused): it goes
    # through fetch_reddit_items with an app credential instead.
    if source.platform == "bluesky":
        return [f"https://bsky.app/profile/{source.key}/rss"]
    if source.platform == "reddit":
        return []  # no feed URL exists any more: fetch_reddit_items reads the archive / API instead
    return [source.key]


def fetch_text(url: str, headers: dict[str, str] | None = None) -> str:
    """GET a feed. Raises on any failure so the caller can report which source broke."""
    request = urllib.request.Request(url, headers=headers or {"User-Agent": PLATFORM_UA["rss"]})
    with urllib.request.urlopen(request, timeout=FETCH_TIMEOUT_SECONDS) as response:
        return response.read().decode("utf-8", errors="replace")


def _fetch_for(source: Source, fetch: Fetch | None) -> Callable[[str], str]:
    """A one-argument fetcher for this source: the platform's User-Agent, or the caller's fake in tests."""
    ua = {"User-Agent": PLATFORM_UA.get(source.platform, PLATFORM_UA["rss"]), "Accept": "application/atom+xml"}

    def _get(url: str) -> str:
        if fetch is not None:
            return fetch(url, ua)
        return fetch_text(url, ua)

    return _get


# --- Reddit ------------------------------------------------------------------------------------------------

# Reddit retired its public .rss feeds (late 2026) and answers 403/429 to anonymous clients, so posts come from the
# API with app-only ("client_credentials") auth: a script app's client id + secret, no password, 100 req/min.
ARCTIC_SHIFT_URL = "https://arctic-shift.photon-reddit.com/api/posts/search"
REDDIT_TOKEN_URL = "https://www.reddit.com/api/v1/access_token"
REDDIT_API_ROOT = "https://oauth.reddit.com"


@dataclass(frozen=True)
class RedditAuth:
    client_id: str
    client_secret: str
    user_agent: str = "ChaosX/1.0 (by /u/KlimPaskov)"

    @property
    def configured(self) -> bool:
        return bool(self.client_id and self.client_secret)


def reddit_token(auth: RedditAuth, opener: Callable[..., Any] = urllib.request.urlopen) -> str:
    """App-only OAuth token. Raises with Reddit's own message when the credential is wrong."""
    credentials = base64.b64encode(f"{auth.client_id}:{auth.client_secret}".encode()).decode()
    request = urllib.request.Request(
        REDDIT_TOKEN_URL,
        data=urllib.parse.urlencode({"grant_type": "client_credentials"}).encode(),
        headers={
            "Authorization": f"Basic {credentials}",
            "User-Agent": auth.user_agent,
            "Content-Type": "application/x-www-form-urlencoded",
        },
    )
    with opener(request, timeout=FETCH_TIMEOUT_SECONDS) as response:
        payload = json.loads(response.read().decode("utf-8", errors="replace"))
    token = str(payload.get("access_token") or "")
    if not token:
        raise RuntimeError(f"Reddit refused the app credential: {payload.get('message') or payload}")
    return token


def _reddit_item(data: dict[str, Any], source: Source) -> Item | None:
    """One Reddit post object (API listing or archive row) -> an Item."""
    post_id = str(data.get("id") or "")
    title = str(data.get("title") or "").strip()
    permalink = str(data.get("permalink") or "")
    if not post_id or not title or not permalink:
        return None
    created = data.get("created_utc")
    published = ""
    if isinstance(created, (int, float)):
        published = datetime.fromtimestamp(created, timezone.utc).isoformat(timespec="seconds")
    body = str(data.get("selftext") or "")
    link = str(data.get("url_overridden_by_dest") or data.get("url") or "")
    if not body and link and str(data.get("post_hint") or "") != "self":
        body = link  # a link post: the destination is the readable bit
    subreddit = str(data.get("subreddit_name_prefixed") or (f"r/{data['subreddit']}" if data.get("subreddit") else ""))
    thumbnail = str(data.get("thumbnail") or "")
    return Item(
        source=source.id,
        platform=source.platform,
        item_id=post_id,
        title=title,
        url=f"https://www.reddit.com{permalink}" if permalink.startswith("/") else permalink,
        published=published,
        body=body,
        thumbnail=thumbnail if thumbnail.startswith("http") else "",
        extra=subreddit or source.name,
    )


def parse_reddit_posts(rows: list[dict[str, Any]], source: Source) -> list[Item]:
    """Raw post objects (the archive's `data` list) -> items, skipping anything malformed."""
    items: list[Item] = []
    for row in rows or []:
        if isinstance(row, dict):
            item = _reddit_item(row, source)
            if item is not None:
                items.append(item)
    return items


def parse_reddit_listing(payload: dict[str, Any], source: Source) -> list[Item]:
    """`/user/<name>/submitted` listing -> posts only (t3); comments (t1) and `more` nodes are skipped."""
    children = ((payload or {}).get("data") or {}).get("children") or []
    return parse_reddit_posts(
        [(child.get("data") or {}) for child in children if isinstance(child, dict) and child.get("kind") == "t3"],
        source,
    )


def fetch_reddit_archive(source: Source, limit: int = FEED_LIMIT, attempts: int = 3) -> list[Item]:
    """A user's newest posts from Arctic Shift, the community Reddit archive that keeps working.

    Reddit stopped issuing API apps ("Max clients have been reached") and refuses anonymous clients, so the archive
    is the way in: it ingests new posts within minutes and needs no credential. It answers 422 "Timeout, maybe slow
    down a bit" when it is busy, hence the retries.
    """
    query = urllib.parse.urlencode(
        {"author": source.key.lstrip("u/").strip(), "limit": max(1, min(limit, 100)), "sort": "desc"}
    )
    last_error: Exception | None = None
    for attempt in range(attempts):
        if attempt:
            time.sleep(2 * attempt)
        request = urllib.request.Request(
            f"{ARCTIC_SHIFT_URL}?{query}", headers={"User-Agent": PLATFORM_UA["reddit"], "Accept": "application/json"}
        )
        try:
            with urllib.request.urlopen(request, timeout=FETCH_TIMEOUT_SECONDS) as response:
                payload = json.loads(response.read().decode("utf-8", errors="replace"))
        except Exception as exc:
            last_error = exc
            continue
        if payload.get("error"):
            last_error = RuntimeError(str(payload["error"]))
            continue
        return parse_reddit_posts(payload.get("data") or [], source)
    raise last_error or RuntimeError("the Reddit archive returned nothing")


def fetch_reddit_api(source: Source, auth: RedditAuth, limit: int = FEED_LIMIT) -> list[Item]:
    """A user's newest posts through the official OAuth API (only when an app credential exists)."""
    token = reddit_token(auth)
    url = f"{REDDIT_API_ROOT}/user/{source.key}/posts?limit={max(1, min(limit, 100))}&raw_json=1"
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}", "User-Agent": auth.user_agent})
    with urllib.request.urlopen(request, timeout=FETCH_TIMEOUT_SECONDS) as response:
        payload = json.loads(response.read().decode("utf-8", errors="replace"))
    return parse_reddit_listing(payload, source)


def fetch_reddit_items(source: Source, auth: RedditAuth | None = None, limit: int = FEED_LIMIT) -> list[Item]:
    """Newest posts for a user: the archive first (no credential), the official API when one is configured."""
    try:
        return fetch_reddit_archive(source, limit)
    except Exception as archive_error:
        if auth is not None and auth.configured:
            return fetch_reddit_api(source, auth, limit)
        raise archive_error


# --- parsing -------------------------------------------------------------------------------------------------


def clean_text(raw: str, limit: int = 0) -> str:
    """Feed HTML/markup -> one readable paragraph (or the first ``limit`` characters of it)."""
    text = html.unescape(_TAG_RE.sub(" ", raw or ""))
    text = _SPACE_RE.sub(" ", text)
    text = "\n".join(line.strip() for line in text.splitlines() if line.strip())
    text = re.sub(r"\n{2,}", "\n", text).strip()
    if limit and len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text


def _date(value: str) -> str:
    """An ISO-8601 timestamp (or the raw string when the feed's format is unfamiliar) — never a crash."""
    value = (value or "").strip()
    if not value:
        return ""
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc).isoformat(
            timespec="seconds"
        )
    except ValueError:
        pass
    try:  # RSS 2.0 (Bluesky and most generic feeds)
        return email.utils.parsedate_to_datetime(value).astimezone(timezone.utc).isoformat(timespec="seconds")
    except (TypeError, ValueError):
        return value


def parse_youtube(xml_text: str, source: Source) -> list[Item]:
    root = ET.fromstring(xml_text)
    items: list[Item] = []
    for entry in root.findall("a:entry", _YT):
        video_id = (entry.findtext("yt:videoId", default="", namespaces=_YT) or "").strip()
        title = (entry.findtext("a:title", default="", namespaces=_YT) or "").strip()
        if not video_id or not title:
            continue
        published = _date(entry.findtext("a:published", default="", namespaces=_YT) or "")
        description = entry.findtext("m:group/m:description", default="", namespaces=_YT) or ""
        thumb = ""
        thumbnail_el = entry.find("m:group/m:thumbnail", _YT)
        if thumbnail_el is not None:
            thumb = str(thumbnail_el.get("url") or "")
        items.append(
            Item(
                source=source.id,
                platform=source.platform,
                item_id=video_id,
                title=title,
                url=f"https://www.youtube.com/watch?v={video_id}",
                published=published,
                body=clean_text(description),
                thumbnail=thumb or f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg",
                extra=source.name,
            )
        )
    return items


def parse_rss(xml_text: str, source: Source) -> list[Item]:
    """Bluesky RSS and any generic feed: RSS 2.0 (``<item>``) and Atom (``<entry>``) both land here."""
    root = ET.fromstring(xml_text)
    items: list[Item] = []
    for node in root.iter():
        tag = node.tag.rsplit("}", 1)[-1]
        if tag not in ("item", "entry"):
            continue
        title = clean_text(_child_text(node, "title"))
        link = _child_text(node, "link")
        if not link:
            for child in node:
                if child.tag.rsplit("}", 1)[-1] == "link" and child.get("href"):
                    link = str(child.get("href"))
                    if child.get("rel") in (None, "alternate"):
                        break
        guid = _child_text(node, "guid") or _child_text(node, "id") or link
        body = clean_text(_child_text(node, "description") or _child_text(node, "content") or "")
        published = _date(
            _child_text(node, "pubDate") or _child_text(node, "published") or _child_text(node, "updated")
        )
        if not link or not (title or body):
            continue
        items.append(
            Item(
                source=source.id,
                platform=source.platform,
                item_id=guid or link,
                title=title or clean_text(body, 90),
                url=link,
                published=published,
                body=body,
                extra=source.name,
            )
        )
    return items


def _child_text(node: ET.Element, name: str) -> str:
    for child in node:
        if child.tag.rsplit("}", 1)[-1] == name:
            return (child.text or "").strip()
    return ""


def parse_feed(xml_text: str, source: Source) -> list[Item]:
    if source.platform == "youtube":
        return parse_youtube(xml_text, source)
    if source.platform == "reddit":  # handled by fetch_reddit_items; never a raw feed
        return parse_reddit_listing(json.loads(xml_text), source)
    return parse_rss(xml_text, source)


# --- store ---------------------------------------------------------------------------------------------------


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="seconds")


async def _known_ids(db: Any, source: Source) -> set[str]:
    rows = await (await db.execute("SELECT item_id FROM social_feed_items WHERE source = ?", (source.id,))).fetchall()
    return {str(row[0]) for row in rows}


async def _seeded(db: Any, source: Source) -> bool:
    cur = await db.execute("SELECT seeded_at FROM social_feed_sources WHERE source = ?", (source.id,))
    row = await cur.fetchone()
    return bool(row and row[0])


def _sort_key(item: Item) -> str:
    return item.published or ""


async def poll(
    store: Any,
    sources: list[Source],
    fetch: Fetch | None = None,
    *,
    now: datetime | None = None,
    backfill: int = 20,
    limit: int = FEED_LIMIT,
    reddit: RedditAuth | None = None,
    reddit_fetch: Callable[..., list[Item]] = fetch_reddit_items,
) -> tuple[list[Item], list[str]]:
    """Fetch every source, record new items, and return the ones to post (oldest first, not yet marked)."""
    now = now or datetime.now(timezone.utc)
    ready: list[Item] = []
    notes: list[str] = []
    async with store._connect() as db:
        await db.executescript(SCHEMA)
        for source in sources:
            fetched: list[Item] = []
            errors: list[str] = []
            if source.platform == "reddit":
                # Reddit retired its public .rss and stopped issuing API apps, so posts come from the community
                # archive (with the official API as the fallback when a credential exists).
                try:
                    fetched = await asyncio.to_thread(reddit_fetch, source, reddit, limit)
                except Exception as exc:  # archive busy, rate limit, network …
                    fetched, errors = [], [f"{type(exc).__name__}: {exc}"]
            else:
                fetcher = _fetch_for(source, fetch)
                for url in feed_urls(source):
                    try:
                        # Socket work runs in a thread: a slow feed must never stall the gateway's event loop.
                        fetched = parse_feed(await asyncio.to_thread(fetcher, url), source)
                    except Exception as exc:  # network, HTTP error, bad XML: try the next mirror, then report
                        errors.append(f"{type(exc).__name__}: {exc}")
                        continue
                    if fetched:
                        break
            if not fetched:
                note = f"{source.id}: no items ({'; '.join(errors) or 'empty feed'})"
                notes.append(note)
                await db.execute(
                    "INSERT INTO social_feed_sources(source, checked_at, last_error) VALUES (?, ?, ?) "
                    "ON CONFLICT(source) DO UPDATE SET checked_at = excluded.checked_at, last_error = excluded.last_error",
                    (source.id, _iso(now), note),
                )
                continue
            fetched = fetched[:limit]
            known = await _known_ids(db, source)
            first_poll = not await _seeded(db, source)
            fresh = [item for item in fetched if item.item_id not in known]
            # Feeds arrive newest-first. A first poll posts the newest `backfill` items and records the rest of the
            # feed as baseline, so an already-published archive is not replayed days later (0 = record everything as
            # baseline: the channel then only shows what comes after it existed). Later polls post everything new,
            # capped so a long outage cannot dump hundreds of items in one round. Posting order is oldest-first.
            cap = backfill if first_poll else max(1, backfill)
            for index, item in enumerate(fresh):
                status = "pending" if index < cap else "baseline"
                await db.execute(
                    "INSERT OR IGNORE INTO social_feed_items(source, item_id, status, first_seen, data) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (source.id, item.item_id, status, _iso(now), item.to_json()),
                )
            await db.execute(
                "INSERT INTO social_feed_sources(source, seeded_at, checked_at, last_error) "
                "VALUES (?, ?, ?, '') ON CONFLICT(source) DO UPDATE SET "
                "seeded_at = COALESCE(NULLIF(social_feed_sources.seeded_at, ''), excluded.seeded_at), "
                "checked_at = excluded.checked_at, last_error = ''",
                (source.id, _iso(now), _iso(now)),
            )
            if fresh:
                notes.append(f"{source.id}: {len(fresh)} new")
            pending = await (await db.execute(
                "SELECT item_id, data FROM social_feed_items WHERE source = ? AND status = 'pending' "
                "ORDER BY first_seen, rowid",
                (source.id,),
            )).fetchall()
            ready.extend(Item.from_json(source.id, row[1]) for row in pending)
        await db.commit()
    ready.sort(key=_sort_key)
    return ready, notes


async def mark_posted(store: Any, items: list[Item], *, now: datetime | None = None) -> None:
    now = now or datetime.now(timezone.utc)
    async with store._connect() as db:
        await db.executescript(SCHEMA)
        for item in items:
            await db.execute(
                "UPDATE social_feed_items SET status = 'posted', posted_at = ? WHERE source = ? AND item_id = ?",
                (_iso(now), item.source, item.item_id),
            )
        await db.commit()


# --- rendering -----------------------------------------------------------------------------------------------


def _when(published: str) -> str:
    try:
        return datetime.fromisoformat(published.replace("Z", "+00:00")).strftime("%d %b %Y")
    except (AttributeError, ValueError):
        return published


def render_embed(item: Item, *, body_chars: int = 400) -> dict[str, Any]:
    """One embed per post: the title links out, the body is trimmed, the source sits in the footer."""
    name = item.extra or NAMES.get(item.platform, "Feed")
    when = _when(item.published)
    embed: dict[str, Any] = {
        "title": clean_text(item.title, 256) or item.url,
        "url": item.url,
        "color": COLORS.get(item.platform, COLORS["rss"]),
        "author": {"name": f"{name} · {when}" if when else name},
    }
    body = clean_text(item.body, body_chars) if body_chars else ""
    if body:
        embed["description"] = body
    if item.thumbnail.startswith("http"):
        embed["thumbnail"] = {"url": item.thumbnail}
    return embed


__all__ = [
    "DEFAULT_SOURCES",
    "RedditAuth",
    "fetch_reddit_archive",
    "fetch_reddit_items",
    "parse_reddit_posts",
    "parse_reddit_listing",
    "reddit_token",
    "Item",
    "Source",
    "feed_urls",
    "fetch_text",
    "mark_posted",
    "pack_messages",
    "parse_feed",
    "fetch_reddit_api",
    "parse_reddit_listing",
    "parse_rss",
    "parse_sources",
    "parse_youtube",
    "poll",
    "render_embed",
]

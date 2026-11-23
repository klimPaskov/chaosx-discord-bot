"""The Chaos Redux YouTube channel, chapter by chapter.

Hoops (2026-11-23): the bot linked whole videos when one chapter answered the question, and it kept sending
people to the July full tutorial after the workflow had moved on. This module does three things:

- It keeps a catalog of the channel's videos and their chapters, read from YouTube's public RSS feeds (the
  channel feed and the tutorials playlist). Chapters come from the timestamp lines in each description, so a
  new upload with chapters becomes linkable by chapter without a code change.
- It marks the videos whose workflow is outdated, so the bot does not recommend them as the way to set up.
- It finds the new zero-to-hero modding tutorial by itself once it is published, so the "coming soon" line
  turns into a link to it with no deploy. `CHAOSX_ZERO_TO_HERO_VIDEO_ID` pins it by hand if detection misses.

The catalog refreshes in a background thread when it is older than `REFRESH_SECONDS`; answers never wait on
the network. Every video ever seen is kept (the channel feed only lists the newest 15), and a bundled seed
keeps the catalog usable on a host that cannot reach YouTube.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

from .video_catalog_seed import SEED_VIDEOS

CHANNEL_ID = "UCROJFaWEj8crJSYwb_hP-wQ"
PLAYLIST_ID = "PLh6JmuEabQioc4V8IYGEsMtqiw-xemeX3"
FEED_URLS = (
    f"https://www.youtube.com/feeds/videos.xml?channel_id={CHANNEL_ID}",
    f"https://www.youtube.com/feeds/videos.xml?playlist_id={PLAYLIST_ID}",
)
REFRESH_SECONDS = 3 * 3600
FAILED_RETRY_SECONDS = 15 * 60
FETCH_TIMEOUT_SECONDS = 15

# Videos that still exist but show a workflow that has been replaced. Keyed by video id.
OUTDATED_VIDEOS: dict[str, str] = {
    "_ES5Dv3L5rs": "the older hand-built agentic workflow from July 2026; HOI4 Mod Setup and the agent tools replaced it",
    "pH_VpBs0mIk": "the first version of the AI modding walkthrough (WSL2 and VS Code setup)",
}

# Until the zero-to-hero tutorial is out, this is the up-to-date video to point beginners at.
INTERIM_START_VIDEO_ID = "qdFbLO92dQI"
_START_QUESTION_RE = re.compile(
    r"\b(?:tutorials?|guides?|walkthrough|get(?:ting)? started|start(?:ing)? (?:out|modding|a mod)|beginners?|"
    r"from scratch|set ?up|setup|install|zero to hero|learn)\b",
    re.IGNORECASE,
)

# The zero-to-hero tutorial is announced but not out yet. A matching upload after this date is it.
ZERO_TO_HERO_ANNOUNCED = "2026-11-23"
ZERO_TO_HERO_ENV = "CHAOSX_ZERO_TO_HERO_VIDEO_ID"
_TUTORIAL_WORD_RE = re.compile(r"\b(?:tutorial|guide|walkthrough|course)\b", re.IGNORECASE)
_FROM_SCRATCH_RE = re.compile(
    r"\b(?:zero to hero|from zero|from scratch|beginners?|complete|full|step[- ]by[- ]step|start to finish|"
    r"first mod|your own mod|make a mod|create a mod|build a mod)\b",
    re.IGNORECASE,
)
_MODDING_RE = re.compile(r"\b(?:hoi4|hearts of iron|mod|modding)\b", re.IGNORECASE)

_CHAPTER_RE = re.compile(r"^\s*\(?((?:\d{1,2}:)?\d{1,2}:\d{2})\)?\s*[-–—:|]?\s*(.+?)\s*$")
_NS = {
    "a": "http://www.w3.org/2005/Atom",
    "yt": "http://www.youtube.com/xml/schemas/2015",
    "m": "http://search.yahoo.com/mrss/",
}
_WORD_RE = re.compile(r"[a-z0-9]+")
_STOP = frozenset(
    "a an and are as at be but by can do does for from how i if in into is it its me my of on or so that the "
    "this to was what when where which who why with you your hoi4 mod modding video videos tutorial redux "
    "there any have has get use using show watch link does work works".split()
)


@dataclass(frozen=True)
class Chapter:
    seconds: int
    stamp: str
    title: str


@dataclass(frozen=True)
class Video:
    video_id: str
    title: str
    published: str
    description: str = ""
    chapters: tuple[Chapter, ...] = field(default_factory=tuple)

    @property
    def url(self) -> str:
        return f"https://www.youtube.com/watch?v={self.video_id}"

    def chapter_url(self, chapter: Chapter) -> str:
        return f"{self.url}&t={chapter.seconds}s"

    @property
    def outdated_reason(self) -> str:
        return OUTDATED_VIDEOS.get(self.video_id, "")


def _seconds(stamp: str) -> int:
    total = 0
    for part in stamp.split(":"):
        total = total * 60 + int(part)
    return total


def parse_chapters(description: str) -> tuple[Chapter, ...]:
    """Chapters from a description's timestamp lines. YouTube needs the list to start at 0:00, so do we."""
    chapters: list[Chapter] = []
    for line in (description or "").splitlines():
        match = _CHAPTER_RE.match(line)
        if not match:
            continue
        title = match.group(2).strip()
        if not title or title.startswith("http"):
            continue
        chapters.append(Chapter(seconds=_seconds(match.group(1)), stamp=match.group(1), title=title))
    if not chapters or chapters[0].seconds != 0:
        return ()
    ordered = [chapters[0]]
    for chapter in chapters[1:]:
        if chapter.seconds > ordered[-1].seconds:
            ordered.append(chapter)
    return tuple(ordered) if len(ordered) >= 2 else ()


def parse_feed(xml_text: str) -> list[Video]:
    root = ET.fromstring(xml_text)
    videos: list[Video] = []
    for entry in root.findall("a:entry", _NS):
        video_id = (entry.findtext("yt:videoId", default="", namespaces=_NS) or "").strip()
        title = (entry.findtext("a:title", default="", namespaces=_NS) or "").strip()
        published = (entry.findtext("a:published", default="", namespaces=_NS) or "")[:10]
        description = entry.findtext("m:group/m:description", default="", namespaces=_NS) or ""
        if video_id and title:
            videos.append(
                Video(video_id=video_id, title=title, published=published, description=description,
                      chapters=parse_chapters(description))
            )
    return videos


def _video_from_dict(raw: dict) -> Video:
    description = raw.get("description", "")
    return Video(
        video_id=raw["video_id"],
        title=raw["title"],
        published=raw.get("published", ""),
        description=description,
        chapters=parse_chapters(description),
    )


def _video_to_dict(video: Video) -> dict:
    return {"video_id": video.video_id, "title": video.title, "published": video.published,
            "description": video.description}


def _default_cache_path() -> Path:
    explicit = os.environ.get("CHAOSX_VIDEO_CATALOG_PATH", "").strip()
    if explicit:
        return Path(explicit)
    db_path = os.environ.get("CHAOSX_DB_PATH", "").strip()
    if not db_path:
        # Settings read `.env` without exporting it, so look there too; never write into the checkout itself.
        try:
            for line in Path(".env").read_text(encoding="utf-8").splitlines():
                if line.startswith("CHAOSX_DB_PATH="):
                    db_path = line.split("=", 1)[1].strip().strip("\"'")
        except OSError:
            pass
    if db_path:
        return Path(db_path).expanduser().with_name("video_catalog.json")
    return Path.home() / ".cache" / "chaosx" / "video_catalog.json"


class VideoCatalog:
    def __init__(self, cache_path: Path | None = None, *, fetch=None, seed: tuple[dict, ...] = SEED_VIDEOS):
        self._cache_path = cache_path
        self._fetch = fetch or _fetch_url
        self._lock = threading.Lock()
        self._refreshing = False
        self._videos: dict[str, Video] = {raw["video_id"]: _video_from_dict(raw) for raw in seed}
        self._fetched_at = 0.0
        self._last_attempt = 0.0
        self._load_cache()

    @property
    def cache_path(self) -> Path:
        return self._cache_path or _default_cache_path()

    def _load_cache(self) -> None:
        try:
            data = json.loads(self.cache_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        for raw in data.get("videos", []):
            try:
                video = _video_from_dict(raw)
            except (KeyError, TypeError):
                continue
            self._videos[video.video_id] = video
        self._fetched_at = float(data.get("fetched_at", 0.0) or 0.0)

    def _save_cache(self) -> None:
        payload = {"fetched_at": self._fetched_at, "videos": [_video_to_dict(v) for v in self._videos.values()]}
        try:
            path = self.cache_path
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(path.suffix + ".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(path)
        except OSError as exc:
            print(f"[video-catalog] could not write cache: {exc}", flush=True)

    def refresh(self) -> int:
        """Fetch the feeds now. Returns the number of videos read; keeps the old catalog on failure."""
        self._last_attempt = time.time()
        fresh: dict[str, Video] = {}
        for url in FEED_URLS:
            try:
                for video in parse_feed(self._fetch(url)):
                    fresh[video.video_id] = video
            except Exception as exc:  # network, XML, anything: the catalog stays as it was
                print(f"[video-catalog] feed failed {url}: {exc}", flush=True)
        if not fresh:
            return 0
        with self._lock:
            before = self.zero_to_hero()
            self._videos.update(fresh)
            self._fetched_at = time.time()
            after = self.zero_to_hero()
        self._save_cache()
        if after and (not before or before.video_id != after.video_id):
            print(f"[video-catalog] zero-to-hero tutorial detected: {after.video_id} {after.title!r}", flush=True)
        return len(fresh)

    def refresh_if_stale(self, *, background: bool = True) -> None:
        now = time.time()
        if now - self._fetched_at < REFRESH_SECONDS or now - self._last_attempt < FAILED_RETRY_SECONDS:
            return
        with self._lock:
            if self._refreshing:
                return
            self._refreshing = True
            self._last_attempt = now

        def _run() -> None:
            try:
                self.refresh()
            finally:
                self._refreshing = False

        if background:
            threading.Thread(target=_run, name="video-catalog-refresh", daemon=True).start()
        else:
            _run()

    def videos(self) -> list[Video]:
        return sorted(self._videos.values(), key=lambda v: v.published, reverse=True)

    def get(self, video_id: str) -> Video | None:
        return self._videos.get(video_id)

    def known_ids(self) -> set[str]:
        return set(self._videos)

    def zero_to_hero(self) -> Video | None:
        pinned = os.environ.get(ZERO_TO_HERO_ENV, "").strip()
        if pinned:
            return self._videos.get(pinned) or Video(video_id=pinned, title="HOI4 modding from zero to hero",
                                                    published=ZERO_TO_HERO_ANNOUNCED)
        for video in self.videos():
            if video.published < ZERO_TO_HERO_ANNOUNCED or video.video_id in OUTDATED_VIDEOS:
                continue
            text = video.title
            if (_TUTORIAL_WORD_RE.search(text) or "zero to hero" in text.casefold()) and _FROM_SCRATCH_RE.search(text) \
                    and _MODDING_RE.search(text):
                return video
        return None


def _fetch_url(url: str) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": "ChaosX/1.0 (+https://discord.gg/rAXesGcT2t)"})
    with urllib.request.urlopen(request, timeout=FETCH_TIMEOUT_SECONDS) as response:
        return response.read().decode("utf-8", errors="replace")


_catalog: VideoCatalog | None = None
_catalog_lock = threading.Lock()


def catalog() -> VideoCatalog:
    global _catalog
    with _catalog_lock:
        if _catalog is None:
            _catalog = VideoCatalog()
        return _catalog


def set_catalog(value: VideoCatalog | None) -> None:
    """Test helper."""
    global _catalog
    with _catalog_lock:
        _catalog = value


_YT_ID_RE = re.compile(r"(?:youtube\.com/watch\?(?:[^\s#]*&)?v=|youtu\.be/|youtube\.com/shorts/)([A-Za-z0-9_-]{11})")


def video_id_from_url(url: str) -> str:
    match = _YT_ID_RE.search(url or "")
    return match.group(1) if match else ""


def is_channel_video_url(url: str) -> bool:
    video_id = video_id_from_url(url)
    return bool(video_id) and video_id in catalog().known_ids()


def _stem(word: str) -> str:
    return word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith("ss") else word


def _tokens(text: str) -> set[str]:
    return {_stem(w) for w in _WORD_RE.findall((text or "").casefold()) if len(w) > 1 and w not in _STOP}


def _relevance(video: Video, question_tokens: set[str]) -> float:
    if not question_tokens:
        return 0.0
    title = _tokens(video.title)
    chapters = set().union(*(_tokens(c.title) for c in video.chapters)) if video.chapters else set()
    body = _tokens(video.description[:1500])
    return 3 * len(question_tokens & title) + 2 * len(question_tokens & chapters) + 0.5 * len(question_tokens & body)


def zero_to_hero_status() -> str:
    video = catalog().zero_to_hero()
    if video:
        return (
            f"The current full HOI4 modding tutorial is \"{video.title}\" — {video.url}. It goes from zero to hero: "
            "installing HOI4 Mod Setup, setting a mod up step by step, and actually building a mod with Hoops "
            "McCann's tools. Recommend it (or its matching chapter) whenever someone wants the full modding "
            "tutorial, and never recommend the outdated videos for setup."
        )
    return (
        "A new zero-to-hero HOI4 modding tutorial is coming soon: it installs HOI4 Mod Setup, sets a mod up step "
        "by step, and shows how to actually create a mod with Hoops McCann's tools. When someone asks for the full "
        "modding tutorial or how to start modding with AI, say the old full tutorial is outdated and the new one "
        "is coming soon, and meanwhile point to the matching chapter of an up-to-date video (for example the HOI4 "
        "Mod Setup video). There is no link for the new tutorial yet; never make one up."
    )


def videos_block(question: str = "", *, max_detailed: int = 3) -> str:
    """Prompt block: every channel video, plus chapter links for the ones closest to the question."""
    cat = catalog()
    cat.refresh_if_stale()
    videos = cat.videos()
    if not videos:
        return ""
    question_tokens = _tokens(question)
    ranked = sorted(
        (v for v in videos if v.chapters),
        key=lambda v: (_relevance(v, question_tokens) * (0.5 if v.outdated_reason else 1.0), v.published),
        reverse=True,
    )
    detailed = [v.video_id for v in ranked if _relevance(v, question_tokens) >= 2][:max_detailed]
    # Outdated videos get chapter links only when nothing current matched.
    if any(not cat.get(i).outdated_reason for i in detailed):
        detailed = [i for i in detailed if not cat.get(i).outdated_reason]
    if _START_QUESTION_RE.search(question or ""):
        start = cat.zero_to_hero() or cat.get(INTERIM_START_VIDEO_ID)
        if start and start.chapters and start.video_id not in detailed:
            detailed = [start.video_id, *detailed][:max_detailed]
    lines = []
    for video in videos:
        note = f"; OUTDATED: {video.outdated_reason}" if video.outdated_reason else ""
        lines.append(f"- {video.title} ({video.published}{note}) — {video.url}")
        if video.video_id in detailed:
            for chapter in video.chapters:
                lines.append(f"  - {chapter.stamp} {chapter.title} — {video.chapter_url(chapter)}")
    return (
        "\nChaos Redux YouTube videos (these URLs are official too). When a video answers the member, link the "
        "chapter that covers their question using its timestamped link below, not the whole video; give the whole "
        "video only when they ask for the full video or an overview of it. Chapter links are listed for the "
        "videos closest to this question; for any other video, link it whole only if it is clearly the answer. "
        "Videos marked OUTDATED show a replaced workflow: never present them as the way to set things up.\n"
        + zero_to_hero_status() + "\n" + "\n".join(lines) + "\n"
    )

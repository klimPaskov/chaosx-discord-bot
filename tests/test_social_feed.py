"""📡┃social-posts: Hoops' posts from every platform, deduplicated and archived in one channel (Hoops, 2026-12-08)."""

import asyncio
from pathlib import Path

from chaosx_bot import social_feed
from chaosx_bot.config import Settings
from chaosx_bot.storage import Store

YT = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:yt="http://www.youtube.com/xml/schemas/2015"
      xmlns:media="http://search.yahoo.com/mrss/">
  <entry>
    <id>yt:video:new</id><yt:videoId>new</yt:videoId>
    <title>Newest video</title><published>2026-12-07T10:00:00+00:00</published>
    <media:group>
      <media:thumbnail url="https://i.ytimg.com/vi/new/hqdefault.jpg"/>
      <media:description>First line of the description.
- a chapter line</media:description>
    </media:group>
  </entry>
  <entry>
    <id>yt:video:old</id><yt:videoId>old</yt:videoId>
    <title>Older video</title><published>2026-11-01T10:00:00+00:00</published>
    <media:group><media:description>older</media:description></media:group>
  </entry>
</feed>"""

REDDIT = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry>
    <id>t3_aaa</id><title>My HOI4 post</title>
    <link href="https://www.reddit.com/r/hoi4/comments/aaa/my_hoi4_post/"/>
    <updated>2026-12-01T10:00:00+00:00</updated>
    <content type="html">&lt;p&gt;Body &amp;amp; more&lt;/p&gt;</content>
  </entry>
  <entry>
    <id>t1_bbb</id><title>a comment</title>
    <link href="https://www.reddit.com/r/hoi4/comments/aaa/my_hoi4_post/bbb/"/>
    <updated>2026-12-01T11:00:00+00:00</updated>
    <content type="html">reply</content>
  </entry>
</feed>"""

BLUESKY = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><item>
  <title>Hello modding</title><link>https://bsky.app/profile/x/post/1</link>
  <guid>at://did:plc:x/app.bsky.feed.post/1</guid>
  <pubDate>Mon, 01 Dec 2026 12:00:00 GMT</pubDate>
  <description>&lt;p&gt;hi there&lt;/p&gt;</description>
</item></channel></rss>"""


def _yt_feed(*ids: str) -> str:
    """A channel feed, newest first, exactly as YouTube sends it."""
    entries = "".join(
        f'<entry><id>yt:video:{video_id}</id><yt:videoId>{video_id}</yt:videoId>'
        f"<title>Video {video_id}</title>"
        f"<published>2026-11-{20 - index:02d}T10:00:00+00:00</published></entry>"
        for index, video_id in enumerate(ids)
    )
    return (
        '<feed xmlns="http://www.w3.org/2005/Atom" xmlns:yt="http://www.youtube.com/xml/schemas/2015" '
        'xmlns:media="http://search.yahoo.com/mrss/">' + entries + "</feed>"
    )


def test_sources_are_config_driven_and_default_to_the_chaos_redux_channel():
    sources = social_feed.parse_sources(Settings().social_feed_sources)
    assert [(s.platform, s.key, s.name) for s in sources] == [
        ("youtube", "UCROJFaWEj8crJSYwb_hP-wQ", "YouTube"),
        ("reddit", "KlimPaskov", "Reddit"),
    ]
    assert social_feed.feed_urls(sources[0])[0].endswith("channel_id=UCROJFaWEj8crJSYwb_hP-wQ")
    assert social_feed.feed_urls(sources[1]) == []  # Reddit has no feed URL any more

    parsed = social_feed.parse_sources(
        " youtube:UC1=YouTube , reddit:Hoops=Reddit,bluesky:hoops.bsky.social,"
        "rss:https://example.com/feed.xml?x=1=Blog,unknown:thing,youtube:UC1"
    )
    assert [(s.platform, s.key, s.label) for s in parsed] == [
        ("youtube", "UC1", "YouTube"),
        ("reddit", "Hoops", "Reddit"),
        ("bluesky", "hoops.bsky.social", ""),
        ("rss", "https://example.com/feed.xml?x=1", "Blog"),
    ]
    assert social_feed.parse_sources("") == []


def test_each_platform_parses():
    youtube = social_feed.parse_youtube(YT, social_feed.Source("youtube", "UC1", "YouTube"))
    assert [i.item_id for i in youtube] == ["new", "old"]
    assert youtube[0].url == "https://www.youtube.com/watch?v=new"
    assert youtube[0].thumbnail.endswith("/vi/new/hqdefault.jpg")
    assert youtube[0].published.startswith("2026-12-07")
    assert "chapter line" in youtube[0].body

    bluesky = social_feed.parse_rss(BLUESKY, social_feed.Source("bluesky", "x", "Bluesky"))
    assert [(i.item_id, i.title, i.published.startswith("2026-12-01")) for i in bluesky] == [
        ("at://did:plc:x/app.bsky.feed.post/1", "Hello modding", True)
    ]


REDDIT_LISTING = {
    "data": {
        "children": [
            {
                "kind": "t3",
                "data": {
                    "id": "abc123",
                    "title": "I made a HOI4 focus tree with an AI agent",
                    "permalink": "/r/hoi4/comments/abc123/i_made_a_hoi4_focus_tree/",
                    "created_utc": 1796000000,
                    "selftext": "Here is how it went.",
                    "subreddit_name_prefixed": "r/hoi4",
                    "thumbnail": "https://b.thumbs.redditmedia.com/x.jpg",
                },
            },
            {
                "kind": "t3",
                "data": {
                    "id": "def456",
                    "title": "Video devlog",
                    "permalink": "/r/hoi4/comments/def456/video_devlog/",
                    "created_utc": 1796000600,
                    "selftext": "",
                    "url_overridden_by_dest": "https://www.youtube.com/watch?v=x",
                    "subreddit_name_prefixed": "r/hoi4",
                    "thumbnail": "self",
                },
            },
            {"kind": "t1", "data": {"id": "zzz", "body": "a comment"}},
            {"kind": "more", "data": {"count": 3}},
        ]
    }
}


def test_reddit_posts_parse_from_archive_rows_too():
    rows = [REDDIT_LISTING["data"]["children"][0]["data"]]
    items = social_feed.parse_reddit_posts(rows, social_feed.Source("reddit", "KlimPaskov", "Reddit"))
    assert [i.item_id for i in items] == ["abc123"]
    assert items[0].url.startswith("https://www.reddit.com/r/hoi4/comments/abc123/")


def test_reddit_listing_keeps_posts_only_and_reads_dates_and_links():
    items = social_feed.parse_reddit_listing(REDDIT_LISTING, social_feed.Source("reddit", "KlimPaskov", "Reddit"))
    assert [i.item_id for i in items] == ["abc123", "def456"]
    first, second = items
    assert first.url == "https://www.reddit.com/r/hoi4/comments/abc123/i_made_a_hoi4_focus_tree/"
    assert first.body == "Here is how it went."
    assert first.extra == "r/hoi4" and first.thumbnail.startswith("https://")
    assert first.published.startswith("2025-11-30") or first.published.startswith("2026")
    assert second.body == "https://www.youtube.com/watch?v=x"  # a link post shows its destination
    assert second.thumbnail == ""  # "self"/"default" thumbnails are not images


def test_first_poll_archives_the_newest_items_then_each_item_posts_exactly_once(tmp_path: Path):
    store = Store(tmp_path / "db.sqlite")
    source = social_feed.Source("youtube", "UC1", "YouTube")
    feed = {"body": _yt_feed("a", "b", "c", "d", "e")}  # five videos, newest first

    def fetch(url: str, headers: dict) -> str:
        return feed["body"]

    async def run():
        await store.init()
        # backfill 2 of the 5: the newest two, posted oldest-first; the rest recorded as baseline
        ready, notes = await social_feed.poll(store, [source], fetch, backfill=2)
        assert [i.item_id for i in ready] == ["b", "a"]
        assert notes == ["youtube:UC1: 5 new"]
        await social_feed.mark_posted(store, ready)

        again, _ = await social_feed.poll(store, [source], fetch, backfill=2)
        assert again == []  # the older three are history, not a backlog to replay

        feed["body"] = _yt_feed("fresh", "a", "b", "c", "d", "e")
        new, _ = await social_feed.poll(store, [source], fetch, backfill=2)
        assert [i.item_id for i in new] == ["fresh"]
        await social_feed.mark_posted(store, new)
        after, _ = await social_feed.poll(store, [source], fetch, backfill=2)
        assert after == []

    asyncio.run(run())


def test_reddit_source_reads_the_archive_and_reports_a_dead_archive(tmp_path: Path):
    store = Store(tmp_path / "db.sqlite")
    reddit = social_feed.Source("reddit", "KlimPaskov", "Reddit")

    def fake_archive(source, auth, limit):
        assert source.key == "KlimPaskov"
        return social_feed.parse_reddit_posts([child["data"] for child in REDDIT_LISTING["data"]["children"][:2]], source)

    async def run():
        await store.init()
        ready, notes = await social_feed.poll(
            store, [reddit], None, backfill=5, reddit=None, reddit_fetch=fake_archive
        )
        assert [i.item_id for i in ready] == ["abc123", "def456"]
        assert not any("CHAOSX" in n for n in notes)  # the archive needs no credential

        def dead(source, auth, limit):
            raise RuntimeError("HTTP Error 422: Unprocessable Entity")

        dead_items, dead_notes = await social_feed.poll(
            store, [reddit], None, backfill=5, reddit=None, reddit_fetch=dead
        )
        assert dead_items == [] and any("422" in n for n in dead_notes)

        # a broken Reddit source does not stop the others in the same round
        ready2, _ = await social_feed.poll(
            store, [reddit, social_feed.Source("bluesky", "x", "Bluesky")], lambda url, headers: BLUESKY,
            backfill=0, reddit=None, reddit_fetch=dead,
        )
        assert all(i.platform != "reddit" for i in ready2)

    asyncio.run(run())


def test_reddit_items_prefer_the_archive_then_fall_back_to_the_api(monkeypatch):
    source = social_feed.Source("reddit", "KlimPaskov", "Reddit")
    calls: list[str] = []

    def archive(source, limit):
        calls.append("archive")
        raise RuntimeError("archive is down")

    def api(source, auth, limit):
        calls.append("api")
        return social_feed.parse_reddit_listing(REDDIT_LISTING, source)

    monkeypatch.setattr(social_feed, "fetch_reddit_archive", archive)
    monkeypatch.setattr(social_feed, "fetch_reddit_api", api)
    # no credential: the archive failure is the answer
    import pytest

    with pytest.raises(RuntimeError):
        social_feed.fetch_reddit_items(source, social_feed.RedditAuth("", ""))
    assert calls == ["archive"]
    # with a credential the official API takes over
    items = social_feed.fetch_reddit_items(source, social_feed.RedditAuth("id", "secret"))
    assert calls == ["archive", "archive", "api"]
    assert [i.item_id for i in items] == ["abc123", "def456"]


def test_backfill_zero_only_records_the_existing_archive(tmp_path: Path):
    store = Store(tmp_path / "db.sqlite")
    source = social_feed.Source("youtube", "UC1", "YouTube")

    def fetch(url: str, headers: dict) -> str:
        return _yt_feed("a", "b", "c")

    async def run():
        await store.init()
        ready, _ = await social_feed.poll(store, [source], fetch, backfill=0)
        assert ready == []
        again, _ = await social_feed.poll(store, [source], fetch, backfill=0)
        assert again == []  # nothing replayed later either

    asyncio.run(run())


def test_a_failing_source_never_stops_the_others(tmp_path: Path):
    store = Store(tmp_path / "db.sqlite")
    good = social_feed.Source("bluesky", "works", "Bluesky")
    bad = social_feed.Source("bluesky", "broken", "Bluesky")

    def fetch(url: str, headers: dict) -> str:
        if "broken" in url:
            raise RuntimeError("HTTP Error 502: Bad Gateway")
        return BLUESKY

    async def run():
        await store.init()
        ready, notes = await social_feed.poll(store, [bad, good], fetch, backfill=5)
        assert [i.platform for i in ready] == ["bluesky"]
        assert any(n.startswith("bluesky:broken: no items") and "502" in n for n in notes)
        failed, notes2 = await social_feed.poll(store, [bad], fetch, backfill=5)
        assert failed == [] and notes2  # a dead source posts nothing and is retried next round

    asyncio.run(run())


def test_embed_links_the_post_and_trims_the_body():
    item = social_feed.Item(
        source="youtube:UC1",
        platform="youtube",
        item_id="new",
        title="Newest video",
        url="https://www.youtube.com/watch?v=new",
        published="2026-12-07T10:00:00+00:00",
        body="x" * 900,
        thumbnail="https://i.ytimg.com/vi/new/hqdefault.jpg",
        extra="YouTube",
    )
    embed = social_feed.render_embed(item, body_chars=50)
    assert embed["title"] == "Newest video"
    assert embed["url"] == "https://www.youtube.com/watch?v=new"
    assert embed["author"]["name"] == "YouTube · 07 Dec 2026"
    assert len(embed["description"]) == 50 and embed["description"].endswith("…")
    assert embed["thumbnail"]["url"].endswith("hqdefault.jpg")
    assert embed["color"] == social_feed.COLORS["youtube"]
    # a post with no body still renders, and no thumbnail key is invented
    bare = social_feed.render_embed(social_feed.Item("reddit:u", "reddit", "1", "t", "https://r/1"))
    assert "description" not in bare and "thumbnail" not in bare
    assert bare["color"] == social_feed.COLORS["reddit"]


def test_the_channel_and_the_feed_are_wired_in_settings_and_server_map():
    from chaosx_bot import server_map

    settings = Settings()
    assert settings.social_feed_enabled is True
    assert settings.social_feed_channel_id == 1579787077665427506
    assert settings.social_feed_poll_seconds >= 300
    channel = server_map.BY_ID[1579787077665427506]
    assert channel.name == "📡┃social-posts"
    information = server_map.GUIDE_SECTIONS[1].channels
    assert information.index(channel) == information.index(server_map.COMMITS) + 1  # right below #git-commits
    assert "hide it in Channels & Roles" in channel.purpose  # visible by default, opt-out by role
    assert server_map.SOCIAL_POSTS_ROLE_ID == 1579788037733355601

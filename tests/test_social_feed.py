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
        ("youtube", "UCROJFaWEj8crJSYwb_hP-wQ", "YouTube")
    ]
    assert social_feed.feed_urls(sources[0])[0].endswith("channel_id=UCROJFaWEj8crJSYwb_hP-wQ")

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


def test_each_platform_parses_and_reddit_comments_are_dropped():
    youtube = social_feed.parse_youtube(YT, social_feed.Source("youtube", "UC1", "YouTube"))
    assert [i.item_id for i in youtube] == ["new", "old"]
    assert youtube[0].url == "https://www.youtube.com/watch?v=new"
    assert youtube[0].thumbnail.endswith("/vi/new/hqdefault.jpg")
    assert youtube[0].published.startswith("2026-12-07")
    assert "chapter line" in youtube[0].body

    reddit = social_feed.parse_reddit(REDDIT, social_feed.Source("reddit", "someone", "Reddit"))
    assert [(i.item_id, i.title, i.extra) for i in reddit] == [("aaa", "My HOI4 post", "r/hoi4")]
    assert reddit[0].body == "Body & more"

    bluesky = social_feed.parse_rss(BLUESKY, social_feed.Source("bluesky", "x", "Bluesky"))
    assert [(i.item_id, i.title, i.published.startswith("2026-12-01")) for i in bluesky] == [
        ("at://did:plc:x/app.bsky.feed.post/1", "Hello modding", True)
    ]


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
    good = social_feed.Source("bluesky", "x", "Bluesky")
    bad = social_feed.Source("reddit", "nobody", "Reddit")

    def fetch(url: str, headers: dict) -> str:
        if "reddit" in url:
            raise RuntimeError("HTTP Error 429: Too Many Requests")
        return BLUESKY

    async def run():
        await store.init()
        ready, notes = await social_feed.poll(store, [bad, good], fetch, backfill=5)
        assert [i.platform for i in ready] == ["bluesky"]
        assert any(n.startswith("reddit:nobody: no items") and "429" in n for n in notes)
        failed, _ = await social_feed.poll(store, [bad], fetch, backfill=5)
        assert failed == []  # a dead source posts nothing and is retried next round, not crash-looping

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

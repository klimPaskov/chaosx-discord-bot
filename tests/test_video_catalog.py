"""Channel videos: chapter links, outdated tutorials, and the zero-to-hero tutorial found on its own."""

import time

import pytest

from chaosx_bot import video_catalog as vc
from chaosx_bot.hermes_bridge import build_public_prompt
from chaosx_bot.link_policy import apply_link_policy, forget_links, is_official_url
from chaosx_bot.resources import help_resources_section


@pytest.fixture(autouse=True)
def _reset_catalog():
    yield
    vc.set_catalog(None)


FEED = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns:yt="http://www.youtube.com/xml/schemas/2015" xmlns:media="http://search.yahoo.com/mrss/"
      xmlns="http://www.w3.org/2005/Atom">
 <entry>
  <yt:videoId>ZtHzTH12345</yt:videoId>
  <title>HOI4 Modding From Zero to Hero: Complete Tutorial</title>
  <published>2026-12-01T10:00:00+00:00</published>
  <media:group><media:description>Install HOI4 Mod Setup and build a mod.

0:00 Intro
1:05 Install HOI4 Mod Setup
4:30 Your first focus tree
</media:description></media:group>
 </entry>
</feed>"""


def _offline_catalog(tmp_path, fetch=None):
    cat = vc.VideoCatalog(cache_path=tmp_path / "videos.json", fetch=fetch or (lambda url: (_ for _ in ()).throw(OSError("offline"))))
    cat._fetched_at = time.time()
    vc.set_catalog(cat)
    return cat


def test_chapters_parse_into_timestamped_links():
    chapters = vc.parse_chapters("text\n0:00 Intro\n1:28 Pricing\n1:02:03 Long part\nhttps://x 2:00\n")
    assert [(c.seconds, c.title) for c in chapters] == [(0, "Intro"), (88, "Pricing"), (3723, "Long part")]
    assert vc.parse_chapters("1:00 starts late\n2:00 more") == ()


def test_prompt_links_the_matching_chapter_and_marks_old_tutorial(tmp_path, monkeypatch):
    monkeypatch.delenv(vc.ZERO_TO_HERO_ENV, raising=False)
    _offline_catalog(tmp_path)
    block = vc.videos_block("how do I set up super events with HOI4 Mod Setup?")
    assert "https://www.youtube.com/watch?v=qdFbLO92dQI&t=228s" in block  # 3:48 Super events
    assert "OUTDATED" in block and "_ES5Dv3L5rs" in block
    assert "coming soon" in block
    assert "not the whole video" in block


def test_beginner_question_gets_up_to_date_chapters_before_release(tmp_path, monkeypatch):
    monkeypatch.delenv(vc.ZERO_TO_HERO_ENV, raising=False)
    _offline_catalog(tmp_path)
    block = vc.videos_block("is there a full tutorial to start modding with AI?")
    assert "watch?v=qdFbLO92dQI&t=12s" in block
    assert "_ES5Dv3L5rs&t=" not in block


def test_zero_to_hero_is_detected_from_the_feed(tmp_path, monkeypatch):
    monkeypatch.delenv(vc.ZERO_TO_HERO_ENV, raising=False)
    cat = _offline_catalog(tmp_path, fetch=lambda url: FEED)
    assert cat.zero_to_hero() is None
    assert "coming soon" in help_resources_section()
    assert cat.refresh() == 1
    found = cat.zero_to_hero()
    assert found and found.video_id == "ZtHzTH12345"
    assert "https://www.youtube.com/watch?v=ZtHzTH12345" in help_resources_section()
    block = vc.videos_block("where is the full tutorial?")
    assert "coming soon" not in block
    assert "ZtHzTH12345&t=65s" in block
    # A fresh process reads it back from the cache file.
    again = vc.VideoCatalog(cache_path=tmp_path / "videos.json", fetch=lambda url: "")
    assert again.zero_to_hero().video_id == "ZtHzTH12345"


def test_zero_to_hero_can_be_pinned(tmp_path, monkeypatch):
    _offline_catalog(tmp_path)
    monkeypatch.setenv(vc.ZERO_TO_HERO_ENV, "qdFbLO92dQI")
    assert vc.catalog().zero_to_hero().video_id == "qdFbLO92dQI"


def test_failed_fetch_keeps_catalog(tmp_path):
    cat = _offline_catalog(tmp_path)
    count = len(cat.videos())
    assert cat.refresh() == 0
    assert len(cat.videos()) == count >= 10


def test_help_no_longer_links_the_outdated_tutorial(tmp_path, monkeypatch):
    monkeypatch.delenv(vc.ZERO_TO_HERO_ENV, raising=False)
    _offline_catalog(tmp_path)
    assert "_ES5Dv3L5rs" not in help_resources_section()


def test_chapter_links_count_as_official_and_are_kept_when_asked(tmp_path):
    _offline_catalog(tmp_path)
    forget_links()
    url = "https://www.youtube.com/watch?v=qdFbLO92dQI&t=228s"
    assert is_official_url(url)
    assert not is_official_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ")
    answer = f"Super events are covered here: {url}"
    assert url in apply_link_policy(answer, question="is there a video on super events?", record=False)


def test_public_prompt_carries_question_specific_chapters(tmp_path, monkeypatch):
    monkeypatch.delenv(vc.ZERO_TO_HERO_ENV, raising=False)
    _offline_catalog(tmp_path)
    prompt = build_public_prompt(
        user_request="how do I become a tester?", guild_name="Chaos Redux", channel_name="general",
        reference_context="",
    )
    assert "watch?v=feD3BDelD_U&t=" in prompt


def test_markdown_repair_leaves_video_links_whole():
    from chaosx_bot.formatting import repair_discord_markdown

    text = "Tester setup: https://www.youtube.com/watch?v=feD3BDelD_U and see hoi4_portrait_source.json"
    out = repair_discord_markdown(text)
    assert "https://www.youtube.com/watch?v=feD3BDelD_U" in out
    assert "`hoi4_portrait_source.json`" in out

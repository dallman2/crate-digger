"""Tests for `crate soundcloud` helpers (no network)."""

import pytest

from crate_digger.commands import soundcloud as sc


@pytest.mark.parametrize("url,ok", [
    ("https://soundcloud.com/a/b", True),
    ("soundcloud.com/a/sets/x", True),
    ("https://on.soundcloud.com/AbCd", True),
    ("https://m.soundcloud.com/a/b", True),
    ("https://evilsoundcloud.com/a", False),
    ("https://example.com/?u=soundcloud.com", False),
    ("https://music.youtube.com/playlist?list=PL1", False),
])
def test_is_soundcloud_url(url, ok):
    assert sc.is_soundcloud_url(url) is ok


def test_parse_listing_set():
    info = {"_type": "playlist", "title": "My Album", "entries": [
        {"id": 11, "url": "https://soundcloud.com/a/one"},
        None,
        {"id": 22, "url": "https://soundcloud.com/a/two"},
    ]}
    title, is_set, tracks = sc.parse_listing(info)
    assert (title, is_set) == ("My Album", True)
    assert tracks == [(1, "11", "https://soundcloud.com/a/one"),
                      (2, "22", "https://soundcloud.com/a/two")]


def test_parse_listing_single_track():
    info = {"id": 99, "title": "Solo", "webpage_url": "https://soundcloud.com/a/solo"}
    assert sc.parse_listing(info) == ("Solo", False, [(1, "99", "https://soundcloud.com/a/solo")])


def test_rejects_non_soundcloud(capsys):
    class A:
        url = "https://vimeo.com/1"

    assert sc.run(A()) == 1
    assert "not a SoundCloud URL" in capsys.readouterr().err

"""Tests for URL provider detection and yt-dlp command construction."""

from pathlib import Path

import pytest

from crate_digger.downloader import (
    UnsupportedURLError,
    build_command,
    detect_provider,
    download_urls,
)


@pytest.mark.parametrize(
    "url,name",
    [
        ("https://www.youtube.com/watch?v=abc", "YouTube"),
        ("https://youtu.be/abc", "YouTube"),
        ("https://m.youtube.com/playlist?list=PL1", "YouTube"),
        ("https://music.youtube.com/watch?v=abc", "YouTube Music"),
        ("https://soundcloud.com/artist/track", "SoundCloud"),
        ("https://m.soundcloud.com/artist/sets/album", "SoundCloud"),
        ("https://on.soundcloud.com/AbCd", "SoundCloud"),
        ("soundcloud.com/artist/track", "SoundCloud"),
    ],
)
def test_detect_provider(url, name):
    assert detect_provider(url).name == name


@pytest.mark.parametrize(
    "url",
    [
        "https://vimeo.com/123",
        "https://evilsoundcloud.com/x",
        "https://example.com/?u=soundcloud.com",
        "https://notyoutube.com/watch?v=1",
    ],
)
def test_detect_provider_rejects(url):
    with pytest.raises(UnsupportedURLError):
        detect_provider(url)


def test_build_command_adds_scheme_and_output(tmp_path: Path):
    cmd = build_command("soundcloud.com/a/b", tmp_path)
    assert cmd[-1] == "https://soundcloud.com/a/b"
    assert "--extract-audio" in cmd
    assert str(tmp_path / "%(title)s [%(id)s].%(ext)s") in cmd


def test_download_validates_before_downloading(tmp_path: Path):
    with pytest.raises(UnsupportedURLError):
        download_urls(["https://soundcloud.com/a/b", "https://vimeo.com/1"], tmp_path / "out")
    assert not (tmp_path / "out").exists()

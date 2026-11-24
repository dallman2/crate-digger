"""Download audio from streaming-site URLs (YouTube, YouTube Music, SoundCloud) via yt-dlp."""

import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

# Audio format files are converted to; must be in scanner.AUDIO_EXTENSIONS and taggable.
DOWNLOAD_AUDIO_FORMAT = "mp3"


@dataclass(frozen=True)
class Provider:
    """A supported streaming site."""

    name: str
    # Host suffixes (matched on a dot boundary), e.g. "youtube.com" matches "www.youtube.com"
    hosts: tuple[str, ...]


PROVIDERS: tuple[Provider, ...] = (
    # music.youtube.com must come before youtube.com so it is reported distinctly
    Provider("YouTube Music", ("music.youtube.com",)),
    Provider("YouTube", ("youtube.com", "youtu.be", "youtube-nocookie.com")),
    # on.soundcloud.com / soundcloud.app.goo.gl are the share-link shorteners
    Provider("SoundCloud", ("soundcloud.com", "snd.sc", "soundcloud.app.goo.gl")),
)

_SCHEME_RE = re.compile(r"^[a-z][a-z0-9+.-]*://", re.IGNORECASE)


class UnsupportedURLError(ValueError):
    """Raised when a URL is not from a supported site."""


class DownloadError(RuntimeError):
    """Raised when yt-dlp fails."""


def detect_provider(url: str) -> Provider:
    """Return the provider for a URL, or raise UnsupportedURLError."""
    url = url.strip()
    if not _SCHEME_RE.match(url):
        url = "https://" + url
    host = (urlparse(url).hostname or "").lower()
    for provider in PROVIDERS:
        for suffix in provider.hosts:
            if host == suffix or host.endswith("." + suffix):
                return provider
    supported = ", ".join(p.name for p in PROVIDERS)
    raise UnsupportedURLError(f"Unsupported URL (supported sites: {supported}): {url}")


def normalize_url(url: str) -> str:
    """Add a scheme if missing so yt-dlp accepts bare 'soundcloud.com/...' links."""
    url = url.strip()
    return url if _SCHEME_RE.match(url) else "https://" + url


def build_command(url: str, output_dir: Path) -> list[str]:
    """Build the yt-dlp command line for a single URL (track, playlist or set)."""
    return [
        sys.executable,
        "-m",
        "yt_dlp",
        "--format",
        "bestaudio/best",
        "--extract-audio",
        "--audio-format",
        DOWNLOAD_AUDIO_FORMAT,
        "--audio-quality",
        "0",
        "--no-overwrites",
        "--ignore-errors",
        "--output",
        str(output_dir / "%(title)s [%(id)s].%(ext)s"),
        normalize_url(url),
    ]


def check_downloader() -> bool:
    """True if yt-dlp (python module) and ffmpeg are both available."""
    try:
        import yt_dlp  # noqa: F401
    except ImportError:
        return False
    return shutil.which("ffmpeg") is not None


def download_urls(urls: list[str], output_dir: Path, quiet: bool = False) -> list[Path]:
    """Download audio for each URL into output_dir; return newly created audio files.

    Raises UnsupportedURLError before downloading anything if any URL is unsupported.
    """
    for url in urls:
        detect_provider(url)  # validate all up front

    output_dir.mkdir(parents=True, exist_ok=True)
    before = {p for p in output_dir.glob(f"*.{DOWNLOAD_AUDIO_FORMAT}")}

    for url in urls:
        cmd = build_command(url, output_dir)
        if quiet:
            cmd.insert(3, "--quiet")
        result = subprocess.run(cmd)
        if result.returncode != 0:
            raise DownloadError(f"yt-dlp failed (exit {result.returncode}) for {url}")

    after = {p for p in output_dir.glob(f"*.{DOWNLOAD_AUDIO_FORMAT}")}
    return sorted(after - before)

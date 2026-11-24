"""`crate soundcloud`: download a SoundCloud track, set or artist page as tagged audio.

Lists the entries with yt-dlp first (so sets get real track numbers and an album name), then
fetches everything in ONE yt-dlp run. Audio is kept in SoundCloud's own format (no re-encode):
usually 128 kbps MP3/AAC, 256 kbps AAC for Go+ accounts when logged in via --browser.
Re-running only fetches tracks not yet downloaded (tracked in <folder>/.archive.txt).
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from urllib.parse import urlparse

NAME = "soundcloud"
HELP = "Download a SoundCloud track or set as tagged audio files"
DESCRIPTION = __doc__
EPILOG = """
Examples:
  crate soundcloud https://soundcloud.com/artist/sets/some-album
  crate soundcloud https://soundcloud.com/artist/track --out ~/Music/new
  crate soundcloud https://on.soundcloud.com/AbCd --browser chrome   # Go+ quality

Requires: brew install yt-dlp ffmpeg
Public and unlisted (secret-link) tracks and sets only.
"""

HOSTS = ("soundcloud.com", "snd.sc", "soundcloud.app.goo.gl")
AUDIO_EXTS = (".mp3", ".m4a", ".mp4", ".opus", ".ogg", ".flac", ".wav", ".aac")


def add_arguments(p):
    p.add_argument("url", help="soundcloud.com track, set or artist URL")
    p.add_argument("--out", default="~/Music/SoundCloud",
                   help="parent folder (default: ~/Music/SoundCloud)")
    p.add_argument("--album", help="album tag / folder name (default: set title)")
    p.add_argument("--browser",
                   help="read SoundCloud login cookies from this browser (needed for Go+ quality)")
    p.add_argument("--keep-albums", action="store_true",
                   help="don't overwrite each track's album tag with the set title")


def is_soundcloud_url(url):
    if "://" not in url:
        url = "https://" + url
    host = (urlparse(url).hostname or "").lower()
    return any(host == h or host.endswith("." + h) for h in HOSTS)


def _safe(s):
    return re.sub(r"[/:\\]", "-", s).strip()


def _read_archive(path):
    if not os.path.exists(path):
        return set()
    with open(path) as f:
        return {line.split()[-1] for line in f if line.strip()}


def parse_listing(info):
    """Return (title, is_set, [(index, id, url)]) from `yt-dlp -J --flat-playlist` output."""
    entries = [e for e in (info.get("entries") or []) if e and e.get("id")]
    if info.get("_type") == "playlist" or entries:
        tracks = [(i, str(e["id"]), e.get("url") or e.get("webpage_url"))
                  for i, e in enumerate(entries, 1)]
        return info.get("title") or "SoundCloud", True, tracks
    return info.get("title") or "SoundCloud", False, [(1, str(info["id"]), info.get("webpage_url"))]


def _cookies_args(args):
    return ["--cookies-from-browser", args.browser] if args.browser else []


def run(args):
    if not is_soundcloud_url(args.url):
        print(f"error: not a SoundCloud URL: {args.url}", file=sys.stderr)
        return 1
    missing = [t for t in ("yt-dlp", "ffmpeg") if not shutil.which(t)]
    if missing:
        print(f"error: needs {' and '.join(missing)}:  brew install {' '.join(missing)}",
              file=sys.stderr)
        return 1
    try:
        import mutagen
    except ImportError:  # pragma: no cover - mutagen is a core dependency
        print("error: mutagen is required", file=sys.stderr)
        return 1

    url = args.url if "://" in args.url else "https://" + args.url
    listing = subprocess.run(
        ["yt-dlp", "-J", "--flat-playlist", "--no-warnings", *_cookies_args(args), url],
        capture_output=True, text=True)
    if listing.returncode != 0:
        print(f"error: couldn't read {url} (private content isn't supported):\n"
              f"{listing.stderr.strip()}", file=sys.stderr)
        return 1
    title, is_set, tracks = parse_listing(json.loads(listing.stdout))
    total = len(tracks)

    album = args.album or title
    dest = os.path.join(os.path.expanduser(args.out), _safe(album))
    tmp = os.path.join(dest, "_tmp")
    os.makedirs(tmp, exist_ok=True)
    archive = os.path.join(dest, ".archive.txt")

    idx = {tid: i for i, tid, _ in tracks}
    urls_by_id = {tid: u for _, tid, u in tracks}
    todo = [t for t in idx if t not in _read_archive(archive)]
    print(f"{title}: {total} track(s), {len(todo)} to download -> {dest}", flush=True)

    if todo:
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as f:
            f.write("\n".join(urls_by_id[t] for t in todo if urls_by_id[t]))
            urls = f.name
        try:
            subprocess.run([
                "yt-dlp", *_cookies_args(args), "-a", urls,
                "-f", "bestaudio", "-x",
                "--embed-metadata", "--embed-thumbnail",
                "--convert-thumbnails", "jpg", "--download-archive", archive,
                "--sleep-interval", "1", "--max-sleep-interval", "3", "--ignore-errors",
                "--no-warnings", "--progress", "-q",
                "--print", "after_move:  ✓ %(uploader)s - %(title)s",
                "-o", os.path.join(tmp, "%(id)s.%(ext)s"),
            ])
        finally:
            os.unlink(urls)

    for f in sorted(os.listdir(tmp)):
        tid, ext = os.path.splitext(f)
        p = os.path.join(tmp, f)
        if tid not in idx or ext.lower() not in AUDIO_EXTS:
            continue  # thumbnails/partials get cleaned up below
        i = idx[tid]
        artist, name = "?", tid
        t = mutagen.File(p, easy=True)
        if t is not None:
            try:
                if is_set:
                    t["tracknumber"] = f"{i}/{total}"
                    if not args.keep_albums:
                        t["album"] = album
                        t["albumartist"] = "Various Artists"
                t.save()
            except Exception as e:  # unsupported easy key for this container
                print(f"  warning: couldn't tag {f}: {e}", file=sys.stderr)
            artist = (t.get("artist") or ["?"])[0]
            name = (t.get("title") or [tid])[0]
        prefix = f"{i:02d} - " if is_set else ""
        os.replace(p, os.path.join(dest, _safe(f"{prefix}{artist} - {name}") + ext))
    shutil.rmtree(tmp, ignore_errors=True)

    done = _read_archive(archive)
    failed = [f"{i:02d} {t}" for t, i in idx.items() if t not in done]
    have = len([f for f in os.listdir(dest) if f.lower().endswith(AUDIO_EXTS)])
    print(f"\n{have}/{total} tracks in {dest}")
    if failed:
        print("failed to download (re-run to retry):\n  " + "\n  ".join(failed))
    return 1 if failed else 0

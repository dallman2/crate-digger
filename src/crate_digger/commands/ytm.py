"""`crate ytm`: download a YouTube Music playlist as tagged, Premium-quality .m4a files.

Uses YouTube Music's own API to resolve the videos YT Music actually plays (playlists
often hold dead IDs that YT Music silently swaps for another copy), then fetches
everything in ONE yt-dlp run so browser cookies (macOS Keychain) are read once.
Re-running only fetches tracks not yet downloaded (tracked in <folder>/.archive.txt).
"""

import os
import re
import shutil
import subprocess
import sys
import tempfile

import mutagen

NAME = "ytm"
HELP = "Download a YouTube Music playlist as a tagged album of .m4a files"
DESCRIPTION = __doc__
EPILOG = """
Examples:
  crate ytm "https://music.youtube.com/playlist?list=PL..."
  crate ytm PL... --browser safari --keep-albums

Requires: brew install yt-dlp ffmpeg;  pip install 'crate-digger[ytm]'
Log into music.youtube.com in --browser first; Premium accounts get 256 kbps AAC.
Public and unlisted playlists only.
"""

AUDIO_EXTS = (".m4a", ".mp4", ".webm", ".opus")


def add_arguments(p):
    p.add_argument("playlist", help="music.youtube.com playlist URL or list ID")
    p.add_argument("--browser", default="chrome",
                   help="browser to read login cookies from (default: chrome)")
    p.add_argument("--out", default="~/Music/YouTube Music",
                   help="parent folder (default: ~/Music/YouTube Music)")
    p.add_argument("--album", help="album tag / folder name (default: playlist title)")
    p.add_argument("--keep-albums", action="store_true",
                   help="keep each song's real album tag instead of grouping as one compilation")


def _safe(s):
    return re.sub(r"[/:\\]", "-", s).strip()


def _read_archive(path):
    if not os.path.exists(path):
        return set()
    with open(path) as f:
        return {line.split()[-1] for line in f if line.strip()}


def run(args):
    try:
        from mutagen.mp4 import MP4
        from ytmusicapi import YTMusic
    except ImportError:
        print("error: needs ytmusicapi:  uv tool install 'crate-digger[ytm]'", file=sys.stderr)
        return 1
    missing = [t for t in ("yt-dlp", "ffmpeg") if not shutil.which(t)]
    if missing:
        print(f"error: needs {' and '.join(missing)}:  brew install {' '.join(missing)}",
              file=sys.stderr)
        return 1

    m = re.search(r"list=([\w-]+)", args.playlist)
    pid = m.group(1) if m else args.playlist
    try:
        pl = YTMusic().get_playlist(pid, limit=None)
    except Exception as e:
        print(f"error: couldn't read playlist {pid} (private playlists aren't supported): {e}",
              file=sys.stderr)
        return 1

    album = args.album or pl["title"]
    dest = os.path.join(os.path.expanduser(args.out), _safe(album))
    tmp = os.path.join(dest, "_tmp")
    os.makedirs(tmp, exist_ok=True)
    archive = os.path.join(dest, ".archive.txt")

    tracks = pl["tracks"]
    total = len(tracks)
    idx, unavailable = {}, []
    for i, t in enumerate(tracks, 1):
        vid = t.get("videoId")
        artist = ", ".join(x["name"] for x in t.get("artists") or [])
        if not vid or t.get("isAvailable") is False:
            unavailable.append(f"{i:02d} {artist} - {t.get('title')}")
        else:
            idx.setdefault(vid, i)

    todo = [v for v in idx if v not in _read_archive(archive)]
    print(f"{pl['title']}: {total} tracks, {len(idx)} playable, {len(todo)} to download "
          f"-> {dest}", flush=True)

    if todo:
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as f:
            f.write("\n".join(f"https://music.youtube.com/watch?v={v}" for v in todo))
            urls = f.name
        try:
            subprocess.run([
                "yt-dlp", "--cookies-from-browser", args.browser, "-a", urls,
                "-f", "141/bestaudio[ext=m4a]/bestaudio", "-x",
                "--embed-metadata", "--embed-thumbnail",
                "--convert-thumbnails", "jpg", "--download-archive", archive,
                "--sleep-interval", "2", "--max-sleep-interval", "5", "--ignore-errors",
                "--no-warnings", "--progress", "-q",
                "--print", "after_move:  ✓ %(artist,channel)s - %(title)s",
                "-o", os.path.join(tmp, "%(id)s.%(ext)s"),
            ])
        finally:
            os.unlink(urls)

    for f in sorted(os.listdir(tmp)):
        vid, ext = os.path.splitext(f)
        p = os.path.join(tmp, f)
        if vid not in idx or ext not in AUDIO_EXTS:
            continue  # thumbnails/partials get cleaned up below
        i = idx[vid]
        if ext in (".m4a", ".mp4"):
            t = MP4(p)
            t["trkn"] = [(i, total)]
            if not args.keep_albums:
                t["\xa9alb"] = [album]
                t["aART"] = ["Various Artists"]
                t["cpil"] = True
            t.save()
            artist, title = t.get("\xa9ART", ["?"])[0], t.get("\xa9nam", [vid])[0]
        else:  # non-AAC fallback (e.g. Opus): generic tags
            t = mutagen.File(p, easy=True)
            t["tracknumber"] = f"{i}/{total}"
            if not args.keep_albums:
                t["album"] = album
                t["albumartist"] = "Various Artists"
            t.save()
            artist, title = (t.get("artist") or ["?"])[0], (t.get("title") or [vid])[0]
        os.replace(p, os.path.join(dest, _safe(f"{i:02d} - {artist} - {title}") + ext))
    shutil.rmtree(tmp, ignore_errors=True)

    done = _read_archive(archive)
    failed = [f"{i:02d} {v}" for v, i in idx.items() if v not in done]
    have = len([f for f in os.listdir(dest) if f.endswith(AUDIO_EXTS)])
    print(f"\n{have}/{total} tracks in {dest}")
    if unavailable:
        print("unavailable on YouTube Music:\n  " + "\n  ".join(unavailable))
    if failed:
        print("failed to download (re-run to retry):\n  " + "\n  ".join(failed))
    return 1 if failed else 0

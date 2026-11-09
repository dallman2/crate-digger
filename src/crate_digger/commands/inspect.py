"""`crate inspect`: print an audio file's technical info and tags."""

import os
import sys

import mutagen

NAME = "inspect"
HELP = "Show an audio file's length, bitrate and tags (MP3, FLAC, M4A, OGG, ...)"


def add_arguments(parser):
    parser.add_argument("files", nargs="+", help="audio file(s)")
    parser.add_argument(
        "--raw", action="store_true", help="show raw tag frames instead of friendly names"
    )


def _fmt(value):
    if isinstance(value, (list, tuple)):
        return ", ".join(_fmt(v) for v in value)
    if isinstance(value, bytes) or type(value).__name__ in ("MP4Cover", "APIC", "Picture"):
        return f"<binary {len(value) if hasattr(value, '__len__') else '?'} bytes>"
    return str(value)


def inspect_file(path, raw=False):
    if not os.path.exists(path):
        print(f"error: {path} not found", file=sys.stderr)
        return False
    try:
        audio = mutagen.File(path, easy=not raw)
        if audio is None:
            print(f"error: unsupported file type: {path}", file=sys.stderr)
            return False
        full = audio if raw else mutagen.File(path)
    except Exception as e:
        print(f"error reading {path}: {e}", file=sys.stderr)
        return False

    print(f"--- {os.path.basename(path)} ---")
    info = audio.info
    length = getattr(info, "length", 0) or 0
    print(f"{'type':16}: {type(full).__name__}")
    print(f"{'length':16}: {int(length // 60)}:{int(length % 60):02d}")
    if getattr(info, "bitrate", None):
        print(f"{'bitrate':16}: {int(info.bitrate / 1000)} kbps")
    if getattr(info, "sample_rate", None):
        print(f"{'sample rate':16}: {info.sample_rate} Hz")
    has_art = bool(getattr(full, "pictures", None)) or any(
        k.startswith("APIC") or k == "covr" for k in (full.tags or {}).keys()
    )
    print(f"{'cover art':16}: {'yes' if has_art else 'no'}")
    print("-" * 30)
    if not audio.tags:
        print("No tags found.")
    else:
        for k, v in sorted(audio.tags.items()):
            print(f"{k:16}: {_fmt(v)}")
    print()
    return True


def run(args):
    ok = [inspect_file(f, args.raw) for f in args.files]
    return 0 if all(ok) else 1

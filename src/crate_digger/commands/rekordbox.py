"""`crate rekordbox`: Rekordbox library maintenance.

relocate: point Rekordbox tracks at re-downloaded Takeout files. Matches each missing
track's old filename to the new folder: exact name first, then (for names the old export
truncated) a filename-prefix match disambiguated by duration. Rekordbox MUST be closed.
--apply backs up ~/Library/Pioneer/rekordbox first.
"""
import os, re, shutil, sys, time, unicodedata
from collections import defaultdict

from mutagen.mp3 import MP3

NAME = "rekordbox"
HELP = "Rekordbox library maintenance (relocate missing tracks)"
DESCRIPTION = __doc__
EPILOG = """
Examples:
  crate rekordbox relocate <new_music_dir>                       # dry run
  crate rekordbox relocate <new_music_dir> --deleted list.txt --apply

Requires: pip install 'crate-digger[rekordbox]'
"""

RB_DIR = os.path.expanduser("~/Library/Pioneer/rekordbox")
OLD_MARKER = "/Takeout/YouTube and YouTube Music/music (library and uploads)/"
DUP = re.compile(r"\s?\((\d+)\)$")
nfc = lambda s: unicodedata.normalize("NFC", s)


def add_arguments(parser):
    sub = parser.add_subparsers(dest="rb_action", metavar="<action>", required=True)
    p = sub.add_parser("relocate", help="point missing Takeout tracks at a new music folder")
    p.add_argument("music_dir")
    p.add_argument("--deleted", help="text file of filenames deliberately deleted")
    p.add_argument("--apply", action="store_true", help="write changes (default is dry run)")


def run(args):
    return relocate(args)


def relocate(args):
    try:
        from pyrekordbox import MasterDatabase
    except ImportError:
        print("error: needs pyrekordbox:  uv tool install 'crate-digger[rekordbox]'", file=sys.stderr)
        return 1
    M = args.music_dir.rstrip("/")

    if subprocess_running("rekordbox"):
        sys.exit("Rekordbox is running. Quit it first (including the menu-bar agent).")

    deleted = set()
    if args.deleted:
        deleted = {nfc(l.rstrip("\n")) for l in open(args.deleted, encoding="utf-8") if l.strip()}

    new_files = {nfc(f): f for f in os.listdir(M) if f.lower().endswith(".mp3") and not f.startswith("._")}
    stems = defaultdict(list)
    for k in new_files:
        stems[k[:-4]].append(k)

    if args.apply:
        bak = f"{RB_DIR}.backup-{time.strftime('%Y%m%d_%H%M%S')}"
        shutil.copytree(RB_DIR, bak, ignore=shutil.ignore_patterns("residentmaneger"))
        print(f"Backed up Rekordbox data to {bak}")

    db = MasterDatabase()
    tracks = [c for c in db.get_content() if c.FolderPath and OLD_MARKER in c.FolderPath]
    used, plan, skipped_deleted, unmatched, already = set(), [], [], [], 0
    pending = []
    for c in tracks:
        if c.FolderPath.startswith(M + "/") and os.path.exists(c.FolderPath):
            already += 1; continue
        name = nfc(os.path.basename(c.FolderPath))
        if name in deleted:
            skipped_deleted.append(name); continue
        if name in new_files and name not in used:
            plan.append((c, new_files[name])); used.add(name); continue
        pending.append((c, name))

    durations = {}
    def dur(k):
        if k not in durations:
            try: durations[k] = MP3(os.path.join(M, new_files[k])).info.length
            except Exception: durations[k] = None
        return durations[k]

    for c, name in pending:
        base = DUP.sub("", name[:-4]).rstrip()
        cands = [k for s, ks in stems.items() if s.startswith(base) for k in ks if k not in used and k not in deleted]
        if not cands:
            if any(nfc(d).startswith(base) for d in deleted):
                skipped_deleted.append(name)
            else:
                unmatched.append(name)
            continue
        target = c.Length or 0
        best = min(cands, key=lambda k: abs((dur(k) or 0) - target))
        if target and dur(best) and abs(dur(best) - target) > 3 and len(cands) > 1:
            unmatched.append(name); continue
        plan.append((c, new_files[best])); used.add(best)

    print(f"Rekordbox Takeout tracks: {len(tracks)}")
    print(f"  will relocate: {len(plan)}  (already pointing at new folder: {already})")
    print(f"  deleted on purpose (will show as missing): {len(skipped_deleted)}")
    print(f"  no matching file found: {len(unmatched)}")
    for u in unmatched[:15]:
        print("     ", u)
    new_not_in_rb = len(new_files) - len(used) - already
    print(f"New-folder files not in Rekordbox yet: {max(new_not_in_rb, 0)}")

    if not args.apply:
        print("\nDry run only. Re-run with --apply (Rekordbox closed) to write.")
        return
    t0 = time.time()
    for n, (c, f) in enumerate(plan, 1):
        db.update_content_path(c, os.path.join(M, f), save=True, check_path=True, commit=False)
        if n % 1000 == 0:
            print(f"  {n}/{len(plan)}")
    db.commit()
    print(f"Relocated {len(plan)} tracks in {time.time() - t0:.0f}s.")


def subprocess_running(name):
    import subprocess
    return subprocess.run(["pgrep", "-x", name], capture_output=True).returncode == 0

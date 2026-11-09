"""`crate takeout-tags`: fill missing tags from Google Takeout's 'music uploads metadata.csv'.

Matching: Google derives filenames from the song title (replacing ' / " | ? * : < > \\ with _)
and appends (1), (2)... for duplicate titles. Rows sharing a filename stem are assigned to
files by closest duration. Only EMPTY tags are filled; existing tags are never changed.
"""
import csv, json, os, re, sys, time, unicodedata
from collections import defaultdict

from mutagen.id3 import ID3, TALB, TIT2, TPE1, ID3NoHeaderError
from mutagen.mp3 import MP3

NAME = "takeout-tags"
HELP = "Fill empty title/artist/album tags from a Google Takeout music CSV"
DESCRIPTION = __doc__
EPILOG = """
Examples:
  crate takeout-tags <music_dir>            # dry run (default): report only
  crate takeout-tags <music_dir> --apply    # write tags, log changes to JSON
"""

CSV_NAME = "music uploads metadata.csv"
MAX_DURATION_DIFF = 3.0  # seconds
BAD_CHARS = re.compile(r"[\'/\"|?*:<>\\]")
DUP_SUFFIX = re.compile(r"\s?\((\d+)\)$")
FIELDS = {"title": "TIT2", "artist": "TPE1", "album": "TALB"}
FRAME = {"TIT2": TIT2, "TPE1": TPE1, "TALB": TALB}


def nfc(s):
    return unicodedata.normalize("NFC", s)


def stem_of_title(title):
    # Google collapses a run of unsafe characters ("F**kin'", "AM // Radio") into one "_"
    return re.sub(r"_+", "_", nfc(BAD_CHARS.sub("_", title))).strip()


def parse_duration(s):
    m = re.fullmatch(r"(?:(\d+)h)?(?:(\d+)m)?(?:([\d.]+)s)?", s.strip())
    if not m or not any(m.groups()):
        return None
    h, mi, se = m.groups()
    return int(h or 0) * 3600 + int(mi or 0) * 60 + float(se or 0)


def existing_tags(path):
    try:
        t = ID3(path)
    except ID3NoHeaderError:
        return {}
    return {f: str(t[f]).strip() for f in FRAME if f in t and str(t[f]).strip()}


def add_arguments(ap):
    ap.add_argument("music_dir", help=f"folder with the MP3s and '{CSV_NAME}'")
    ap.add_argument("--apply", action="store_true", help="write tags (default is dry run)")
    ap.add_argument("--log", default=None, help="JSON change log path (default: in music_dir)")
    ap.add_argument("--workers", type=int, default=8, help="parallel write threads")
    ap.add_argument("--dump-matches", default=None, help="write {filename: matched CSV row} JSON")


def run(args):
    M = args.music_dir
    csv_path = os.path.join(M, CSV_NAME)
    if not os.path.exists(csv_path):
        print(f"error: {csv_path} not found", file=sys.stderr)
        return 1

    rows = list(csv.DictReader(open(csv_path, encoding="utf-8-sig")))
    by_stem = defaultdict(list)
    for i, r in enumerate(rows):
        by_stem[stem_of_title(r["Song Title"])].append(i)

    files = sorted(f for f in os.listdir(M) if f.lower().endswith(".mp3") and not f.startswith("._"))
    groups = defaultdict(list)  # stem -> [filename]
    for f in files:
        stem = re.sub(r"_+", "_", nfc(f[:-4])).strip()
        if stem not in by_stem:
            stripped = DUP_SUFFIX.sub("", stem)
            if stripped in by_stem:
                stem = stripped
        groups[stem].append(f)

    print(f"Reading durations of {len(files)} files...", file=sys.stderr)
    dur = {}
    for n, f in enumerate(files):
        try:
            dur[f] = MP3(os.path.join(M, f)).info.length
        except Exception:
            dur[f] = None
        if n % 1000 == 0:
            print(f"  {n}", file=sys.stderr)

    matches, unmatched_files, bad_duration, loose = {}, [], [], []
    used_rows = set()
    for stem, fs in groups.items():
        cands = by_stem.get(stem, [])
        if not cands:
            unmatched_files += fs
            continue
        pairs = sorted(
            (abs((dur[f] or 0) - (parse_duration(rows[i]["Duration"]) or 0)), f, i)
            for f in fs for i in cands
        )
        done_f = set()
        for diff, f, i in pairs:
            if f in done_f or i in used_rows:
                continue
            if diff > MAX_DURATION_DIFF:
                continue
            matches[f] = i
            done_f.add(f)
            used_rows.add(i)
        left_f = [f for f in fs if f not in done_f]
        left_r = [i for i in cands if i not in used_rows]
        if len(left_f) == 1 and len(left_r) == 1:
            # Same title, nothing else it could be: accept despite the duration gap
            f, i = left_f[0], left_r[0]
            gap = abs((dur[f] or 0) - (parse_duration(rows[i]["Duration"]) or 0))
            loose.append((f, round(gap, 1)))
            matches[f] = i
            used_rows.add(i)
        else:
            bad_duration += left_f

    if args.dump_matches:
        with open(args.dump_matches, "w", encoding="utf-8") as fh:
            json.dump({f: rows[i] for f, i in matches.items()}, fh, ensure_ascii=False)

    # Plan changes: fill only empty fields
    plan, conflicts = [], []
    fill_counts = defaultdict(int)
    already_complete = 0
    for f, i in sorted(matches.items()):
        r = rows[i]
        new = {"TIT2": r["Song Title"].strip(), "TPE1": r["Artist Name 1"].strip(), "TALB": r["Album Title"].strip()}
        have = existing_tags(os.path.join(M, f))
        add = {k: v for k, v in new.items() if v and k not in have}
        for k, v in new.items():
            if v and k in have and have[k].casefold() != v.casefold():
                conflicts.append((f, k, have[k], v))
        if add:
            plan.append((f, add, have))
            for k in add:
                fill_counts[k] += 1
        else:
            already_complete += 1

    unused_rows = [rows[i] for i in range(len(rows)) if i not in used_rows]
    print(f"\nCSV rows: {len(rows)}   MP3 files: {len(files)}")
    print(f"Matched files: {len(matches)}")
    print(f"  no CSV row with that title: {len(unmatched_files)}")
    print(f"  (of matched: {len(loose)} unique-title matches accepted despite duration gap, e.g. {loose[:5]})")
    print(f"  title found but duration off by >{MAX_DURATION_DIFF}s: {len(bad_duration)}")
    print(f"CSV rows with no file: {len(unused_rows)}")
    print(f"\nMatched files already fully tagged: {already_complete}")
    print(f"Files that would get tags filled: {len(plan)}")
    for k, name in (("TIT2", "title"), ("TPE1", "artist"), ("TALB", "album")):
        print(f"  {name}: {fill_counts[k]}")
    print(f"Existing tags that differ from Google's (left untouched): {len(conflicts)}")

    print("\nSample fills:")
    for f, add, _ in plan[:8]:
        print(f"  {f}  ->  " + " | ".join(f"{k}={v}" for k, v in add.items()))
    if unmatched_files:
        print("\nSample unmatched files:", unmatched_files[:8])
    if bad_duration:
        print("Sample duration mismatches:", bad_duration[:8])
    if conflicts:
        print("Sample differing tags (kept as-is):")
        for c in conflicts[:6]:
            print(f"  {c[0]}  {c[1]}: file={c[2]!r} google={c[3]!r}")

    if not args.apply:
        print("\nDry run only. Re-run with --apply to write tags.")
        return

    log_path = args.log or os.path.join(M, f"takeout_csv_tags_log_{time.strftime('%Y%m%d_%H%M%S')}.json")
    from concurrent.futures import ThreadPoolExecutor, as_completed

    def write_one(item):
        f, add, have = item
        p = os.path.join(M, f)
        try:
            t = ID3(p)
        except ID3NoHeaderError:
            t = ID3()
        for k, v in add.items():
            t.add(FRAME[k](encoding=3, text=v))
        t.save(p, v2_version=3)
        return {"file": f, "added": add, "before": have}

    log, errors, t0 = [], 0, time.time()
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(write_one, item): item[0] for item in plan}
        for n, fut in enumerate(as_completed(futs), 1):
            try:
                log.append(fut.result())
            except Exception as e:
                errors += 1
                print(f"ERROR {futs[fut]}: {e}", file=sys.stderr)
            if n % 250 == 0:
                print(f"  {n}/{len(plan)} written, {time.time() - t0:.0f}s", flush=True)
    print(f"Write time: {time.time() - t0:.0f}s")
    with open(log_path, "w", encoding="utf-8") as fh:
        json.dump(log, fh, ensure_ascii=False, indent=1)
    print(f"\nWrote tags to {len(log)} files ({errors} errors). Log: {log_path}")
    return 1 if errors else 0

"""`crate split`: cut one long recording of a whole album into its songs.

Finds song boundaries by combining several signals, each scored 0..1:
  silence   gaps found by ffmpeg silencedetect (works with ffmpeg alone)
  dip       the level dropping well below its local median (fade-outs, quiet joins)
  tempo     change points in a local tempogram (the beat changes, gap or not)
  timbre    Foote novelty on MFCC self-similarity (the instrumentation/mix changes)
  harmony   Foote novelty on chroma self-similarity (the key/chords change)
so continuous and DJ-mixed albums with no silence still split. Candidates closer than
--merge-window are merged, segments shorter than --min-length are merged into a neighbour,
and segments longer than --max-length are split only where a real candidate exists.

Agent workflow: analyze with --dry-run (prints the plan as JSON: segments, per-boundary
confidence and signals, BPM/key per segment, and every other candidate boundary), adjust,
then cut. Either re-run with different options, or save the plan with --plan-file, edit its
segment starts/titles, and run `crate split --from-plan PLAN.json`. Output is deterministic for
the same input and options. The input file is never modified.

Lossy inputs (mp3, aac/m4a, opus, vorbis) are cut with stream copy: no re-encode, no quality
loss, accurate to one codec frame (~20-30 ms). Lossless inputs (flac, wav, alac) are cut
sample-exactly and re-encoded losslessly to the same codec. --format/--reencode re-encode.
"""

from __future__ import annotations

import json
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor

from ..core import split_audio as audio
from ..core import split_plan as plan_mod
from ..core.split_plan import Candidate, PlanError, Segment

NAME = "split"
HELP = "Split one long album recording into tagged per-song files"
DESCRIPTION = __doc__
EPILOG = """
Examples:
  crate split album.mp3 --dry-run                     # print the proposed split as JSON
  crate split album.mp3                               # cut into ./album/NN - Track NN.mp3
  crate split album.m4a --tracklist tracks.txt        # titles + timestamps (snapped to audio)
  crate split album.m4a --tracklist titles.txt        # titles only: their count steers detection
  crate split mix.flac --method tempo,novelty --target-tracks 14
  crate split album.opus --expect-length 240 --sensitivity 0.7 --json
  crate split album.mp3 --dry-run --plan-file plan.json   # analyze, then edit plan.json ...
  crate split --from-plan plan.json --album "Name" --artist "Band" --year 1999   # ... and cut

Tracklist formats (one track per line; `#` comments ignored):
  00:00 Intro            1. 3:21 - Song Two        [1:02:03] Song Three       Song Four 5:40
  or JSON: [{"start": "0:00", "title": "Intro"}, {"start": 201.5, "title": "Song Two"}]

Exit codes:
  0 ok   1 cutting/tagging failed   2 bad option, tracklist or plan   3 missing ffmpeg/librosa
  4 input missing or unreadable     5 output file exists (use --overwrite)

Afterwards, `crate tag <out dir>` can identify the songs by fingerprint and add BPM/key tags.
Needs ffmpeg + ffprobe. Tempo/novelty detection needs the `analysis` extra (librosa);
without it --method auto falls back to silence only.
"""

EXIT_OK, EXIT_FAIL, EXIT_USAGE, EXIT_DEPS, EXIT_INPUT, EXIT_EXISTS = 0, 1, 2, 3, 4, 5

METHODS = ("auto", "silence", "tempo", "novelty")
# signals per --method entry; "auto" = everything available
METHOD_SIGNALS = {"silence": ["silence"], "tempo": ["tempo"], "novelty": ["timbre", "harmony"],
                  "auto": ["silence", "dip", "tempo", "timbre", "harmony"]}
NUMPY_SIGNALS = {"dip", "tempo", "timbre", "harmony"}

DEFAULTS = dict(min_length=20.0, max_length=480.0, sensitivity=0.5, silence_threshold=-45.0,
                silence_min_duration=0.6, novelty_window=30.0, merge_window=5.0,
                snap_window=8.0, fade_ms=0.0)


def threshold_for(sensitivity: float) -> float:
    """Score a candidate needs to become a boundary: 0.95 at sensitivity 0, 0.70 at the
    default 0.5, 0.45 at 1."""
    return round(0.95 - 0.5 * sensitivity, 4)


def add_arguments(p):
    p.add_argument("input", nargs="?", help="audio file (anything ffmpeg reads); optional with "
                   "--from-plan, which records its input")
    g = p.add_argument_group("output")
    g.add_argument("--out", metavar="DIR",
                   help="output folder (default: next to the input, named after it)")
    g.add_argument("--format", choices=sorted(audio.FORMATS),
                   help="re-encode to this format (default: keep the input's codec, no re-encode)")
    g.add_argument("--reencode", action="store_true",
                   help="re-encode even when stream copy is possible (same codec unless --format)")
    g.add_argument("--bitrate", help="bitrate for lossy re-encodes, e.g. 256k")
    g.add_argument("--fade-ms", type=float, metavar="MS",
                   help="fade each cut in/out over MS ms to avoid clicks; only when "
                        "re-encoding (default: 0)")
    g.add_argument("--overwrite", action="store_true", help="replace existing output files")

    g = p.add_argument_group("detection")
    g.add_argument("--method", default="auto", metavar="M[,M]",
                   help="signals to use: auto (all), silence, tempo, novelty (timbre+harmony), "
                        "or a comma list like tempo,novelty (default: auto)")
    g.add_argument("--sensitivity", type=float, metavar="0..1",
                   help="higher finds more boundaries; the score threshold is "
                        "0.95 - 0.5*sensitivity (default: 0.5 -> 0.70)")
    g.add_argument("--min-length", type=float, metavar="SEC",
                   help="merge segments shorter than this (default: 20)")
    g.add_argument("--max-length", type=float, metavar="SEC",
                   help="split segments longer than this at their best candidate, if any "
                        "(default: 480)")
    g.add_argument("--target-tracks", type=int, metavar="N",
                   help="produce exactly N tracks: the N-1 strongest candidates >= --min-length "
                        "apart (ignores --sensitivity)")
    g.add_argument("--expect-length", type=float, metavar="SEC",
                   help="typical song length hint: if the detected count is outside 75-133%% "
                        "of duration/SEC, add next-best / drop weakest boundaries to fit")
    g.add_argument("--silence-threshold", type=float, metavar="DB",
                   help="level counted as silence, in dBFS (default: -45)")
    g.add_argument("--silence-min-duration", type=float, metavar="SEC",
                   help="shortest gap counted as silence (default: 0.6)")
    g.add_argument("--novelty-window", type=float, metavar="SEC",
                   help="half-width of the long novelty/tempo kernel; a short one at a third "
                        "of it is also used (default: 30)")
    g.add_argument("--merge-window", type=float, metavar="SEC",
                   help="candidates closer than this are one boundary (default: 5)")
    g.add_argument("--weight", action="append", default=[], metavar="SIGNAL=W",
                   help="override a signal's weight 0..1 in the combined score (repeatable); "
                        "signals: " + ", ".join(plan_mod.SIGNALS) + ". Defaults: silence=0.95 "
                        "dip=0.45 tempo=0.75 timbre=0.55 harmony=0.4")

    g = p.add_argument_group("tracklist and tags")
    g.add_argument("--tracklist", metavar="FILE",
                   help="timestamps and/or titles ('-' for stdin); see formats below")
    g.add_argument("--tracklist-mode", choices=("snap", "exact"), default="snap",
                   help="snap: move each timestamp to the strongest detected boundary within "
                        "--snap-window; exact: cut exactly at the timestamps (default: snap)")
    g.add_argument("--snap-window", type=float, metavar="SEC",
                   help="how far a tracklist timestamp may move when snapping (default: 8)")
    g.add_argument("--album", help="album tag (default: the input's album/title tag, else its "
                   "file name)")
    g.add_argument("--artist", help="artist and album artist tag (default: the input's artist)")
    g.add_argument("--year", help="date tag (default: the input's date tag)")
    g.add_argument("--genre", help="genre tag")

    g = p.add_argument_group("plans and agent use")
    g.add_argument("--dry-run", "--plan", dest="dry_run", action="store_true",
                   help="analyze only: print the plan JSON to stdout, cut nothing")
    g.add_argument("--plan-file", metavar="FILE", help="also write the plan JSON to FILE")
    g.add_argument("--from-plan", metavar="FILE",
                   help="cut according to a plan JSON (e.g. one you edited); skips detection")
    g.add_argument("--json", action="store_true",
                   help="print the result (plan + written files) as JSON to stdout; errors too")
    g.add_argument("-q", "--quiet", action="store_true", help="no progress messages on stderr")


class _Fail(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code = code


def _opt(args, name):
    v = getattr(args, name, None)
    return DEFAULTS[name] if v is None else v


def run(args) -> int:
    log = (lambda *a: None) if getattr(args, "quiet", False) else (
        lambda *a: print(*a, file=sys.stderr, flush=True))
    try:
        return _run(args, log)
    except _Fail as e:
        return _error(args, e.code, str(e))
    except PlanError as e:
        return _error(args, EXIT_USAGE, str(e))
    except audio.MissingDependency as e:
        return _error(args, EXIT_DEPS, str(e))
    except audio.InputError as e:
        return _error(args, EXIT_INPUT, str(e))
    except audio.CutError as e:
        return _error(args, EXIT_FAIL, str(e))


def _error(args, code, msg):
    print(f"error: {msg}", file=sys.stderr)
    if getattr(args, "json", False):
        print(json.dumps({"ok": False, "exit_code": code, "error": msg}, indent=2))
    return code


def _validate(args):
    checks = [
        (_opt(args, "min_length") < 0, "--min-length must be >= 0"),
        (_opt(args, "max_length") <= _opt(args, "min_length"),
         "--max-length must be greater than --min-length"),
        (not 0 <= _opt(args, "sensitivity") <= 1, "--sensitivity must be between 0 and 1"),
        (args.target_tracks is not None and args.target_tracks < 1, "--target-tracks must be >= 1"),
        (args.expect_length is not None and args.expect_length <= 0,
         "--expect-length must be > 0"),
        (_opt(args, "fade_ms") < 0, "--fade-ms must be >= 0"),
        (_opt(args, "merge_window") <= 0, "--merge-window must be > 0"),
        (_opt(args, "novelty_window") < 4, "--novelty-window must be >= 4"),
        (_opt(args, "silence_min_duration") <= 0, "--silence-min-duration must be > 0"),
        (args.target_tracks is not None and args.expect_length is not None,
         "use --target-tracks or --expect-length, not both"),
        (args.from_plan and args.tracklist, "--from-plan and --tracklist can't be combined"),
        (args.bitrate is not None and not re.fullmatch(r"\d+[kK]?", args.bitrate),
         "--bitrate looks like 192k or 256k"),
    ]
    checks.insert(0, (not args.input and not args.from_plan,
                      "give an input file (or --from-plan PLAN.json)"))
    for bad, msg in checks:
        if bad:
            raise _Fail(EXIT_USAGE, msg)


def parse_methods(spec: str) -> list[str]:
    names = [m.strip().lower() for m in spec.split(",") if m.strip()]
    if not names or any(m not in METHODS for m in names):
        raise _Fail(EXIT_USAGE, f"--method: choose from {', '.join(METHODS)} (comma-separated)")
    sigs: list[str] = []
    for m in names:
        sigs += [s for s in METHOD_SIGNALS[m] if s not in sigs]
    return [s for s in plan_mod.SIGNALS if s in sigs]


def parse_weights(items: list[str]) -> dict[str, float]:
    out = {}
    for item in items:
        name, _, val = item.partition("=")
        name = name.strip().lower()
        try:
            w = float(val)
        except ValueError:
            w = -1
        if name not in plan_mod.SIGNALS or not 0 <= w <= 1:
            raise _Fail(EXIT_USAGE, f"--weight {item!r}: expected SIGNAL=0..1 with SIGNAL one of "
                                    + ", ".join(plan_mod.SIGNALS))
        out[name] = w
    return out


def _read_text(path):
    if path == "-":
        return sys.stdin.read()
    try:
        with open(os.path.expanduser(path), encoding="utf-8") as f:
            return f.read()
    except OSError as e:
        raise _Fail(EXIT_USAGE, f"can't read {path}: {e.strerror}") from None


def _run(args, log) -> int:
    _validate(args)
    audio.require_ffmpeg()

    plan_in = None
    if args.from_plan:
        try:
            plan_in = json.loads(_read_text(args.from_plan))
        except json.JSONDecodeError as e:
            raise _Fail(EXIT_USAGE, f"{args.from_plan} is not valid JSON: {e}") from None
        if not isinstance(plan_in, dict):
            raise _Fail(EXIT_USAGE, f"{args.from_plan}: plan must be a JSON object")
        src = args.input or (plan_in.get("input") or {}).get("path")
        if not src:
            raise _Fail(EXIT_USAGE, "the plan has no input.path; pass the input file")
    else:
        src = args.input
    info = audio.probe(os.path.expanduser(src))

    warnings: list[str] = []
    if plan_in is not None:
        segments, w = plan_mod.segments_from_plan(plan_in, info.duration)
        warnings += w
        planned = (plan_in.get("input") or {}).get("duration")
        if planned and abs(float(planned) - info.duration) > 1.0:
            warnings.append(f"input is {info.duration:.1f}s but the plan was made for "
                            f"{float(planned):.1f}s; is it the same file?")
        options = plan_in.get("options") or {}
        candidates = [Candidate(c["time"], c.get("score", 0.0), c.get("signals") or {})
                      for c in plan_in.get("candidates") or [] if isinstance(c, dict)
                      and "time" in c]
        out_cfg = plan_in.get("output") or {}
        tag_cfg = plan_in.get("tags") or {}
    else:
        segments, candidates, options, w = detect(args, info, log)
        warnings += w
        out_cfg, tag_cfg = {}, {}

    # output settings: CLI > plan > defaults
    fmt = args.format or out_cfg.get("format")
    reencode = args.reencode or bool(out_cfg.get("reencode"))
    bitrate = args.bitrate or out_cfg.get("bitrate")
    fade_ms = args.fade_ms if args.fade_ms is not None else float(out_cfg.get("fade_ms") or 0)
    if fmt is not None and fmt not in audio.FORMATS:
        raise _Fail(EXIT_USAGE, f"plan output.format {fmt!r} is not one of "
                                + ", ".join(sorted(audio.FORMATS)))
    spec = audio.choose_output(info, fmt, reencode, bitrate)
    if spec.note:
        warnings.append(spec.note)
    if fade_ms and spec.method == "copy":
        warnings.append("--fade-ms ignored: stream copy can't fade (add --reencode)")
        fade_ms = 0.0
    stem = os.path.splitext(os.path.basename(info.path))[0]
    out_dir = os.path.abspath(os.path.expanduser(
        args.out or out_cfg.get("dir") or os.path.join(os.path.dirname(info.path), stem)))

    tags = resolve_tags(args, tag_cfg, info, stem)
    output = {"dir": out_dir, "format": fmt, "reencode": reencode, "bitrate": bitrate,
              "fade_ms": fade_ms, "method": spec.method, "ext": spec.ext}
    plan = plan_mod.build_plan(input_info=info.to_dict(), segments=segments, options=options,
                               tags=tags, output=output, candidates=candidates,
                               warnings=warnings)
    for w in warnings:
        log(f"warning: {w}")

    if args.plan_file:
        try:
            with open(os.path.expanduser(args.plan_file), "w", encoding="utf-8") as f:
                json.dump(plan, f, indent=2, ensure_ascii=False)
                f.write("\n")
        except OSError as e:
            raise _Fail(EXIT_USAGE, f"can't write {args.plan_file}: {e.strerror}") from None
        log(f"plan written to {args.plan_file}")

    if args.dry_run:
        _print_table(plan, log)
        print(json.dumps({"ok": True, **plan}, indent=2, ensure_ascii=False))
        return EXIT_OK

    outputs = cut_all(info, plan, segments, spec, fade_ms, tags, out_dir, args.overwrite, log)
    result = {"ok": True, **plan, "outputs": outputs}
    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        _print_table(plan, print)
        print(f"\n{len(outputs)} file(s) written to {out_dir} ({spec.method})")
    return EXIT_OK


def resolve_tags(args, tag_cfg, info, stem):
    t = info.tags
    year = args.year or tag_cfg.get("year") or (t.get("date") or t.get("year") or "")[:4] or None
    return {
        "album": args.album or tag_cfg.get("album") or t.get("album") or t.get("title") or stem,
        "artist": args.artist or tag_cfg.get("artist") or t.get("album_artist")
        or t.get("albumartist") or t.get("artist"),
        "year": year,
        "genre": args.genre or tag_cfg.get("genre") or t.get("genre"),
    }


# --------------------------------------------------------------------------- detection


def detect(args, info, log):
    """Run detection; return (segments, candidates, options, warnings)."""
    warnings: list[str] = []
    duration = info.duration
    min_len, max_len = _opt(args, "min_length"), _opt(args, "max_length")
    threshold = threshold_for(_opt(args, "sensitivity"))
    weights = parse_weights(args.weight)
    signals = parse_methods(args.method)

    entries = None
    if args.tracklist:
        entries = plan_mod.parse_tracklist(_read_text(args.tracklist))
        timed = entries[0].start is not None
        if timed and entries[-1].start >= duration:
            raise _Fail(EXIT_USAGE, f"tracklist time {plan_mod.format_time(entries[-1].start)} "
                                    f"is past the end of the input "
                                    f"({plan_mod.format_time(duration)})")
    timed = bool(entries) and entries[0].start is not None
    exact = timed and args.tracklist_mode == "exact"

    from ..core import split_detect

    have_np = split_detect.AVAILABLE
    if any(s in NUMPY_SIGNALS for s in signals) and not have_np:
        if args.method.strip().lower() == "auto":
            signals = ["silence"]
            warnings.append("librosa/numpy not installed: using silence detection only "
                            "(install the `analysis` extra for tempo/novelty)")
        else:
            raise audio.MissingDependency(
                "--method tempo/novelty needs librosa + numpy: "
                "uv sync --extra analysis  (or pip install 'crate-digger[analysis]')")

    options = {
        "method": args.method, "signals": signals, "sensitivity": _opt(args, "sensitivity"),
        "threshold": threshold, "min_length": min_len, "max_length": max_len,
        "target_tracks": args.target_tracks, "expect_length": args.expect_length,
        "silence_threshold": _opt(args, "silence_threshold"),
        "silence_min_duration": _opt(args, "silence_min_duration"),
        "novelty_window": _opt(args, "novelty_window"),
        "merge_window": _opt(args, "merge_window"),
        "weights": {**split_detect.DEFAULT_WEIGHTS, **weights},
        "tracklist": args.tracklist, "tracklist_mode": args.tracklist_mode if timed else None,
        "snap_window": _opt(args, "snap_window") if timed and not exact else None,
    }

    analysis = None
    candidates: list[Candidate] = []
    use_np = have_np and any(s in NUMPY_SIGNALS for s in signals)
    # exact tracklists don't need detection, but BPM/key per segment still help the agent
    if not exact or have_np:
        log(f"analyzing {os.path.basename(info.path)} ({plan_mod.format_time(duration)}, "
            f"signals: {', '.join(signals) if not exact else 'stats only'})...")
        with ThreadPoolExecutor(max_workers=1) as pool:
            fut = None
            if "silence" in signals and not exact:
                fut = pool.submit(audio.detect_silence, info.path,
                                  _opt(args, "silence_threshold"),
                                  _opt(args, "silence_min_duration"), duration)
            if use_np or (exact and have_np):
                feats = split_detect.extract_features(audio.pcm_chunks(
                    info.path, split_detect.SR, split_detect.SR * split_detect.CHUNK_SEC))
            silences = fut.result() if fut else []
        if use_np or (exact and have_np):
            analysis = split_detect.analyze(
                feats, silences, signals=[] if exact else signals,
                window_sec=_opt(args, "novelty_window"),
                merge_sec=_opt(args, "merge_window"), weights=weights)
            candidates = analysis.candidates
        else:
            candidates = silence_candidates(silences, duration, _opt(args, "merge_window"),
                                            weights.get("silence", 0.95))

    if timed:
        times = [e.start for e in entries]
        if times[0] > 0.05:
            warnings.append(f"tracklist starts at {plan_mod.format_time(times[0])}; the first "
                            "track is cut from 0:00 so no audio is lost")
        inner = times[1:]
        if exact:
            snapped = [(t, None) for t in inner]
        else:
            snapped = plan_mod.snap_to_candidates(inner, candidates, _opt(args, "snap_window"))
        bounds, srcs = [], []
        for (t, c), orig in zip(snapped, inner):
            bounds.append(c if c else Candidate(orig, 1.0 if exact else 0.0, {}))
            srcs.append("snapped" if c else "tracklist")
        if any(b.time <= a.time for a, b in zip(bounds, bounds[1:])):
            # two timestamps snapped to the same candidate: keep them as written
            bounds = [Candidate(t, 0.0, {}) for t in inner]
            srcs = ["tracklist"] * len(inner)
            warnings.append("tracklist timestamps too close together to snap; used as written")
        titles = [e.title for e in entries]
    else:
        target = args.target_tracks or (len(entries) if entries else None)
        sel = plan_mod.select_boundaries(
            candidates, duration, threshold=threshold, min_len=min_len, max_len=max_len,
            target=target, expect_len=args.expect_length)
        warnings += sel.warnings
        bounds, srcs = sel.boundaries, ["detected"] * len(sel.boundaries)
        titles = [e.title for e in entries] if entries else []

    edges = [0.0, *[b.time for b in bounds], duration]
    segments = []
    for i, (a, b) in enumerate(zip(edges, edges[1:])):
        c = bounds[i - 1] if i else None
        stats = analysis.segment_stats(a, b) if analysis else {}
        segments.append(Segment(
            start=a, end=b,
            title=(titles[i] if i < len(titles) and titles[i] else plan_mod.default_title(i + 1)),
            confidence=None if c is None else c.score,
            source="start" if c is None else srcs[i - 1],
            signals={} if c is None else c.signals,
            bpm=stats.get("bpm"), key=stats.get("key")))
    if entries and not timed and len(entries) != len(segments):
        warnings.append(f"tracklist has {len(entries)} titles but {len(segments)} segments "
                        "were found; titles past the end were dropped")
    for s in segments:
        if s.duration < min_len and not exact:
            warnings.append(f"segment at {plan_mod.format_time(s.start)} is only "
                            f"{s.duration:.1f}s long")
    chosen = {b.time for b in bounds}
    others = [c for c in candidates if c.time not in chosen and c.score >= 0.12]
    return segments, others, options, warnings


def silence_candidates(silences, duration, merge_sec, weight=0.95):
    """Silence-only candidates (no numpy): the middle of each inner gap."""
    out = []
    for s, e in silences:
        if s <= 0.05 or e >= duration - 0.05:
            continue
        strength = min(1.0, ((e - s) / 1.0) ** 0.5)
        # same scale as split_detect.analyze with only the silence signal active
        out.append(Candidate(round((s + e) / 2, 3), strength if weight > 0 else 0.0,
                             {"silence": strength}))
    return plan_mod.merge_candidates(out, merge_sec)


# --------------------------------------------------------------------------- cutting


def _safe(name: str) -> str:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")
    return name[:180] or "Track"


def output_names(segments, ext):
    kept = [s for s in segments if not s.skip]
    width = max(2, len(str(len(kept))))
    return [f"{n:0{width}d} - {_safe(s.title)}{ext}" for n, s in enumerate(kept, 1)]


def cut_all(info, plan, segments, spec, fade_ms, tags, out_dir, overwrite, log):
    kept = [s for s in segments if not s.skip]
    names = output_names(segments, spec.ext)
    if len(set(n.lower() for n in names)) != len(names):
        raise _Fail(EXIT_USAGE, "two tracks would get the same file name; make titles unique")
    paths = [os.path.join(out_dir, n) for n in names]
    if any(os.path.abspath(p) == info.path for p in paths):
        raise _Fail(EXIT_USAGE, "an output file would overwrite the input; choose another --out")
    existing = [p for p in paths if os.path.exists(p)]
    if existing and not overwrite:
        raise _Fail(EXIT_EXISTS, f"{len(existing)} output file(s) already exist, e.g. "
                                 f"{existing[0]} (use --overwrite)")
    os.makedirs(out_dir, exist_ok=True)
    total = len(kept)
    outputs = []
    for n, (seg, path) in enumerate(zip(kept, paths), 1):
        log(f"  [{n}/{total}] {os.path.basename(path)}")
        audio.cut(info.path, path, seg.start, seg.end, spec, fade_ms)
        track_tags = {"title": seg.title, "artist": tags.get("artist"),
                      "albumartist": tags.get("artist"), "album": tags.get("album"),
                      "date": tags.get("year"), "genre": tags.get("genre"),
                      "tracknumber": f"{n}/{total}"}
        try:
            audio.write_tags(path, track_tags)
        except Exception as e:  # noqa: BLE001 - report, keep the audio
            raise audio.CutError(f"wrote {path} but couldn't tag it: {e}") from e
        outputs.append({"index": n, "path": path, "start": round(seg.start, 3),
                        "end": round(seg.end, 3), "duration": audio.duration_of(path),
                        "title": seg.title})
    return outputs


def _print_table(plan, out):
    segs = plan["segments"]
    out(f"{plan['input']['path']}: {plan['track_count']} track(s), "
        f"{plan_mod.format_time(plan['input']['duration'])}")
    for s in segs:
        b = s["boundary"]
        conf = "  start" if b["confidence"] is None else f"{b['confidence']:7.2f}"
        fired = ",".join(b["fired"]) or ("-" if b["confidence"] is not None else "")
        bpm = f"{s['bpm']:6.1f} BPM" if s.get("bpm") else " " * 10
        idx = "skip" if s.get("skip") else f"{s['index']:>4}"
        out(f"{idx}  {plan_mod.format_time(s['start']):>11}  {s['duration']:7.1f}s {conf} "
            f"{fired:<28} {bpm}  {s['title']}")


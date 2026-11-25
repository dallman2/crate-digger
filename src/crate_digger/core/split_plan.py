"""Pure-Python planning for `crate split`: candidates, boundary selection, tracklists, plans.

Nothing here needs numpy or ffmpeg, so the silence-only path and `--from-plan` work with the
core install. Signal extraction lives in split_detect.py and cutting in split_cut.py.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from typing import Any

PLAN_VERSION = 1

# Signals a boundary can be supported by, in report order.
SIGNALS = ("silence", "dip", "tempo", "timbre", "harmony")

EDIT_NOTES = (
    "Edit `segments` and run `crate split --from-plan THIS_FILE`. Each segment's `start` (seconds "
    "or \"MM:SS.mmm\") is authoritative: a segment ends where the next one starts (the last ends "
    "at input.duration), so move a boundary by editing one `start`. Delete a segment entry to "
    "merge it into the previous one; set \"skip\": true to drop its audio from the output. "
    "`end` is only honoured when top-level \"allow_gaps\" is true. `title` becomes the file "
    "name and title tag. "
    "`candidates` lists every other place a boundary could go, strongest first by score."
)


class PlanError(ValueError):
    """Invalid tracklist, plan file or option combination (exit code 2)."""


@dataclass
class Candidate:
    """A possible boundary: time in seconds, combined score 0..1, per-signal strengths 0..1."""

    time: float
    score: float
    signals: dict[str, float] = field(default_factory=dict)

    def fired(self, level: float = 0.5) -> list[str]:
        return [s for s in SIGNALS if self.signals.get(s, 0.0) >= level]

    def to_dict(self) -> dict[str, Any]:
        return {
            "time": round(self.time, 3),
            "score": round(self.score, 3),
            "fired": self.fired(),
            "signals": {k: round(v, 3) for k, v in self.signals.items() if k in SIGNALS},
        }


# --------------------------------------------------------------------------- time parsing

_TS = r"(?:\d+:)?\d{1,2}:\d{2}(?:\.\d+)?"


def parse_time(value: Any) -> float:
    """Seconds from a number, "123.4", "MM:SS(.mmm)" or "H:MM:SS(.mmm)"."""
    if isinstance(value, bool):
        raise PlanError(f"not a time: {value!r}")
    if isinstance(value, (int, float)):
        t = float(value)
    else:
        s = str(value).strip()
        if re.fullmatch(r"\d+(?:\.\d+)?", s):
            t = float(s)
        elif re.fullmatch(_TS, s):
            parts = s.split(":")
            t = 0.0
            for p in parts:
                t = t * 60 + float(p)
            if len(parts) >= 2 and float(parts[-1]) >= 60:
                raise PlanError(f"bad timestamp (seconds >= 60): {value!r}")
        else:
            raise PlanError(f"not a time: {value!r}")
    if not math.isfinite(t) or t < 0:
        raise PlanError(f"not a time: {value!r}")
    return t


def format_time(t: float) -> str:
    """Seconds -> "M:SS.mmm" (or "H:MM:SS.mmm")."""
    ms = int(round(t * 1000))
    h, rem = divmod(ms, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h}:{m:02d}:{s:02d}.{ms:03d}" if h else f"{m}:{s:02d}.{ms:03d}"


# --------------------------------------------------------------------------- tracklists

@dataclass
class TrackEntry:
    title: str | None
    start: float | None  # None when the tracklist only gives titles


_LEAD = re.compile(
    r"^\s*(?:(?:\d{1,3}|[A-Z]\d{0,2})[.)]\s+|\d{1,3}\s+-\s+)?"  # "1. " / "A2) " / "01 - "
    r"[\[(]?(?P<ts>" + _TS + r")[\])]?"
    r"\s*(?:[-–—:|.]\s*)?(?P<title>.*)$"
)
_TRAIL = re.compile(r"^(?P<title>.*?)\s*(?:[-–—|]\s*)?[\[(]?(?P<ts>" + _TS + r")[\])]?\s*$")
_NUMBERED = re.compile(r"^\s*(?:\d{1,3}|[A-Z]\d{0,2})[.)]\s+|^\s*\d{1,3}\s+-\s+")


def parse_tracklist(text: str) -> list[TrackEntry]:
    """Parse a tracklist: JSON, or one track per line.

    Line forms (blank lines and lines starting with # are ignored):
      "00:00 Intro", "1. 03:21 - Song", "[1:02:03] Song", "Song 03:21", or just "Song".
    Either every line has a timestamp or none does (titles only: the count steers detection).
    JSON: a list (or {"tracks": [...]}) of {"start": 0 | "MM:SS", "title": "..."} objects,
    bare titles, or bare times.
    """
    stripped = text.strip()
    if not stripped:
        raise PlanError("tracklist is empty")
    if stripped[0] in "[{":
        try:
            data = json.loads(stripped)
        except json.JSONDecodeError:
            data = None  # "[00:00] Intro" style text, not JSON
        if data is not None:
            return _tracklist_from_json(data)

    entries = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = _LEAD.match(line) or _TRAIL.match(line)
        if m:
            title = _NUMBERED.sub("", m.group("title")).strip() or None
            entries.append(TrackEntry(title, parse_time(m.group("ts"))))
        else:
            entries.append(TrackEntry(_NUMBERED.sub("", line).strip() or line, None))
    return _check_entries(entries)


def _tracklist_from_json(data: Any) -> list[TrackEntry]:
    if isinstance(data, dict):
        data = data.get("tracks", data.get("segments"))
    if not isinstance(data, list):
        raise PlanError('JSON tracklist must be a list or {"tracks": [...]}')
    entries = []
    for i, item in enumerate(data, 1):
        if isinstance(item, str) and not re.fullmatch(_TS + r"|\d+(?:\.\d+)?", item.strip()):
            entries.append(TrackEntry(item.strip(), None))
        elif isinstance(item, (str, int, float)):
            entries.append(TrackEntry(None, parse_time(item)))
        elif isinstance(item, dict):
            start = item.get("start", item.get("time"))
            title = item.get("title", item.get("label"))
            entries.append(TrackEntry(str(title).strip() if title else None,
                                      None if start is None else parse_time(start)))
        else:
            raise PlanError(f"tracklist entry {i}: expected object, title or time")
    return _check_entries(entries)


def _check_entries(entries: list[TrackEntry]) -> list[TrackEntry]:
    if not entries:
        raise PlanError("tracklist has no tracks")
    timed = [e.start is not None for e in entries]
    if any(timed) and not all(timed):
        bad = next(i for i, t in enumerate(timed, 1) if not t)
        raise PlanError(f"tracklist line {bad} has no timestamp (give all tracks a time, or none)")
    if all(timed):
        starts = [e.start for e in entries]
        if any(b <= a for a, b in zip(starts, starts[1:])):
            raise PlanError("tracklist timestamps must be strictly increasing")
    return entries


# --------------------------------------------------------------------------- selection

@dataclass
class Selection:
    boundaries: list[Candidate]
    warnings: list[str]


def _segments(bounds: list[float], duration: float) -> list[tuple[float, float]]:
    edges = [0.0, *bounds, duration]
    return list(zip(edges, edges[1:]))


def _fits(t: float, chosen: list[float], duration: float, min_len: float) -> bool:
    if t < min_len or duration - t < min_len:
        return False
    return all(abs(t - c) >= min_len for c in chosen)


def merge_candidates(cands: list[Candidate], window: float) -> list[Candidate]:
    """Collapse candidates closer than `window` seconds, keeping the strongest of each cluster."""
    out: list[Candidate] = []
    for c in sorted(cands, key=lambda c: (-c.score, c.time)):
        if all(abs(c.time - o.time) >= window for o in out):
            out.append(c)
    return sorted(out, key=lambda c: c.time)


def select_boundaries(
    cands: list[Candidate],
    duration: float,
    *,
    threshold: float,
    min_len: float,
    max_len: float,
    floor: float = 0.12,
    target: int | None = None,
    expect_len: float | None = None,
) -> Selection:
    """Choose boundaries from scored candidates. Deterministic for the same inputs.

    target N: the N-1 strongest candidates that keep every segment >= min_len.
    Otherwise: every candidate >= threshold; then too-short segments are merged (dropping the
    weaker of their two boundaries), too-long ones are split at their best candidate >= floor
    (never at an arbitrary time), and expect_len, if given, nudges the count into
    75%..133% of duration/expect_len by adding the next-best / dropping the weakest candidates.
    """
    warnings: list[str] = []
    pool = sorted((c for c in cands if 0 < c.time < duration),
                  key=lambda c: (-c.score, c.time))
    by_time = {c.time: c for c in pool}

    def strongest_fitting(chosen: list[float], lo=0.0, hi=duration, min_score=floor):
        for c in pool:
            if c.score < min_score or not (lo < c.time < hi) or c.time in chosen:
                continue
            if _fits(c.time, chosen, duration, min_len):
                return c
        return None

    if target is not None:
        chosen: list[float] = []
        while len(chosen) < target - 1:
            c = strongest_fitting(chosen, min_score=0.0)
            if c is None:
                break
            chosen.append(c.time)
        if len(chosen) < target - 1:
            warnings.append(f"only found {len(chosen) + 1} of {target} requested tracks "
                            f"(not enough boundary candidates at least {min_len:g}s apart)")
        return Selection([by_time[t] for t in sorted(chosen)], warnings)

    chosen = sorted(c.time for c in pool if c.score >= threshold)

    # merge too-short segments: drop the weaker boundary of the shortest segment, repeatedly
    while chosen:
        segs = _segments(chosen, duration)
        i = min(range(len(segs)), key=lambda k: (segs[k][1] - segs[k][0], k))
        if segs[i][1] - segs[i][0] >= min_len:
            break
        options = [j for j in (i - 1, i) if 0 <= j < len(chosen)]
        drop = min(options, key=lambda j: (by_time[chosen[j]].score, -j))
        chosen.pop(drop)

    def split_long():
        changed = True
        while changed:
            changed = False
            segs = sorted(_segments(chosen, duration), key=lambda s: (s[0] - s[1], s[0]))
            for a, b in segs:
                if b - a <= max_len:
                    continue
                c = strongest_fitting(chosen, a, b)
                if c is not None:
                    chosen.append(c.time)
                    chosen.sort()
                    changed = True
                    break

    split_long()

    if expect_len:
        expected = max(1, round(duration / expect_len))
        lo, hi = math.ceil(expected * 0.75), max(1, math.floor(expected * 4 / 3))
        while len(chosen) + 1 < lo:
            c = strongest_fitting(chosen)
            if c is None:
                break
            chosen.append(c.time)
            chosen.sort()
        while len(chosen) + 1 > hi:
            chosen.remove(min(chosen, key=lambda t: (by_time[t].score, t)))
        split_long()

    for a, b in _segments(chosen, duration):
        if b - a > max_len:
            warnings.append(f"segment {format_time(a)}-{format_time(b)} is longer than "
                            f"--max-length {max_len:g}s but has no boundary candidate to split at")
    return Selection([by_time[t] for t in chosen], warnings)


def snap_to_candidates(times: list[float], cands: list[Candidate], window: float,
                       floor: float = 0.12) -> list[tuple[float, Candidate | None]]:
    """Move each time to the strongest candidate within +-window (if any scores >= floor)."""
    out = []
    for t in times:
        near = [c for c in cands if abs(c.time - t) <= window and c.score >= floor]
        best = min(near, key=lambda c: (-c.score, abs(c.time - t)), default=None)
        out.append((best.time, best) if best else (t, None))
    return out


# --------------------------------------------------------------------------- plans

@dataclass
class Segment:
    start: float
    end: float
    title: str
    confidence: float | None = None  # of the boundary at `start` (None for the first segment)
    source: str = "detected"  # detected | tracklist | snapped | plan
    signals: dict[str, float] = field(default_factory=dict)
    bpm: float | None = None
    key: str | None = None
    skip: bool = False

    @property
    def duration(self) -> float:
        return self.end - self.start

    def to_dict(self, index: int | None) -> dict[str, Any]:
        d: dict[str, Any] = {
            "index": index,
            "start": round(self.start, 3),
            "end": round(self.end, 3),
            "duration": round(self.duration, 3),
            "start_hms": format_time(self.start),
            "title": self.title,
            "bpm": None if self.bpm is None else round(self.bpm, 1),
            "key": self.key,
            "boundary": {
                "confidence": None if self.confidence is None else round(self.confidence, 3),
                "source": self.source,
                "fired": [s for s in SIGNALS if self.signals.get(s, 0) >= 0.5],
                "signals": {k: round(v, 3) for k, v in self.signals.items() if k in SIGNALS},
            },
        }
        if self.skip:
            d["skip"] = True
        return d


def default_title(n: int) -> str:
    return f"Track {n:02d}"


def build_plan(*, input_info: dict, segments: list[Segment], options: dict, tags: dict,
               output: dict, candidates: list[Candidate], warnings: list[str]) -> dict:
    kept = 0
    segs = []
    for s in segments:
        if not s.skip:
            kept += 1
        segs.append(s.to_dict(None if s.skip else kept))
    return {
        "version": PLAN_VERSION,
        "tool": "crate split",
        "edit_notes": EDIT_NOTES,
        "input": input_info,
        "options": options,
        "tags": tags,
        "output": output,
        "allow_gaps": False,
        "track_count": kept,
        "segments": segs,
        "candidates": [c.to_dict() for c in sorted(candidates, key=lambda c: (-c.score, c.time))],
        "warnings": warnings,
    }


def segments_from_plan(plan: dict, duration: float | None) -> tuple[list[Segment], list[str]]:
    """Validate a (possibly hand-edited) plan's segments and return them with warnings."""
    if not isinstance(plan, dict) or not isinstance(plan.get("segments"), list):
        raise PlanError('plan must be a JSON object with a "segments" list')
    if plan.get("version", PLAN_VERSION) != PLAN_VERSION:
        raise PlanError(f"unsupported plan version {plan.get('version')!r}")
    raw = plan["segments"]
    if not raw:
        raise PlanError("plan has no segments")
    allow_gaps = bool(plan.get("allow_gaps"))
    total = duration if duration is not None else (plan.get("input") or {}).get("duration")
    if total is None:
        raise PlanError("input duration unknown")
    total = float(total)
    warnings = []

    starts, ends = [], []
    for i, s in enumerate(raw, 1):
        if not isinstance(s, dict) or "start" not in s:
            raise PlanError(f"segment {i}: needs a \"start\"")
        try:
            starts.append(parse_time(s["start"]))
            ends.append(None if s.get("end") is None else parse_time(s["end"]))
        except PlanError as e:
            raise PlanError(f"segment {i}: {e}") from None
    if any(b <= a for a, b in zip(starts, starts[1:])):
        raise PlanError("segment starts must be strictly increasing")
    if starts[-1] >= total:
        raise PlanError(f"segment {len(starts)} starts at {starts[-1]:g}s, "
                        f"past the end of the input ({total:g}s)")
    if starts[0] > 0.05 and not allow_gaps:
        warnings.append(f"first segment starts at {format_time(starts[0])}; "
                        "the audio before it is dropped")

    segs = []
    for i, s in enumerate(raw):
        nxt = starts[i + 1] if i + 1 < len(starts) else total
        end = nxt
        if allow_gaps and ends[i] is not None:
            if ends[i] <= starts[i]:
                raise PlanError(f"segment {i + 1}: end must be after start")
            if ends[i] > nxt + 1e-6:
                warnings.append(f"segment {i + 1}: end {ends[i]:g} overlaps the next segment; "
                                f"clamped to {nxt:g}")
            end = min(ends[i], nxt)
        b = s.get("boundary") or {}
        segs.append(Segment(
            start=starts[i], end=end,
            title=str(s.get("title") or "").strip(),
            confidence=b.get("confidence"),
            source=b.get("source") or "plan",
            signals=b.get("signals") or {},
            bpm=s.get("bpm"), key=s.get("key"), skip=bool(s.get("skip")),
        ))
    kept = [s for s in segs if not s.skip]
    if not kept:
        raise PlanError("every segment is skipped")
    for n, s in enumerate(kept, 1):
        if not s.title:
            s.title = default_title(n)
    return segs, warnings

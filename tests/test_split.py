"""Tests for `crate split`: planning logic (pure Python) and end-to-end runs on synthetic albums."""

import hashlib
import json
import shutil

import pytest

from crate_digger import cli
from crate_digger.commands import split
from crate_digger.core import split_plan as sp
from crate_digger.core.split_plan import Candidate, PlanError, Segment

HAVE_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
needs_ffmpeg = pytest.mark.skipif(not HAVE_FFMPEG, reason="needs ffmpeg + ffprobe")

try:
    import numpy as np  # noqa: F401

    from crate_digger.core import split_detect

    HAVE_NUMPY = split_detect.AVAILABLE
except ImportError:  # pragma: no cover
    HAVE_NUMPY = False
needs_analysis = pytest.mark.skipif(not (HAVE_NUMPY and HAVE_FFMPEG),
                                    reason="needs the analysis extra and ffmpeg")


# --------------------------------------------------------------------------- times


@pytest.mark.parametrize("value,secs", [
    (0, 0.0), (12.5, 12.5), ("75", 75.0), ("1:05", 65.0), ("01:05.250", 65.25),
    ("1:02:03", 3723.0), ("1:02:03.5", 3723.5),
])
def test_parse_time(value, secs):
    assert sp.parse_time(value) == pytest.approx(secs)


@pytest.mark.parametrize("value", ["", "abc", "1:75", -3, True, "1:2"])
def test_parse_time_rejects(value):
    with pytest.raises(PlanError):
        sp.parse_time(value)


def test_format_time():
    assert sp.format_time(65.25) == "1:05.250"
    assert sp.format_time(3723.5) == "1:02:03.500"


# --------------------------------------------------------------------------- tracklists


def test_tracklist_line_forms():
    text = """
    # comment
    00:00 Intro
    1. 3:21 - Song Two
    [1:02:03] Song Three
    Song Four 1:05:40
    05) 1:10:00 | Five
    """
    e = sp.parse_tracklist(text)
    assert [x.title for x in e] == ["Intro", "Song Two", "Song Three", "Song Four", "Five"]
    assert [x.start for x in e] == [0, 201, 3723, 3940, 4200]


def test_tracklist_titles_only():
    e = sp.parse_tracklist("1. Intro\n2. Second Song\nThird\n")
    assert [x.title for x in e] == ["Intro", "Second Song", "Third"]
    assert all(x.start is None for x in e)


def test_tracklist_json_forms():
    e = sp.parse_tracklist('[{"start": "0:00", "title": "A"}, {"start": 61.5, "title": "B"}]')
    assert [(x.start, x.title) for x in e] == [(0, "A"), (61.5, "B")]
    e = sp.parse_tracklist('{"tracks": ["A", "B", "C"]}')
    assert [x.title for x in e] == ["A", "B", "C"] and e[0].start is None
    e = sp.parse_tracklist('["0:00", "2:00"]')
    assert [x.start for x in e] == [0, 120]


@pytest.mark.parametrize("text,msg", [
    ("0:00 A\nB\n", "no timestamp"),
    ("0:00 A\n2:00 B\n1:00 C\n", "increasing"),
    ("", "empty"),
    ('{"nope": 1}', "list"),
])
def test_tracklist_errors(text, msg):
    with pytest.raises(PlanError, match=msg):
        sp.parse_tracklist(text)


# --------------------------------------------------------------------------- selection


def C(t, s, **sig):
    return Candidate(t, s, sig)


def times(sel):
    return [c.time for c in sel.boundaries]


def test_select_threshold():
    cands = [C(100, 0.9), C(200, 0.5), C(300, 0.8)]
    sel = sp.select_boundaries(cands, 400, threshold=0.7, min_len=20, max_len=1000)
    assert times(sel) == [100, 300] and not sel.warnings


def test_min_length_merges_dropping_the_weaker_boundary():
    cands = [C(100, 0.9), C(110, 0.75), C(300, 0.8)]
    sel = sp.select_boundaries(cands, 400, threshold=0.7, min_len=20, max_len=1000)
    assert times(sel) == [100, 300]
    # a too-short first segment merges into the second
    sel = sp.select_boundaries([C(5, 0.99), C(200, 0.9)], 400, threshold=0.7, min_len=20,
                               max_len=1000)
    assert times(sel) == [200]


def test_max_length_splits_only_at_candidates():
    cands = [C(100, 0.9), C(400, 0.3), C(450, 0.05)]
    sel = sp.select_boundaries(cands, 700, threshold=0.7, min_len=20, max_len=480)
    assert times(sel) == [100, 400]
    # nothing to split at -> left long, with a warning
    sel = sp.select_boundaries([C(100, 0.9)], 700, threshold=0.7, min_len=20, max_len=480)
    assert times(sel) == [100] and "longer than" in sel.warnings[0]


def test_target_tracks():
    cands = [C(60, 0.2), C(100, 0.9), C(110, 0.85), C(200, 0.4), C(300, 0.6)]
    sel = sp.select_boundaries(cands, 400, threshold=0.7, min_len=20, max_len=480, target=4)
    assert times(sel) == [100, 200, 300]  # 110 is too close to 100
    sel = sp.select_boundaries(cands, 400, threshold=0.7, min_len=20, max_len=480, target=9)
    assert len(sel.boundaries) == 4 and "only found 5 of 9" in sel.warnings[0]


def test_expect_length_steers_count():
    cands = [C(t, s) for t, s in [(120, 0.9), (240, 0.4), (360, 0.35), (480, 0.3), (600, 0.2)]]
    plain = sp.select_boundaries(cands, 720, threshold=0.7, min_len=20, max_len=1000)
    assert times(plain) == [120]
    sel = sp.select_boundaries(cands, 720, threshold=0.7, min_len=20, max_len=1000,
                               expect_len=120)  # expect ~6 tracks -> at least 5
    assert times(sel) == [120, 240, 360, 480]
    many = [C(t, 0.9 - t / 10000) for t in range(30, 700, 30)]
    sel = sp.select_boundaries(many, 720, threshold=0.7, min_len=20, max_len=1000,
                               expect_len=240)  # expect 3 -> at most 4 tracks
    assert len(sel.boundaries) + 1 == 4


def test_merge_and_snap():
    m = sp.merge_candidates([C(100, 0.5), C(102, 0.9), C(110, 0.4)], 5)
    assert [(c.time, c.score) for c in m] == [(102, 0.9), (110, 0.4)]
    cands = [C(98, 0.3), C(103, 0.8), C(150, 0.9), C(300, 0.05)]
    out = sp.snap_to_candidates([100, 200, 301], cands, window=8)
    assert [t for t, _ in out] == [103, 200, 301]
    assert out[0][1].score == 0.8 and out[1][1] is None and out[2][1] is None


def test_selection_is_deterministic_on_ties():
    cands = [C(100, 0.8), C(110, 0.8), C(300, 0.8)]
    a = sp.select_boundaries(cands, 400, threshold=0.7, min_len=20, max_len=1000)
    b = sp.select_boundaries(list(reversed(cands)), 400, threshold=0.7, min_len=20, max_len=1000)
    assert times(a) == times(b)


# --------------------------------------------------------------------------- plans


def _plan(segments, duration=300.0):
    return sp.build_plan(input_info={"path": "/x.mp3", "duration": duration}, segments=segments,
                         options={}, tags={"album": "A"}, output={}, candidates=[C(50, 0.3)],
                         warnings=[])


def test_plan_round_trip():
    segs = [Segment(0, 100, "One", bpm=120.04, key="Am"),
            Segment(100, 220.5, "Two", confidence=0.91, source="detected",
                    signals={"silence": 1.0, "tempo": 0.2}),
            Segment(220.5, 300, "Three", confidence=0.75)]
    plan = json.loads(json.dumps(_plan(segs)))
    assert plan["track_count"] == 3
    assert plan["segments"][1]["boundary"]["fired"] == ["silence"]
    assert plan["candidates"][0]["time"] == 50
    back, warns = sp.segments_from_plan(plan, 300.0)
    assert not warns
    assert [(s.start, s.end, s.title) for s in back] == [(s.start, s.end, s.title) for s in segs]
    assert back[0].bpm == 120.0 and back[1].confidence == 0.91


def test_plan_edits_starts_are_authoritative():
    plan = json.loads(json.dumps(_plan([Segment(0, 100, "One"), Segment(100, 200, "Two"),
                                        Segment(200, 300, "Three")])))
    plan["segments"][1]["start"] = "1:45"  # moved later; stale `end` on segment 1 is ignored
    del plan["segments"][2]  # merge Three into Two
    segs, _ = sp.segments_from_plan(plan, 300.0)
    assert [(s.start, s.end) for s in segs] == [(0, 105), (105, 300)]


def test_plan_skip_and_gaps():
    plan = json.loads(json.dumps(_plan([Segment(0, 100, ""), Segment(100, 200, ""),
                                        Segment(200, 300, "")])))
    plan["segments"][1]["skip"] = True
    segs, _ = sp.segments_from_plan(plan, 300.0)
    assert [s.title for s in segs if not s.skip] == ["Track 01", "Track 02"]
    plan["allow_gaps"] = True
    plan["segments"][0]["end"] = 90
    segs, _ = sp.segments_from_plan(plan, 300.0)
    assert segs[0].end == 90


@pytest.mark.parametrize("mutate,msg", [
    (lambda p: p.update(segments=[]), "no segments"),
    (lambda p: p["segments"][1].update(start=10, ), None),
    (lambda p: p["segments"][2].update(start=50), "increasing"),
    (lambda p: p["segments"][2].update(start=999), "past the end"),
    (lambda p: p["segments"][0].pop("start"), "start"),
    (lambda p: p.update(version=99), "version"),
    (lambda p: [s.update(skip=True) for s in p["segments"]], "skipped"),
])
def test_plan_validation(mutate, msg):
    plan = json.loads(json.dumps(_plan([Segment(0, 100, "a"), Segment(100, 200, "b"),
                                        Segment(200, 300, "c")])))
    mutate(plan)
    if msg is None:
        sp.segments_from_plan(plan, 300.0)
    else:
        with pytest.raises(PlanError, match=msg):
            sp.segments_from_plan(plan, 300.0)


# --------------------------------------------------------------------------- options


def test_threshold_and_methods():
    assert split.threshold_for(0.5) == 0.7
    assert split.threshold_for(0) > split.threshold_for(1)
    assert split.parse_methods("auto") == list(sp.SIGNALS)
    assert split.parse_methods("novelty, silence") == ["silence", "timbre", "harmony"]
    with pytest.raises(split._Fail):
        split.parse_methods("magic")
    assert split.parse_weights(["tempo=0.9"]) == {"tempo": 0.9}
    with pytest.raises(split._Fail):
        split.parse_weights(["tempo=2"])


def test_output_names():
    segs = [Segment(0, 1, "A/B: c?"), Segment(1, 2, "x", skip=True), Segment(2, 3, "Two")]
    assert split.output_names(segs, ".mp3") == ["01 - A_B_ c_.mp3", "02 - Two.mp3"]


def _run(argv, capsys):
    code = cli.main(["split", *argv])
    out, err = capsys.readouterr()
    return code, out, err


def test_usage_errors(capsys, tmp_path):
    code, out, err = _run(["--json"], capsys)
    assert code == 2 and json.loads(out)["exit_code"] == 2 and "input file" in err
    code, _, err = _run(["x.mp3", "--min-length", "50", "--max-length", "40"], capsys)
    assert code == 2 and "--max-length" in err


def test_missing_ffmpeg(monkeypatch, capsys):
    monkeypatch.setattr(shutil, "which", lambda name: None)
    code, _, err = _run(["whatever.mp3"], capsys)
    assert code == 3 and "ffmpeg" in err


@needs_ffmpeg
def test_unreadable_input(tmp_path, capsys):
    code, _, err = _run([str(tmp_path / "missing.mp3")], capsys)
    assert code == 4 and "no such file" in err
    bad = tmp_path / "bad.mp3"
    bad.write_bytes(b"not audio at all" * 100)
    code, out, _ = _run([str(bad), "--json"], capsys)
    assert code == 4 and json.loads(out)["ok"] is False


# --------------------------------------------------------------------------- synthetic audio

GAP_SONGS = [(50, 120, 60, "saw"), (35, 92, 65, "square"), (60, 128, 57, "organ"),
             (40, 100, 62, "sine")]
MIX_SONGS = [(150, 120, 60, "saw"), (45, 92, 65, "square"), (200, 128, 57, "organ"),
             (120, 100, 62, "sine"), (160, 140, 67, "saw")]


@pytest.fixture(scope="module")
def synth():
    pytest.importorskip("numpy")
    if not HAVE_FFMPEG:
        pytest.skip("needs ffmpeg")
    from . import split_synth

    return split_synth


@pytest.fixture(scope="module")
def gap_album(synth, tmp_path_factory):
    audio, bounds = synth.album(GAP_SONGS, gap=2.0)
    path = tmp_path_factory.mktemp("gap") / "Gap Album.mp3"
    synth.write(path, audio, codec_args=["-b:a", "96k"])
    return path, bounds, len(audio) / synth.SR


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _plan_of(argv, capsys):
    code, out, err = _run([*argv, "--dry-run", "-q"], capsys)
    assert code == 0, err
    return json.loads(out)


def _starts(plan):
    return [s["start"] for s in plan["segments"][1:]]


def _assert_close(found, true, tol):
    assert len(found) == len(true), f"found {found}, expected {true}"
    for f, t in zip(found, true):
        assert abs(f - t) <= tol, f"found {found}, expected {true} (+-{tol}s)"


def test_silence_only_without_numpy(gap_album, capsys, monkeypatch):
    """The ffmpeg-only path: --method auto falls back to silence and still finds every gap."""
    path, bounds, _ = gap_album
    if HAVE_NUMPY:
        monkeypatch.setattr(split_detect, "AVAILABLE", False)
    plan = _plan_of([str(path)], capsys)
    _assert_close(_starts(plan), bounds, 0.3)
    assert plan["options"]["signals"] == ["silence"]
    assert any("silence detection only" in w for w in plan["warnings"])
    assert all(s["boundary"]["fired"] == ["silence"] for s in plan["segments"][1:])
    code, _, err = _run([str(path), "--method", "tempo", "--dry-run"], capsys)
    assert code == 3 and "librosa" in err


def test_cut_and_tag(gap_album, tmp_path, capsys):
    import mutagen

    path, bounds, total = gap_album
    before = _sha(path)
    out = tmp_path / "out"
    tl = tmp_path / "tracks.txt"
    tl.write_text("0:00 First\n0:49 Second\n1:31 Third\n2:27 Fourth\n")
    code, stdout, err = _run([str(path), "--method", "silence", "--tracklist", str(tl),
                              "--out", str(out), "--artist", "Synth", "--year", "2024",
                              "--json", "-q"], capsys)
    assert code == 0, err
    res = json.loads(stdout)
    assert res["ok"] and res["output"]["method"] == "copy"
    names = sorted(p.name for p in out.iterdir())
    assert names == ["01 - First.mp3", "02 - Second.mp3", "03 - Third.mp3", "04 - Fourth.mp3"]
    # timestamps were snapped to the real gaps
    _assert_close(_starts(res), bounds, 0.3)
    assert [s["boundary"]["source"] for s in res["segments"][1:]] == ["snapped"] * 3
    durs = [o["duration"] for o in res["outputs"]]
    for o in res["outputs"]:
        assert abs(o["duration"] - (o["end"] - o["start"])) < 0.1  # mp3 frame accuracy
    assert abs(sum(durs) - total) < 0.3
    t = mutagen.File(out / "03 - Third.mp3", easy=True)
    assert t["title"] == ["Third"] and t["tracknumber"] == ["3/4"]
    assert t["artist"] == ["Synth"] and t["album"] == ["Gap Album"] and t["date"] == ["2024"]
    assert _sha(path) == before  # input untouched

    # refuses to overwrite, then --overwrite works
    code, _, err = _run([str(path), "--method", "silence", "--out", str(out), "--tracklist",
                         str(tl), "-q"], capsys)
    assert code == 5 and "--overwrite" in err


def test_plan_file_edit_then_from_plan(gap_album, tmp_path, capsys):
    path, bounds, total = gap_album
    plan_path = tmp_path / "plan.json"
    plan = _plan_of([str(path), "--method", "silence", "--plan-file", str(plan_path)], capsys)
    assert plan.pop("ok") is True
    assert json.loads(plan_path.read_text()) == plan
    # agent edit: merge tracks 3+4, rename track 2, move boundary 2 by 1 s, re-encode to flac
    plan["segments"][1]["title"] = "Renamed"
    plan["segments"][2]["start"] = round(plan["segments"][2]["start"] + 1, 3)
    del plan["segments"][3]
    plan["output"]["format"] = "flac"
    plan["tags"]["album"] = "Edited"
    plan_path.write_text(json.dumps(plan))
    out = tmp_path / "cut"
    code, stdout, err = _run(["--from-plan", str(plan_path), "--out", str(out), "--json", "-q"],
                             capsys)
    assert code == 0, err
    res = json.loads(stdout)
    assert [o["title"] for o in res["outputs"]] == ["Track 01", "Renamed", "Track 03"]
    assert res["output"]["method"] == "reencode"
    ends = [o["end"] for o in res["outputs"]]
    assert ends[1] == pytest.approx(bounds[1] + 1, abs=0.3) and ends[2] == pytest.approx(total,
                                                                                         abs=0.1)
    for o in res["outputs"][:-1]:  # decode-side trim: sample accurate
        assert o["duration"] == pytest.approx(o["end"] - o["start"], abs=0.01)
    # ffprobe's mp3 duration estimate includes encoder padding, so the last one is a bit short
    assert res["outputs"][-1]["duration"] == pytest.approx(ends[2] - ends[1], abs=0.1)
    import mutagen

    t = mutagen.File(out / "02 - Renamed.flac")
    assert t["album"] == ["Edited"] and t["tracknumber"] == ["2/3"]


def test_lossless_input_is_cut_sample_exact(synth, tmp_path, capsys):
    audio, bounds = synth.album(GAP_SONGS[:2], gap=1.5)
    path = synth.write(tmp_path / "a.flac", audio)
    code, stdout, err = _run([str(path), "--method", "silence", "--json", "-q"], capsys)
    assert code == 0, err
    res = json.loads(stdout)
    assert res["output"]["method"] == "lossless" and res["output"]["ext"] == ".flac"
    assert (tmp_path / "a" / "01 - Track 01.flac").exists()  # default --out: next to input
    for o in res["outputs"]:
        assert o["duration"] == pytest.approx(o["end"] - o["start"], abs=0.001)


def test_dry_run_is_deterministic(gap_album, capsys):
    path, _, _ = gap_album
    a = _plan_of([str(path), "--method", "silence"], capsys)
    b = _plan_of([str(path), "--method", "silence"], capsys)
    assert a == b


# --- multi-signal detection (librosa)


@pytest.fixture(scope="module")
def mix_album(synth, tmp_path_factory):
    """No gaps at all: songs butt-joined, differing in tempo, key and timbre."""
    audio, bounds = synth.album(MIX_SONGS)
    path = tmp_path_factory.mktemp("mix") / "mix.mp3"
    return synth.write(path, audio, codec_args=["-b:a", "96k"]), bounds


@needs_analysis
def test_continuous_mix_auto(mix_album, capsys):
    path, bounds = mix_album
    plan = _plan_of([str(path)], capsys)
    _assert_close(_starts(plan), bounds, 2.0)
    for s in plan["segments"][1:]:
        assert "tempo" in s["boundary"]["fired"] and "silence" not in s["boundary"]["fired"]
        assert s["boundary"]["confidence"] >= 0.7
    bpms = [s["bpm"] for s in plan["segments"]]
    for got, (_, want, _, _) in zip(bpms, MIX_SONGS):
        assert got == pytest.approx(want, rel=0.04)
    assert plan["segments"][0]["key"] == "C"  # song 1 is in C major


@needs_analysis
def test_auto_on_gapped_album_is_deterministic(gap_album, capsys):
    path, bounds, _ = gap_album
    plan = _plan_of([str(path)], capsys)
    _assert_close(_starts(plan), bounds, 0.3)  # snapped to the middle of each gap
    for s in plan["segments"][1:]:
        assert {"silence", "dip"} <= set(s["boundary"]["fired"])
        assert s["boundary"]["confidence"] > 0.95
    assert plan == _plan_of([str(path)], capsys)


@needs_analysis
def test_crossfaded_mix(synth, tmp_path, capsys):
    audio, bounds = synth.album(MIX_SONGS[:4], crossfade=6.0)
    path = synth.write(tmp_path / "xfade.m4a", audio)
    plan = _plan_of([str(path)], capsys)
    _assert_close(_starts(plan), bounds, 3.0)


@needs_analysis
def test_tempo_only_change(synth, tmp_path, capsys):
    """Same instrument and key throughout; only the tempo changes."""
    songs = [(150, 120, 60, "saw"), (120, 96, 60, "saw"), (150, 132, 60, "saw")]
    audio, bounds = synth.album(songs)
    path = synth.write(tmp_path / "tempo.wav", audio)
    plan = _plan_of([str(path), "--method", "tempo"], capsys)
    _assert_close(_starts(plan), bounds, 2.0)
    assert all(s["boundary"]["fired"] == ["tempo"] for s in plan["segments"][1:])


@needs_analysis
def test_timbre_only_change_with_target(synth, tmp_path, capsys):
    """Same tempo; only instrument and key change. Section changes inside each song make
    novelty alone ambiguous, so steer with --target-tracks."""
    songs = [(150, 120, 60, "saw"), (120, 120, 63, "organ"), (150, 120, 58, "sine")]
    audio, bounds = synth.album(songs)
    path = synth.write(tmp_path / "timbre.flac", audio)
    plan = _plan_of([str(path), "--method", "novelty", "--target-tracks", "3"], capsys)
    _assert_close(_starts(plan), bounds, 5.0)


@needs_analysis
def test_titles_only_tracklist_sets_count(mix_album, tmp_path, capsys):
    path, bounds = mix_album
    tl = tmp_path / "titles.json"
    tl.write_text(json.dumps(["A", "B", "C", "D", "E"]))
    plan = _plan_of([str(path), "--tracklist", str(tl), "--sensitivity", "0"], capsys)
    assert [s["title"] for s in plan["segments"]] == ["A", "B", "C", "D", "E"]
    _assert_close(_starts(plan), bounds, 2.0)


def test_foote_novelty_peaks_at_change():
    np_ = pytest.importorskip("numpy")
    if not HAVE_NUMPY:
        pytest.skip("needs the analysis extra")
    rng = np_.random.default_rng(0)
    X = np_.concatenate([rng.normal(0, 0.1, (100, 8)) + 1, rng.normal(0, 0.1, (80, 8)) - 1])
    X[:, 1::2] *= -1
    nov = split_detect.foote_novelty(split_detect._unit_rows(X), 16)
    assert int(np_.argmax(nov)) == 100
    assert nov[:8].max() == 0 and nov[-8:].max() == 0  # edges suppressed


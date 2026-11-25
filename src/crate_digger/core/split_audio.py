"""ffmpeg/ffprobe/mutagen I/O for `crate split`: probe, silence detection, PCM decode, cut, tag.

Only needs ffmpeg + ffprobe on PATH (and mutagen, a core dependency) — no numpy.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass


class MissingDependency(RuntimeError):
    """A required external tool or optional Python package is missing (exit code 3)."""


class InputError(RuntimeError):
    """The input can't be read as audio (exit code 4)."""


class CutError(RuntimeError):
    """ffmpeg failed while writing a segment (exit code 1)."""


def require_ffmpeg() -> None:
    missing = [t for t in ("ffmpeg", "ffprobe") if not shutil.which(t)]
    if missing:
        raise MissingDependency(
            f"needs {' and '.join(missing)} on PATH "
            "(macOS: brew install ffmpeg; Debian/Ubuntu: sudo apt install ffmpeg)")


@dataclass
class AudioInfo:
    path: str
    duration: float
    format_name: str
    codec: str
    sample_rate: int
    channels: int
    bit_rate: int | None
    sample_fmt: str | None
    bits_per_raw_sample: int | None
    tags: dict[str, str]

    def to_dict(self) -> dict:
        st = os.stat(self.path)
        return {
            "path": self.path,
            "duration": round(self.duration, 3),
            "format": self.format_name,
            "codec": self.codec,
            "sample_rate": self.sample_rate,
            "channels": self.channels,
            "bit_rate": self.bit_rate,
            "size": st.st_size,
        }


def probe(path: str) -> AudioInfo:
    if not os.path.isfile(path):
        raise InputError(f"no such file: {path}")
    if not os.access(path, os.R_OK):
        raise InputError(f"can't read {path} (permission denied)")
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams",
         "-select_streams", "a", path],
        capture_output=True, text=True)
    if r.returncode != 0:
        raise InputError(f"ffprobe can't read {path}: {r.stderr.strip() or 'unknown error'}")
    data = json.loads(r.stdout or "{}")
    streams = data.get("streams") or []
    if not streams:
        raise InputError(f"{path} has no audio stream")
    s, fmt = streams[0], data.get("format") or {}
    duration = _float(fmt.get("duration")) or _float(s.get("duration"))
    if not duration or duration <= 0:
        raise InputError(f"can't determine the duration of {path}")
    tags = {k.lower(): v for k, v in {**(fmt.get("tags") or {}), **(s.get("tags") or {})}.items()}
    return AudioInfo(
        path=os.path.abspath(path),
        duration=duration,
        format_name=fmt.get("format_name", ""),
        codec=s.get("codec_name", ""),
        sample_rate=int(s.get("sample_rate") or 0),
        channels=int(s.get("channels") or 0),
        bit_rate=_int(s.get("bit_rate")) or _int(fmt.get("bit_rate")),
        sample_fmt=s.get("sample_fmt"),
        bits_per_raw_sample=_int(s.get("bits_per_raw_sample")),
        tags=tags,
    )


def _float(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


_SIL_START = re.compile(r"silence_start:\s*(-?[\d.]+)")
_SIL_END = re.compile(r"silence_end:\s*(-?[\d.]+)")


def detect_silence(path: str, noise_db: float, min_duration: float,
                   duration: float) -> list[tuple[float, float]]:
    """Silent intervals (start, end) from ffmpeg's silencedetect filter."""
    r = subprocess.run(
        ["ffmpeg", "-hide_banner", "-nostats", "-v", "info", "-i", path, "-vn",
         "-af", f"silencedetect=noise={noise_db}dB:d={min_duration}", "-f", "null", "-"],
        capture_output=True, text=True)
    if r.returncode != 0:
        raise InputError(f"ffmpeg can't decode {path}: {r.stderr.strip()[-500:]}")
    out, start = [], None
    for line in r.stderr.splitlines():
        if (m := _SIL_START.search(line)):
            start = max(0.0, float(m.group(1)))
        elif (m := _SIL_END.search(line)) and start is not None:
            out.append((start, min(float(m.group(1)), duration)))
            start = None
    if start is not None:
        out.append((start, duration))
    return out


def pcm_chunks(path: str, sample_rate: int, chunk_samples: int) -> Iterator[bytes]:
    """Decode to mono float32 little-endian PCM, yielding chunk_samples samples at a time."""
    proc = subprocess.Popen(
        ["ffmpeg", "-hide_banner", "-nostats", "-v", "error", "-i", path, "-vn",
         "-ac", "1", "-ar", str(sample_rate), "-f", "f32le", "-"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    want = chunk_samples * 4
    try:
        while True:
            buf = proc.stdout.read(want)
            if not buf:
                break
            while len(buf) < want:  # pipe reads can come back short
                more = proc.stdout.read(want - len(buf))
                if not more:
                    break
                buf += more
            yield buf[: len(buf) - len(buf) % 4]
    finally:
        proc.stdout.close()
        err = proc.stderr.read().decode(errors="replace")
        proc.stderr.close()
        rc = proc.wait()
    if rc != 0:
        raise InputError(f"ffmpeg can't decode {path}: {err.strip()[-500:]}")


# --------------------------------------------------------------------------- output formats

# --format NAME -> (extension, ffmpeg encoder args)
FORMATS = {
    "mp3": (".mp3", ["-c:a", "libmp3lame", "-q:a", "0"]),
    "m4a": (".m4a", ["-c:a", "aac", "-b:a", "256k"]),
    "aac": (".m4a", ["-c:a", "aac", "-b:a", "256k"]),
    "opus": (".opus", ["-c:a", "libopus", "-b:a", "160k"]),
    "ogg": (".ogg", ["-c:a", "libvorbis", "-q:a", "6"]),
    "flac": (".flac", ["-c:a", "flac"]),
    "alac": (".m4a", ["-c:a", "alac"]),
    "wav": (".wav", ["-c:a", "pcm_s16le"]),
}
# input codec -> (extension, how to cut without --format/--reencode)
_COPY = {"mp3": ".mp3", "aac": ".m4a", "opus": ".opus", "vorbis": ".ogg"}
_LOSSLESS = {"flac": (".flac", "flac"), "alac": (".m4a", "alac")}
_NATIVE_FORMAT = {"mp3": "mp3", "aac": "m4a", "opus": "opus", "vorbis": "ogg", "flac": "flac",
                  "alac": "alac"}


@dataclass
class OutputSpec:
    ext: str
    codec_args: list[str]
    method: str  # copy | lossless | reencode
    note: str | None = None

    def to_dict(self) -> dict:
        return {"ext": self.ext, "method": self.method, "codec_args": self.codec_args}


def choose_output(info: AudioInfo, fmt: str | None, reencode: bool,
                  bitrate: str | None = None) -> OutputSpec:
    """How to write segments.

    Default: stream copy for lossy inputs (mp3/aac/opus/vorbis), a sample-exact lossless
    re-encode for lossless ones (flac/alac/pcm). A real lossy re-encode happens only for
    --format to another codec, or --reencode.
    """
    codec = info.codec
    native = "wav" if codec.startswith("pcm_") else _NATIVE_FORMAT.get(codec)
    target = fmt or (native or "flac" if reencode else None)
    if target is None or (target == native and not reencode):
        if codec in _COPY:
            return OutputSpec(_COPY[codec], ["-c:a", "copy"], "copy")
        if codec in _LOSSLESS:
            ext, enc = _LOSSLESS[codec]
            return OutputSpec(ext, ["-c:a", enc], "lossless")
        if codec.startswith("pcm_"):
            return OutputSpec(".wav", ["-c:a", codec], "lossless")
        return OutputSpec(".flac", ["-c:a", "flac"], "lossless",
                          note=f"{codec} can't be stream-copied into a taggable file; "
                               "writing FLAC")
    ext, args = FORMATS[target]
    if target in ("flac", "alac", "wav"):
        if target == "wav" and codec.startswith("pcm_"):
            args = ["-c:a", codec]
        return OutputSpec(ext, list(args), "lossless" if _is_lossless(codec) else "reencode")
    rate = bitrate
    if rate is None and target == native and info.bit_rate:
        rate = f"{max(64, round(info.bit_rate / 1000))}k"  # same codec: keep the source rate
    if rate:
        args = [args[0], args[1], "-b:a", rate]
    return OutputSpec(ext, list(args), "reencode")


def _is_lossless(codec: str) -> bool:
    return codec in _LOSSLESS or codec.startswith("pcm_")


def cut(src: str, dst: str, start: float, end: float, spec: OutputSpec,
        fade_ms: float = 0.0) -> None:
    """Write [start, end) of src to dst. Writes to a temp name, then renames."""
    if os.path.abspath(src) == os.path.abspath(dst):
        raise CutError("refusing to overwrite the input file")
    dur = end - start
    tmp = dst + ".part" + spec.ext
    cmd = ["ffmpeg", "-hide_banner", "-nostats", "-v", "error", "-y"]
    if spec.method == "copy":
        cmd += ["-ss", f"{start:.6f}", "-i", src, "-t", f"{dur:.6f}"]
    else:
        # decode-side trim: sample-accurate
        cmd += ["-i", src]
    cmd += ["-map", "0:a:0", "-map_metadata", "-1", "-vn"]
    if spec.method != "copy":
        filters = [f"atrim=start={start:.6f}:end={end:.6f}", "asetpts=PTS-STARTPTS"]
        if fade_ms > 0:
            f = min(fade_ms / 1000, dur / 4)
            filters += [f"afade=t=in:d={f:.4f}", f"afade=t=out:st={max(0, dur - f):.6f}:d={f:.4f}"]
        cmd += ["-af", ",".join(filters)]
    cmd += spec.codec_args
    if spec.ext == ".m4a":
        cmd += ["-movflags", "+faststart"]
    if spec.ext == ".opus" or spec.ext == ".ogg":
        cmd += ["-f", "ogg" if spec.ext == ".ogg" else "opus"]
    cmd.append(tmp)
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        _rm(tmp)
        raise CutError(f"ffmpeg failed writing {os.path.basename(dst)}: {r.stderr.strip()[-800:]}")
    os.replace(tmp, dst)


def _rm(p):
    try:
        os.unlink(p)
    except FileNotFoundError:
        pass


def duration_of(path: str) -> float | None:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                        "-of", "default=nw=1:nk=1", path], capture_output=True, text=True)
    return _float(r.stdout.strip())


def write_tags(path: str, tags: dict[str, str]) -> None:
    """Write title/artist/album/albumartist/date/tracknumber with mutagen."""
    import mutagen

    tags = {k: v for k, v in tags.items() if v}
    if path.lower().endswith(".wav"):
        from mutagen.id3 import TALB, TDRC, TIT2, TPE1, TPE2, TRCK
        from mutagen.wave import WAVE

        w = WAVE(path)
        if w.tags is None:
            w.add_tags()
        frames = {"title": TIT2, "artist": TPE1, "album": TALB, "albumartist": TPE2,
                  "date": TDRC, "tracknumber": TRCK}
        for k, v in tags.items():
            if k in frames:
                w.tags.add(frames[k](encoding=3, text=[v]))
        w.save()
        return
    f = mutagen.File(path, easy=True)
    if f is None:
        raise CutError(f"mutagen can't open {path} for tagging")
    if f.tags is None:
        f.add_tags()
    for k, v in tags.items():
        f[k] = [v]
    f.save()

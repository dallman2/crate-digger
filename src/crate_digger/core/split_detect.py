"""Boundary signals for `crate split` (needs the `analysis` extra: librosa + numpy).

The audio is streamed from ffmpeg in 20 s chunks (mono, 24 kHz) so a one-hour album never sits
in memory as a waveform. Per 10 ms frame we keep RMS and an onset envelope; per 0.5 s block we
keep mean MFCCs (timbre), mean chroma (harmony/key) and power. From those:

  timbre, harmony  Foote novelty: a Gaussian-tapered checkerboard kernel slid along the
                   diagonal of the cosine self-similarity matrix (computed only in a band
                   around the diagonal, so memory is O(n * window)).
  tempo            the same change-point kernel over a local tempogram (autocorrelation of the
                   onset envelope in a 6 s window, lags for 40..240 BPM): fires where the
                   rhythm's periodicity changes, even with no gap or timbre change.
  dip              how far the level drops below its local (+-10 s) median.
  silence          from ffmpeg silencedetect (computed by the caller).

Each curve is scaled to 0..1 (by its 99th percentile, with an absolute floor so a homogeneous
input doesn't turn noise into peaks), smoothed, and combined with a weighted noisy-OR:
score = 1 - prod(1 - w_i * s_i). One strong signal (a real gap) is enough; several moderate
ones (tempo + timbre + harmony changing together in a DJ mix) reinforce each other.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from .split_plan import Candidate, merge_candidates

try:
    import librosa
    import numpy as np
    from scipy.ndimage import gaussian_filter1d, maximum_filter1d, median_filter

    AVAILABLE = True
except ImportError:  # pragma: no cover - exercised only without the extra
    AVAILABLE = False

SR = 24000
HOP = 240  # 100 frames/s
N_FFT = 2048
FPS = SR // HOP
BLOCK = 50  # frames per block (0.5 s)
BLOCK_SEC = BLOCK / FPS
CHUNK_SEC = 20
CTX = 8 * HOP  # samples of context on each side of a chunk

DEFAULT_WEIGHTS = {"silence": 0.95, "dip": 0.45, "tempo": 0.75, "timbre": 0.55, "harmony": 0.4}
# raw-novelty level treated as "full strength" at the least (see module docstring)
_ABS_FLOOR = {"timbre": 0.45, "harmony": 0.38, "tempo": 0.6}


@dataclass
class Features:
    duration: float
    rms: "np.ndarray"  # per frame
    onset: "np.ndarray"  # per frame
    mfcc: "np.ndarray"  # (blocks, 19)
    chroma: "np.ndarray"  # (blocks, 12)
    db: "np.ndarray"  # per block, dB


def extract_features(chunks: Iterable[bytes]) -> Features:
    """Frame/block features from a stream of mono float32 PCM chunks at SR."""
    rms_l, onset_l, mfcc_l, chroma_l, pow_l = [], [], [], [], []
    prev = np.zeros(CTX, dtype=np.float32)
    total = 0
    it = iter(chunks)
    cur = _f32(next(it, b""))
    while cur.size:
        nxt = _f32(next(it, b""))
        total += cur.size
        buf = np.concatenate([prev[-CTX:], cur, nxt[:CTX]])
        S = np.abs(librosa.stft(buf, n_fft=N_FFT, hop_length=HOP, center=True))
        n = -(-cur.size // HOP)
        sl = slice(CTX // HOP, CTX // HOP + n)
        power = S**2
        mel = librosa.feature.melspectrogram(S=power, sr=SR, n_mels=64)
        logmel = librosa.power_to_db(mel, ref=1.0, amin=1e-10, top_db=None)
        onset = np.maximum(0.0, np.diff(logmel, axis=1, prepend=logmel[:, :1])).mean(axis=0)
        mfcc = librosa.feature.mfcc(S=logmel, n_mfcc=20)[1:]
        chroma = librosa.feature.chroma_stft(S=power, sr=SR, n_fft=N_FFT, tuning=0.0)
        rms_l.append(librosa.feature.rms(S=S, frame_length=N_FFT)[0, sl])
        onset_l.append(onset[sl])
        mfcc_l.append(mfcc[:, sl])
        chroma_l.append(chroma[:, sl])
        pow_l.append(power[:, sl].mean(axis=0))
        prev = cur if cur.size >= CTX else np.concatenate([prev, cur])
        cur = nxt

    if not rms_l:
        raise ValueError("no audio decoded")
    rms = np.concatenate(rms_l).astype(np.float64)
    nb = -(-rms.size // BLOCK)

    def blocks(x):  # (dims, frames) -> (blocks, dims), mean per block
        pad = nb * BLOCK - x.shape[-1]
        x = np.pad(x, [(0, 0)] * (x.ndim - 1) + [(0, pad)], mode="edge")
        return x.reshape(*x.shape[:-1], nb, BLOCK).mean(axis=-1).T

    power = blocks(np.concatenate(pow_l)[None])[:, 0]
    return Features(
        duration=total / SR,
        rms=rms,
        onset=np.concatenate(onset_l).astype(np.float64),
        mfcc=blocks(np.concatenate(mfcc_l, axis=1)),
        chroma=blocks(np.concatenate(chroma_l, axis=1)),
        db=10 * np.log10(np.maximum(power, 1e-12)),
    )


def _f32(b: bytes):
    return np.frombuffer(b, dtype="<f4").astype(np.float32)


# --------------------------------------------------------------------------- novelty


def _unit_rows(X):
    X = X - X.mean(axis=0)
    sd = X.std(axis=0)
    X = X / np.where(sd > 1e-9, sd, 1.0)
    norm = np.linalg.norm(X, axis=1, keepdims=True)
    return X / np.where(norm > 1e-9, norm, 1.0)


def checkerboard(half: int):
    """Gaussian-tapered checkerboard kernel of size 2*half (Foote 2000)."""
    x = np.arange(-half, half) + 0.5
    g = np.exp(-0.5 * (x / (half / 2.0)) ** 2)
    sign = np.sign(x)
    return np.outer(g, g) * np.outer(sign, sign)


def foote_novelty(X, half: int):
    """Novelty at each block boundary i (between block i-1 and i), cosine similarity.

    Equivalent to correlating the kernel along the diagonal of the full self-similarity
    matrix, but computes only the 2*half-wide band (batched to bound memory). Near the ends
    the kernel is masked to the real audio (weighted mean similarity within each side minus
    across), so the start and end of the file don't read as changes.
    """
    n, d = X.shape
    if n < 4:
        return np.zeros(n)
    half = max(2, min(half, n // 2))
    K = checkerboard(half)
    Kp, Kn = np.maximum(K, 0), np.maximum(-K, 0)
    Kpn = np.stack([Kp.ravel(), Kn.ravel()], axis=1)
    P = np.pad(X, ((half, half), (0, 0)))
    valid = np.pad(np.ones(n), (half, half))
    out = np.empty(n)
    step = max(1, 12_000_000 // (4 * half * half))  # ~100 MB per batch
    for a in range(0, n, step):
        b = min(n, a + step)
        W = np.lib.stride_tricks.sliding_window_view(P[a: b + 2 * half - 1], 2 * half, axis=0)
        W = np.transpose(W, (0, 2, 1))  # (m, 2h, d)
        S = W @ np.transpose(W, (0, 2, 1))
        num = S.reshape(b - a, -1) @ Kpn  # (m, 2): kernel-weighted sums, one gemm
        v = np.lib.stride_tricks.sliding_window_view(valid[a: b + 2 * half - 1], 2 * half)
        den = np.stack([((v @ Kp) * v).sum(axis=1), ((v @ Kn) * v).sum(axis=1)], axis=1)
        num /= np.maximum(den, 1e-9)
        out[a:b] = num[:, 0] - num[:, 1]
    # with less than half a kernel of audio on one side the estimate is mostly noise
    edge = half // 2
    out[:edge] = 0.0
    out[n - edge:] = 0.0
    return np.maximum(out, 0.0)


def multiscale_novelty(X, half: int):
    """Geometric mean of novelty at `half` and `half/3` blocks.

    The long kernel averages over a verse+chorus on each side, so section changes inside a
    song score low there; the short one localizes the change. A song boundary scores high
    on both.
    """
    Xu = _unit_rows(X)
    return np.sqrt(foote_novelty(Xu, half) * foote_novelty(Xu, max(4, half // 3)))


def tempogram_blocks(onset, nb: int, window_sec: float = 6.0):
    """Per-block normalized autocorrelation of the onset envelope, lags for 40..240 BPM."""
    w = int(window_sec * FPS)
    lo, hi = int(60 * FPS / 240), int(60 * FPS / 40)
    pad = np.pad(onset, (w // 2, w // 2 + BLOCK))
    nfft = 1 << (2 * w - 1).bit_length()
    hann = np.hanning(w)
    out = np.empty((nb, hi - lo + 1))
    for a in range(0, nb, 512):
        b = min(nb, a + 512)
        idx = (np.arange(a, b) * BLOCK + BLOCK // 2)[:, None] + np.arange(w)[None, :]
        seg = pad[idx]
        seg = (seg - seg.mean(axis=1, keepdims=True)) * hann
        F = np.fft.rfft(seg, n=nfft, axis=1)
        ac = np.fft.irfft(np.abs(F) ** 2, n=nfft, axis=1)[:, : hi + 1]
        ac = ac / np.maximum(ac[:, :1], 1e-12)
        out[a:b] = ac[:, lo: hi + 1]
    return out


def bpm_from_tempogram(ac) -> float | None:
    """Tempo from a mean tempogram column: the strongest lag under a log-normal prior centred
    on 120 BPM (1 octave wide, as librosa does), refined by parabolic interpolation."""
    lo = int(60 * FPS / 240)
    lags = np.arange(lo, lo + ac.size)
    bpms = 60.0 * FPS / lags
    w = np.maximum(ac, 0) * np.exp(-0.5 * np.log2(bpms / 120.0) ** 2)
    i = int(np.argmax(w))
    if w[i] <= 0:
        return None
    lag = float(lags[i])
    if 0 < i < w.size - 1:
        y0, y1, y2 = w[i - 1], w[i], w[i + 1]
        d = y0 - 2 * y1 + y2
        if d < 0:
            lag += 0.5 * (y0 - y2) / d
    return 60.0 * FPS / lag


def _scale(x, floor):
    ref = max(float(np.percentile(x, 99)), floor)
    return np.clip(x / ref, 0.0, 1.0) if ref > 0 else np.zeros_like(x)


# --------------------------------------------------------------------------- scoring


@dataclass
class Analysis:
    features: Features
    curves: dict  # signal -> per-block 0..1 curve
    raw: dict  # signal -> unscaled novelty (diagnostics)
    score: "np.ndarray"
    candidates: list[Candidate]
    tempogram: "np.ndarray | None" = None

    def segment_stats(self, start: float, end: float) -> dict:
        """BPM and key estimate for [start, end)."""
        f = self.features
        from .analyzer import estimate_key_from_chroma

        ba, bb = int(start / BLOCK_SEC), max(int(start / BLOCK_SEC) + 1, int(end / BLOCK_SEC))
        bpm = None
        if self.tempogram is None:
            self.tempogram = tempogram_blocks(f.onset, f.db.size)
        if bb - ba >= 8 and f.onset[int(start * FPS): int(end * FPS)].std() > 1e-6:
            bpm = bpm_from_tempogram(self.tempogram[ba:bb].mean(axis=0))
        ch = f.chroma[ba:bb].mean(axis=0)
        key = None
        if np.isfinite(ch).all() and ch.std() > 1e-6:
            k, scale, _ = estimate_key_from_chroma(ch)
            key = k + ("m" if scale == "minor" else "")
        return {"bpm": bpm, "key": key}


def analyze(
    features: Features,
    silences: list[tuple[float, float]],
    *,
    signals: Iterable[str],
    window_sec: float = 30.0,
    merge_sec: float = 5.0,
    weights: dict[str, float] | None = None,
    min_score: float = 0.05,
) -> Analysis:
    """Score every block boundary and return the merged peak candidates."""
    signals = set(signals)
    w = {**DEFAULT_WEIGHTS, **(weights or {})}
    f = features
    nb = f.db.size
    half = max(4, int(round(window_sec / BLOCK_SEC)))
    curves = {}

    raw = {}
    tg = None
    if "timbre" in signals:
        raw["timbre"] = multiscale_novelty(f.mfcc, half)
    if "harmony" in signals:
        raw["harmony"] = multiscale_novelty(f.chroma, half)
    if "tempo" in signals:
        tg = tempogram_blocks(f.onset, nb)
        raw["tempo"] = multiscale_novelty(tg, half)
    for k, v in raw.items():
        curves[k] = _scale(v, _ABS_FLOOR[k])
    if "dip" in signals:
        ref = median_filter(f.db, size=int(20 / BLOCK_SEC) + 1, mode="nearest")
        # a dip "at boundary i" is the quieter of the two blocks around it
        db = np.minimum(f.db, np.concatenate([f.db[:1], f.db[:-1]]))
        curves["dip"] = np.clip((ref - db - 6.0) / 18.0, 0.0, 1.0)
    sil = np.zeros(nb)
    if "silence" in signals:
        for s, e in silences:
            if s <= 0.05 or e >= f.duration - 0.05:
                continue  # leading/trailing silence is not a boundary
            strength = min(1.0, ((e - s) / 1.0) ** 0.5)
            a, b = int(s / BLOCK_SEC), int(np.ceil(e / BLOCK_SEC)) + 1
            sil[a:b] = np.maximum(sil[a:b], strength)
        curves["silence"] = sil

    smooth = {k: np.clip(gaussian_filter1d(v, 2.0, mode="nearest"), 0, 1) if k != "silence"
              else v for k, v in curves.items()}
    keep = np.ones(nb)
    for k, v in smooth.items():
        keep *= 1.0 - w.get(k, 0.0) * v
    # relative to the best score the active signals could reach, so --method tempo alone
    # (or any subset) is judged on the same 0..1 scale as the full set
    score = (1.0 - keep) / max_score(w, smooth)

    # peaks: local maxima within +-merge/2, then merge clusters closer than merge_sec
    rad = max(1, int(round(merge_sec / 2 / BLOCK_SEC)))
    mx = maximum_filter1d(score, size=2 * rad + 1, mode="nearest")
    peaks = np.flatnonzero((score >= mx - 1e-12) & (score >= min_score))
    cands = []
    for i in peaks:
        lo, hi = max(0, i - 2), min(nb, i + 3)
        sig = {k: float(v[lo:hi].max()) for k, v in smooth.items()}
        t = _refine(i * BLOCK_SEC, silences, f, merge_sec)
        if 0 < t < f.duration:
            cands.append(Candidate(t, float(score[i]), sig))
    cands = merge_candidates(cands, merge_sec)
    return Analysis(f, curves, raw, score, cands, tg)


def max_score(weights: dict, signals: Iterable[str]) -> float:
    keep = 1.0
    for k in signals:
        keep *= 1.0 - weights.get(k, 0.0)
    return max(1.0 - keep, 1e-6)


def _refine(t: float, silences, f: Features, merge_sec: float) -> float:
    """Snap to the middle of a nearby gap, else to the quietest 10 ms frame within +-1 s."""
    near = [(abs((s + e) / 2 - t), (s + e) / 2) for s, e in silences
            if s - merge_sec <= t <= e + merge_sec and s > 0.05 and e < f.duration - 0.05]
    if near:
        return round(min(near)[1], 3)
    a, b = max(0, int((t - 1) * FPS)), min(f.rms.size, int((t + 1) * FPS) + 1)
    if b <= a:
        return round(t, 3)
    return round((a + int(np.argmin(f.rms[a:b]))) / FPS, 3)

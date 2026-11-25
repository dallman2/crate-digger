"""Synthetic "albums" for `crate split` tests: songs with distinct tempo, key and timbre."""

import subprocess

import numpy as np

SR = 22050
MAJOR = [0, 2, 4, 5, 7, 9, 11]


def _tone(f, n, harmonics, sr=SR):
    t = np.arange(n) / sr
    return sum(a * np.sin(2 * np.pi * f * (k + 1) * t) for k, a in enumerate(harmonics))


def song(duration, bpm, root_midi, timbre, seed, sr=SR, level=0.5):
    """A loop-based song: kick/hat at `bpm`, a pad + bass cycling I-V-vi-IV every 2 bars, and
    verse/chorus sections every 8 bars where the chorus adds a lead line and a busier hat
    (so there's realistic in-song variation, not just change at the boundaries)."""
    rng = np.random.default_rng(seed)
    n = int(duration * sr)
    out = np.zeros(n)
    beat = 60.0 / bpm
    # drums
    kick_n = int(0.12 * sr)
    kt = np.arange(kick_n) / sr
    kick = np.sin(2 * np.pi * (50 + 80 * np.exp(-kt * 30)) * kt) * np.exp(-kt * 25)
    hat_n = int(0.03 * sr)
    hat = rng.standard_normal(hat_n) * np.exp(-np.arange(hat_n) / (0.006 * sr)) * 0.25
    t = 0.0
    k = 0
    while t < duration:
        i = int(t * sr)
        if k % 2 == 0:
            seg = kick[: n - i]
            out[i: i + seg.size] += seg
        seg = hat[: n - i]
        out[i: i + seg.size] += seg
        t += beat / 2
        k += 1
    # harmony
    harm = {"saw": [1, 1 / 2, 1 / 3, 1 / 4, 1 / 5, 1 / 6],
            "square": [1, 0, 1 / 3, 0, 1 / 5, 0, 1 / 7],
            "sine": [1, 0.1],
            "organ": [1, 0.8, 0.0, 0.6, 0.0, 0.0, 0.4]}[timbre]
    prog = [0, 4, 5, 3]  # scale degrees I V vi IV
    bar = 4 * beat
    c = 0
    t = 0.0
    while t < duration:
        i, j = int(t * sr), min(n, int((t + 2 * bar) * sr))
        deg = prog[c % 4]
        notes = [MAJOR[(deg + d) % 7] + 12 * ((deg + d) // 7) for d in (0, 2, 4)]
        m = j - i
        env = np.minimum(1, np.minimum(np.arange(m), m - np.arange(m)) / (0.02 * sr))
        chord = sum(_tone(440 * 2 ** ((root_midi + x - 69) / 12), m, harm) for x in notes)
        bass = _tone(440 * 2 ** ((root_midi + notes[0] - 69 - 24) / 12), m, [1, 0.3])
        out[i:j] += (0.12 * chord + 0.25 * bass) * env
        if (c // 4) % 2 == 1:  # "chorus": add a lead an octave up
            out[i:j] += 0.08 * _tone(440 * 2 ** ((root_midi + notes[2] - 57) / 12), m, harm) * env
        t += 2 * bar
        c += 1
    # fade the edges a little so cuts between songs look like a mastered album
    f = int(0.3 * sr)
    out[:f] *= np.linspace(0, 1, f)
    out[-f:] *= np.linspace(1, 0, f)
    return level * out / (np.abs(out).max() + 1e-9)


def album(songs, gap=0.0, crossfade=0.0, sr=SR):
    """Concatenate songs [(duration, bpm, root, timbre)], with silent gaps or crossfades.
    Returns (audio, true boundary times)."""
    bounds = []
    out = np.zeros(0)
    for k, (d, bpm, root, timbre) in enumerate(songs):
        s = song(d, bpm, root, timbre, seed=k)
        if k:
            if crossfade:
                x = int(crossfade * sr)
                fade = np.linspace(0, 1, x)
                out[-x:] = out[-x:] * (1 - fade) + s[:x] * fade
                s = s[x:]
                bounds.append(len(out) / sr - crossfade / 2)
            else:
                g = np.zeros(int(gap * sr))
                out = np.concatenate([out, g])
                bounds.append(len(out) / sr - gap / 2)
        out = np.concatenate([out, s])
    return out.astype(np.float32), bounds


def write(path, audio, sr=SR, codec_args=()):
    """Encode mono float32 audio with ffmpeg (format from the extension)."""
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "f32le", "-ar", str(sr), "-ac", "1",
                    "-i", "-", *codec_args, str(path)], input=audio.tobytes(), check=True)
    return path

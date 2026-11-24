# Crate-Digger

A set of CLI tools for building and repairing a music library, under one command: `crate`.

| Command | What it does |
|---------|--------------|
| `crate tag <dir>` | Identify tracks by acoustic fingerprint and write title/artist/album/BPM/key tags |
| `crate ytm <playlist>` | Download a YouTube Music playlist as a tagged album of 256 kbps `.m4a` files |
| `crate soundcloud <url>` | Download a SoundCloud track or set as tagged audio files |
| `crate takeout-tags <dir>` | Fill empty tags from Google Takeout's `music uploads metadata.csv` |
| `crate rekordbox relocate <dir>` | Point missing Rekordbox tracks at re-downloaded files |
| `crate inspect <file>...` | Show a file's length, bitrate, cover art and tags |

`crate-digger` is an alias for `crate`, and `crate-digger <dir>` still means `crate tag <dir>`.
Run `crate <command> --help` for options. See [Other commands](#other-commands) below.

## `crate tag` features

Music metadata reconstruction using acoustic fingerprinting. Designed for restoring metadata to music libraries exported from Google Takeout or other sources with corrupted/missing tags.

- **Acoustic Fingerprinting**: Identifies tracks by their audio content, not unreliable metadata
- **MusicBrainz Integration**: Fetches high-quality metadata (title, artist, album, year, genre)
- **BPM & Key Detection**: Extracts DJ-friendly BPM and musical key (Camelot/OpenKey/Musical notation)
- **Rekordbox Ready**: Writes tags in formats compatible with DJ software
- **Google Takeout Support**: Falls back to companion JSON files when fingerprinting fails
- **Resumable**: SQLite cache tracks progress; interrupt anytime and resume later
- **Parallel Processing**: Fingerprinting and analysis run on multiple cores
- **Safe**: Atomic writes prevent corruption; optional backups

## Installation

### Prerequisites

1. **Python 3.10+**

2. **Chromaprint** (required for fingerprinting):
   ```bash
   # macOS
   brew install chromaprint

   # Ubuntu/Debian
   sudo apt install libchromaprint-tools

   # Verify installation
   fpcalc -version
   ```

3. **AcoustID API Key** (free):
   - Register at https://acoustid.org/new-application
   - You'll receive a key like `ZX40VCueCl`

### Install Crate-Digger

```bash
# Using uv (recommended)
uv pip install crate-digger

# Or using pip
pip install crate-digger

# Optional: Install Essentia for BPM/key analysis
pip install essentia
```

### Development Install

```bash
git clone https://github.com/dallman2/crate-digger.git
cd crate-digger
uv sync --all-extras

# Put an editable `crate` on your PATH (repo edits take effect immediately)
uv tool install -e '.[all]'
```

### Optional extras

| Extra | Needed for |
|-------|-----------|
| `analysis` | BPM/key detection in `crate tag` (librosa) |
| `ytm` | `crate ytm` (ytmusicapi; also `brew install yt-dlp ffmpeg`) |
| `rekordbox` | `crate rekordbox` (pyrekordbox) |
| `all` | everything above |

## Quick Start

### 1. Set up your API key

Choose one method:

```bash
# Option A: Environment variable
export ACOUSTID_API_KEY="your-key-here"

# Option B: Config file
crate tag --init-config
# Then edit ~/.config/crate-digger/config.toml
```

### 2. Test with a sample

```bash
# Process 50 random files without modifying anything
crate tag --sample 50 --dry-run ~/Music
```

### 3. Process your library

```bash
# Full processing
crate tag ~/Music

# With file renaming
crate tag --rename ~/Music

# Resume interrupted processing
crate tag --resume ~/Music
```

## Usage

```
crate tag [OPTIONS] <input_directory>

Options:
  --api-key TEXT          AcoustID API key
  --output-dir PATH       Output directory (default: in-place)
  --cache-dir PATH        Cache location (default: .crate-digger/)
  --dry-run               Report changes without modifying files
  --key-format TEXT       camelot|openkey|musical (default: camelot)
  --confidence FLOAT      Minimum match score 0.0-1.0 (default: 0.7)
  --quarantine PATH       Directory for low-confidence files
  --rename                Rename files to "{Artist} - {Title}" format
  --backup                Keep .bak copies of originals
  --fp-workers INT        Fingerprint workers (default: 8)
  --analysis-workers INT  BPM/key workers (default: 4)
  --resume                Resume from checkpoint
  --reset                 Clear cache and restart
  --sample INT            Process N random files only
  --seed INT              Random seed for reproducibility
  --verbose, -v           Detailed output
  --quiet, -q             Minimal output
  --report PATH           Write CSV report
  --init-config           Create default config file
```

## Examples

### Test the pipeline

```bash
# Quick test with 50 random files
crate tag --sample 50 --dry-run ~/Music

# Reproducible test (same files each time)
crate tag --sample 50 --seed 42 --dry-run ~/Music
```

### Process Google Takeout export

```bash
# Google Takeout creates JSON files alongside audio
# Crate-digger uses these as fallback metadata
crate tag ~/Downloads/Takeout/Google\ Play\ Music/
```

### DJ library preparation

```bash
# Full processing with Camelot keys and file renaming
crate tag \
  --key-format camelot \
  --rename \
  --confidence 0.8 \
  --quarantine ~/Music/review \
  ~/Music/DJ
```

### Large library (70GB+)

```bash
# First run: expect 3-4 hours (rate limited by MusicBrainz API)
crate tag ~/Music

# If interrupted, resume:
crate tag --resume ~/Music

# Subsequent runs are fast (cache hits)
crate tag ~/Music  # Near-instant for unchanged files
```

## Configuration

Create a config file:

```bash
crate tag --init-config
```

Edit `~/.config/crate-digger/config.toml`:

```toml
[acoustid]
api_key = "your-key-here"

[defaults]
key_format = "camelot"
confidence_threshold = 0.7
rename_files = false
backup = false

[workers]
fingerprint = 8
analysis = 4
```

## How It Works

### Pipeline Stages

1. **Scan**: Find audio files (MP3, FLAC, M4A, AAC, WAV)
2. **Fingerprint**: Generate acoustic fingerprints using Chromaprint (parallel)
3. **Identify**: Match fingerprints via AcoustID API (rate limited: 3/sec)
4. **Enrich**: Fetch metadata from MusicBrainz (rate limited: 1/sec)
5. **Analyze**: Extract BPM and key using Essentia (parallel)
6. **Tag**: Write metadata to files using Mutagen (atomic writes)

### Rate Limits

| API | Rate Limit | Time for 10K tracks |
|-----|------------|---------------------|
| AcoustID | 3 req/sec | ~56 minutes |
| MusicBrainz | 1 req/sec | ~2.8 hours |

MusicBrainz is the bottleneck. The pipeline overlaps local processing (fingerprinting, analysis) with API calls to maximize throughput.

### Caching

All results are cached in SQLite (`.crate-digger/cache.db`):
- Fingerprints (never re-computed for unchanged files)
- API responses (never re-fetched)
- Processing state (resume from exact point)

## Supported Formats

| Format | Read | Write | Notes |
|--------|------|-------|-------|
| MP3 | ✓ | ✓ | ID3v2.4 tags |
| FLAC | ✓ | ✓ | Vorbis comments |
| M4A/AAC | ✓ | ✓ | MP4 atoms |
| WAV | ✓ | - | Fingerprint only |
| OGG | ✓ | - | Fingerprint only |

## Key Formats

| Format | Example | Description |
|--------|---------|-------------|
| Camelot | 8A, 11B | Standard DJ notation |
| Open Key | 1m, 4d | Alternative DJ notation |
| Musical | Am, F# | Standard music notation |

## Troubleshooting

### "fpcalc not found"

Install Chromaprint:
```bash
# macOS
brew install chromaprint

# Ubuntu/Debian  
sudo apt install libchromaprint-tools
```

### "No AcoustID API key found"

Get a free key at https://acoustid.org/new-application, then:
```bash
export ACOUSTID_API_KEY="your-key"
# or
crate tag --init-config  # Then edit the config file
```

### "Essentia not available"

BPM/key analysis is optional. Install Essentia:
```bash
pip install essentia
```

### Low confidence matches

Files with AcoustID score < 0.7 are moved to quarantine. Adjust threshold:
```bash
crate tag --confidence 0.5 ~/Music  # More lenient
```

## Other commands

### `crate ytm`: YouTube Music playlists

```bash
crate ytm "https://music.youtube.com/playlist?list=PL..."
crate ytm PL... --browser safari --keep-albums --album "Late Night"
```

- Saves to `~/Music/YouTube Music/<playlist title>/` as `NN - Artist - Title.m4a`, tagged as one
  compilation album (track numbers, album artist "Various Artists", cover art). `--keep-albums`
  keeps each song's real album instead.
- Reads your login from the browser's cookies (`--browser`, default `chrome`), so log into
  music.youtube.com there first. Premium accounts get 256 kbps AAC; free accounts about 128 kbps.
  On macOS you get one Keychain prompt per run; choose **Always Allow** to stop it.
- Playlists often contain dead video IDs that YouTube Music quietly replaces with another copy of
  the song. `crate ytm` gets the playable IDs from YouTube Music's API, so those tracks still download.
- Re-running only fetches tracks you don't already have (tracked in `.archive.txt`).
- Public and unlisted playlists only.

### `crate soundcloud`: SoundCloud tracks and sets

```bash
crate soundcloud https://soundcloud.com/artist/sets/some-album
crate soundcloud https://soundcloud.com/artist/track --out ~/Music/new
```

- Accepts a track, set (playlist/album) or artist URL, including `on.soundcloud.com` share links.
  Needs `yt-dlp` and `ffmpeg` on PATH (`brew install yt-dlp ffmpeg`).
- Saves to `~/Music/SoundCloud/<set title>/`. Sets get `NN - Artist - Title` names, track numbers
  and the set title as album; `--keep-albums` leaves each track's own album tag alone.
- Audio is kept in SoundCloud's native format (no re-encode). Pass `--browser chrome` to use your
  login cookies for Go+ quality.
- Re-running only fetches tracks you don't already have (tracked in `.archive.txt`).
- Public and unlisted tracks only.

Then run `crate tag` on the folder to add BPM/key, and `crate rekordbox` to get it into Rekordbox.

### `crate takeout-tags`: Google Takeout CSV

```bash
crate takeout-tags ~/Music/Takeout            # dry run: report only
crate takeout-tags ~/Music/Takeout --apply    # write tags, log changes to JSON
```

Matches files to rows of `music uploads metadata.csv` by title-derived filename and duration.
Only empty tags are filled.

### `crate rekordbox relocate`

```bash
crate rekordbox relocate ~/Music/Takeout                  # dry run
crate rekordbox relocate ~/Music/Takeout --deleted gone.txt --apply
```

Rekordbox must be closed. `--apply` backs up `~/Library/Pioneer/rekordbox` first.

### Adding a command

Create `src/crate_digger/commands/<name>.py` defining `NAME`, `HELP`, `add_arguments(parser)`
and `run(args) -> int`, then add it to `COMMANDS` in `commands/__init__.py`. Shared library code
lives in `src/crate_digger/core/`.

## License

MIT

## Credits

- [AcoustID](https://acoustid.org/) - Audio fingerprinting service
- [MusicBrainz](https://musicbrainz.org/) - Open music database
- [Chromaprint](https://acoustid.org/chromaprint) - Fingerprint algorithm
- [Essentia](https://essentia.upf.edu/) - Audio analysis library
- [Mutagen](https://mutagen.readthedocs.io/) - Audio metadata library

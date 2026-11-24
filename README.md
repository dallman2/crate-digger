# Crate-Digger

Music metadata reconstruction tool using acoustic fingerprinting. Designed for restoring metadata to music libraries exported from Google Takeout or other sources with corrupted/missing tags.

## Features

- **Acoustic Fingerprinting**: Identifies tracks by their audio content, not unreliable metadata
- **MusicBrainz Integration**: Fetches high-quality metadata (title, artist, album, year, genre)
- **BPM & Key Detection**: Extracts DJ-friendly BPM and musical key (Camelot/OpenKey/Musical notation)
- **Rekordbox Ready**: Writes tags in formats compatible with DJ software
- **Link Ingest**: Download from YouTube, YouTube Music and SoundCloud links (tracks, playlists, sets) with `--url`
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
uv sync
```

## Quick Start

### 1. Set up your API key

Choose one method:

```bash
# Option A: Environment variable
export ACOUSTID_API_KEY="your-key-here"

# Option B: Config file
crate-digger --init-config
# Then edit ~/.config/crate-digger/config.toml
```

### 2. Test with a sample

```bash
# Process 50 random files without modifying anything
crate-digger --sample 50 --dry-run ~/Music
```

### 3. Process your library

```bash
# Full processing
crate-digger ~/Music

# With file renaming
crate-digger --rename ~/Music

# Resume interrupted processing
crate-digger --resume ~/Music
```

## Usage

```
crate-digger [OPTIONS] <input_directory>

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
  --url URL               Download from a YouTube/YouTube Music/SoundCloud link first (repeatable)
  --init-config           Create default config file
```

## Examples

### Test the pipeline

```bash
# Quick test with 50 random files
crate-digger --sample 50 --dry-run ~/Music

# Reproducible test (same files each time)
crate-digger --sample 50 --seed 42 --dry-run ~/Music
```

### Download from links

Requires `ffmpeg` on your PATH (`yt-dlp` is installed as a dependency).

```bash
# Download, then fingerprint/tag the results (saved to ./crate-digger-downloads by default)
crate-digger --url https://soundcloud.com/artist/some-set
crate-digger --url https://music.youtube.com/playlist?list=... ~/Music/new
```

Audio is saved as MP3 (V0). Only use this for content you have the right to download.

### Process Google Takeout export

```bash
# Google Takeout creates JSON files alongside audio
# Crate-digger uses these as fallback metadata
crate-digger ~/Downloads/Takeout/Google\ Play\ Music/
```

### DJ library preparation

```bash
# Full processing with Camelot keys and file renaming
crate-digger \
  --key-format camelot \
  --rename \
  --confidence 0.8 \
  --quarantine ~/Music/review \
  ~/Music/DJ
```

### Large library (70GB+)

```bash
# First run: expect 3-4 hours (rate limited by MusicBrainz API)
crate-digger ~/Music

# If interrupted, resume:
crate-digger --resume ~/Music

# Subsequent runs are fast (cache hits)
crate-digger ~/Music  # Near-instant for unchanged files
```

## Configuration

Create a config file:

```bash
crate-digger --init-config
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
crate-digger --init-config  # Then edit the config file
```

### "Essentia not available"

BPM/key analysis is optional. Install Essentia:
```bash
pip install essentia
```

### Low confidence matches

Files with AcoustID score < 0.7 are moved to quarantine. Adjust threshold:
```bash
crate-digger --confidence 0.5 ~/Music  # More lenient
```

## License

MIT

## Credits

- [AcoustID](https://acoustid.org/) - Audio fingerprinting service
- [MusicBrainz](https://musicbrainz.org/) - Open music database
- [Chromaprint](https://acoustid.org/chromaprint) - Fingerprint algorithm
- [Essentia](https://essentia.upf.edu/) - Audio analysis library
- [Mutagen](https://mutagen.readthedocs.io/) - Audio metadata library

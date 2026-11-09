This document serves as a technical specification and execution roadmap for automating the restoration and enrichment of a music library exported via Google Takeout. The goal is a Rekordbox-ready library with verified metadata, BPM, and musical key information.

---

# Project: Crate-Fixer (Music Metadata Reconstruction)

## 1. Executive Summary

Google Takeout often delivers music files with stripped, incorrect, or "fucked up" metadata, often delegating information to external JSON files. This project aims to build a Python-based pipeline that ignores existing (unreliable) tags in favor of **Acoustic Fingerprinting** to identify tracks, followed by local audio analysis for DJ-specific attributes (BPM/Key).

## 2. Technical Architecture

The system follows a four-stage pipeline to ensure data integrity.

### Stage 1: Identification (Acoustic Fingerprinting)

* **Mechanism:** Convert the first 60 seconds of audio into a mathematical signature.
* **Tools:** `fpcalc` (Chromaprint) via the `pyacoustid` wrapper.
* **Justification:** Metadata (ID3 tags) and filenames are unreliable. Fingerprinting identifies the "sonic DNA," matching it against the **AcoustID** and **MusicBrainz** databases regardless of file state.

### Stage 2: Enrichment (Global Database Sync)

* **Mechanism:** Query the MusicBrainz API using the `Recording ID` obtained in Stage 1.
* **Data Points:** Official Title, Artist, Album, Release Year, Genre, and Cover Art.
* **Justification:** MusicBrainz provides standardized, high-quality data that prevents "Duplicate Artist" issues in library software caused by slight naming variations (e.g., "Daft Punk" vs "Daft Punk feat. Pharrell").

### Stage 3: Analysis (BPM & Key Extraction)

* **Mechanism:** Local signal processing of the audio file.
* **Tools:** `Essentia` (Standard/MusicExtractor) or `Librosa`.
* **Justification:** Rekordbox can analyze files, but pre-tagging files with **BPM** and **Initial Key** (using the Open Key or Camelot scale) ensures cross-platform compatibility and immediate usability in any DJ software.

### Stage 4: Writing & Organization

* **Mechanism:** Write data back to files and rename physical files.
* **Tools:** `Mutagen`.
* **Standards:** * MP3: ID3v2.4 (UTF-8 support).
* FLAC: Vorbis Comments.


* **Renaming Convention:** `{Artist} - {Title} ({BPM} - {Key}).{ext}`.

---

## 3. Recommended Tech Stack

| Component | Recommendation | Justification |
| --- | --- | --- |
| **Runtime** | Python 3.10+ | Robust ecosystem for audio DSP and API clients. |
| **Package Mgr** | `uv` | Speed; handles complex dependencies like Essentia efficiently. |
| **Fingerprinter** | `AcoustID` / `fpcalc` | The industry standard for open-source audio ID. |
| **Analysis** | `Essentia` | High accuracy for BPM and musical key detection. |
| **Tagging** | `Mutagen` | Low-level access to all audio formats (MP3, FLAC, M4A). |

---

## 4. Execution Roadmap for the Agent

### Phase 1: Environment Parity

1. Ensure `fpcalc` is installed and available in the system `$PATH`.
2. Initialize a virtual environment and install dependencies: `pyacoustid`, `mutagen`, `requests`, and `essentia`.

### Phase 2: The Identification Script

1. **Scanner:** Walk the directory tree, filtering for audio extensions.
2. **Fingerprinter:** Generate fingerprints and hit the AcoustID API.
3. **JSON Fallback:** If fingerprinting fails, parse the `.json` files provided by Google Takeout as a secondary "hint" for a text-based search.

### Phase 3: The Analysis Script

1. Load the audio file into Essentia.
2. Run the `RhythmExtractor2013` (for BPM) and `KeyExtractor` (for musical scale).
3. Convert the musical key to the user's preferred format (e.g., "1A", "4B" or "Am").

### Phase 4: Verification & Safety

1. **Dry Run Mode:** Generate a CSV log of all proposed changes without modifying files.
2. **Quarantine:** Move files with low confidence scores (AcoustID score < 0.7) to a `/manual_review` folder.
3. **Atomic Writing:** Write tags to a temporary copy of the file first to prevent corruption during the tagging process.

---

## 5. Rekordbox Specific Constraints

* **BPM Field:** Must be a float or integer in the `TBP` (BPM) frame.
* **Key Field:** Use the `TKEY` frame.
* **Comments:** Write the MusicBrainz Recording ID into the `COMM` field for future re-syncing if needed.

---

**Would you like me to generate a `requirements.txt` or a `pyproject.toml` file to ensure all these libraries are locked to the right versions for your local setup?**
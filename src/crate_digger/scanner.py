"""Directory scanner for audio files with Google Takeout JSON fallback."""

import json
import random
from pathlib import Path
from typing import Any, Iterator

# Supported audio extensions
AUDIO_EXTENSIONS = {".mp3", ".flac", ".m4a", ".aac", ".wav", ".ogg", ".wma"}


def is_audio_file(path: Path) -> bool:
    """Check if a file is a supported audio file."""
    return path.suffix.lower() in AUDIO_EXTENSIONS


def find_takeout_json(audio_path: Path) -> Path | None:
    """Find the Google Takeout JSON metadata file for an audio file.

    Google Takeout creates JSON files with the same name as the audio file,
    e.g., "Song.mp3" -> "Song.mp3.json"
    """
    json_path = audio_path.with_suffix(audio_path.suffix + ".json")
    if json_path.exists():
        return json_path
    return None


def parse_takeout_json(json_path: Path) -> dict[str, Any] | None:
    """Parse Google Takeout metadata JSON file.

    Returns normalized metadata dict or None if parsing fails.
    """
    try:
        with open(json_path, "r", encoding="utf-8") as f:
            data = json.load(f)

        # Normalize common Google Takeout fields
        metadata: dict[str, Any] = {}

        # Title - try various field names
        for key in ["title", "Title", "name", "Name"]:
            if key in data:
                metadata["title"] = data[key]
                break

        # Artist
        for key in ["artist", "Artist", "albumArtist", "album_artist"]:
            if key in data:
                metadata["artist"] = data[key]
                break

        # Album
        for key in ["album", "Album"]:
            if key in data:
                metadata["album"] = data[key]
                break

        # Year/Date
        for key in ["year", "Year", "date", "Date", "releaseDate", "release_date"]:
            if key in data:
                value = data[key]
                if isinstance(value, int):
                    metadata["year"] = value
                elif isinstance(value, str):
                    # Try to extract year from date string
                    try:
                        metadata["year"] = int(value[:4])
                    except (ValueError, IndexError):
                        pass
                break

        # Genre
        for key in ["genre", "Genre", "genres", "Genres"]:
            if key in data:
                value = data[key]
                if isinstance(value, list):
                    metadata["genre"] = value[0] if value else None
                else:
                    metadata["genre"] = value
                break

        # Store raw data for reference
        metadata["_raw"] = data

        return metadata if metadata else None

    except (json.JSONDecodeError, OSError, KeyError):
        return None


def scan_directory(
    directory: Path,
    recursive: bool = True,
) -> Iterator[tuple[Path, dict[str, Any] | None]]:
    """Scan directory for audio files.

    Yields tuples of (audio_path, takeout_metadata).
    takeout_metadata is None if no Google Takeout JSON was found.
    """
    if not directory.exists():
        raise FileNotFoundError(f"Directory not found: {directory}")

    if not directory.is_dir():
        raise NotADirectoryError(f"Not a directory: {directory}")

    if recursive:
        files = directory.rglob("*")
    else:
        files = directory.glob("*")

    for path in files:
        if not path.is_file():
            continue

        if not is_audio_file(path):
            continue

        # Look for accompanying Google Takeout JSON
        json_path = find_takeout_json(path)
        takeout_metadata = None
        if json_path:
            takeout_metadata = parse_takeout_json(json_path)

        yield path, takeout_metadata


def scan_directory_list(
    directory: Path,
    recursive: bool = True,
) -> list[tuple[Path, dict[str, Any] | None]]:
    """Scan directory and return list of all audio files.

    More memory than generator but needed for random sampling.
    """
    return list(scan_directory(directory, recursive))


def sample_files(
    files: list[tuple[Path, dict[str, Any] | None]],
    n: int,
    seed: int | None = None,
) -> list[tuple[Path, dict[str, Any] | None]]:
    """Randomly sample n files from the list.

    Args:
        files: List of (path, metadata) tuples
        n: Number of files to sample
        seed: Random seed for reproducibility

    Returns:
        List of n randomly selected files
    """
    if n >= len(files):
        return files

    rng = random.Random(seed)
    return rng.sample(files, n)


def filter_by_extensions(
    files: list[tuple[Path, dict[str, Any] | None]],
    extensions: set[str],
) -> list[tuple[Path, dict[str, Any] | None]]:
    """Filter files by extension."""
    return [(p, m) for p, m in files if p.suffix.lower() in extensions]


def count_by_extension(
    files: list[tuple[Path, dict[str, Any] | None]],
) -> dict[str, int]:
    """Count files by extension."""
    counts: dict[str, int] = {}
    for path, _ in files:
        ext = path.suffix.lower()
        counts[ext] = counts.get(ext, 0) + 1
    return counts


def estimate_total_size(
    files: list[tuple[Path, dict[str, Any] | None]],
) -> int:
    """Estimate total size of all files in bytes."""
    total = 0
    for path, _ in files:
        try:
            total += path.stat().st_size
        except OSError:
            pass
    return total


def format_size(size_bytes: int) -> str:
    """Format size in human-readable format."""
    for unit in ["B", "KB", "MB", "GB", "TB"]:
        if size_bytes < 1024:
            return f"{size_bytes:.1f} {unit}"
        size_bytes /= 1024
    return f"{size_bytes:.1f} PB"

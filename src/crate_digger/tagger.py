"""Tag writer supporting MP3, FLAC, M4A with atomic writes."""

import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import mutagen
from mutagen.easyid3 import EasyID3
from mutagen.flac import FLAC
from mutagen.id3 import COMM, ID3, TBPM, TKEY, error as ID3Error
from mutagen.mp3 import MP3
from mutagen.mp4 import MP4


class TagError(Exception):
    """Error during tag writing."""

    pass


@dataclass
class TagData:
    """Data to write to audio file tags."""

    title: str | None = None
    artist: str | None = None
    album: str | None = None
    year: int | None = None
    genre: str | None = None
    bpm: float | None = None
    key: str | None = None
    comment: str | None = None  # For MusicBrainz ID

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary."""
        return {
            "title": self.title,
            "artist": self.artist,
            "album": self.album,
            "year": self.year,
            "genre": self.genre,
            "bpm": self.bpm,
            "key": self.key,
            "comment": self.comment,
        }


def sanitize_filename(name: str) -> str:
    """Sanitize a string for use in filenames.

    Removes/replaces characters that are invalid in filenames.
    """
    # Replace invalid characters
    invalid_chars = '<>:"/\\|?*'
    for char in invalid_chars:
        name = name.replace(char, "_")

    # Remove leading/trailing whitespace and dots
    name = name.strip(" .")

    # Limit length
    if len(name) > 200:
        name = name[:200]

    return name


def generate_filename(
    tags: TagData,
    bpm: float | None = None,
    key: str | None = None,
    extension: str = ".mp3",
    include_bpm_key: bool = True,
) -> str:
    """Generate a filename from tag data.

    Format: "{Artist} - {Title} ({BPM} - {Key}).{ext}"
    """
    parts = []

    # Artist
    if tags.artist:
        parts.append(sanitize_filename(tags.artist))

    # Title
    if tags.title:
        if parts:
            parts.append(" - ")
        parts.append(sanitize_filename(tags.title))

    # BPM and Key suffix
    if include_bpm_key and (bpm or key):
        suffix_parts = []
        if bpm:
            suffix_parts.append(f"{int(round(bpm))}")
        if key:
            suffix_parts.append(key)
        if suffix_parts:
            parts.append(f" ({' - '.join(suffix_parts)})")

    filename = "".join(parts)

    # Fallback if no parts
    if not filename:
        filename = "Unknown Track"

    return filename + extension


def _write_mp3_tags(file_path: Path, tags: TagData) -> None:
    """Write tags to MP3 file using ID3v2.4."""
    try:
        audio = MP3(file_path, ID3=ID3)
    except ID3Error:
        # No ID3 tag, create one
        audio = MP3(file_path)
        audio.add_tags()

    # Ensure ID3v2.4
    if audio.tags is None:
        audio.add_tags()

    id3 = audio.tags

    # Basic tags via EasyID3 style
    if tags.title:
        id3["TIT2"] = mutagen.id3.TIT2(encoding=3, text=tags.title)
    if tags.artist:
        id3["TPE1"] = mutagen.id3.TPE1(encoding=3, text=tags.artist)
    if tags.album:
        id3["TALB"] = mutagen.id3.TALB(encoding=3, text=tags.album)
    if tags.year:
        id3["TDRC"] = mutagen.id3.TDRC(encoding=3, text=str(tags.year))
    if tags.genre:
        id3["TCON"] = mutagen.id3.TCON(encoding=3, text=tags.genre)

    # DJ-specific tags (use encoding=0/Latin-1 for better compatibility)
    if tags.bpm:
        # Write as integer string - Rekordbox expects this format
        id3["TBPM"] = TBPM(encoding=0, text=str(int(round(tags.bpm))))
    if tags.key:
        id3["TKEY"] = TKEY(encoding=0, text=tags.key)

    # Comment with MusicBrainz ID
    if tags.comment:
        # Remove existing comments first
        id3.delall("COMM")
        id3["COMM"] = COMM(encoding=3, lang="eng", desc="", text=tags.comment)

    # Save as ID3v2.3 for better compatibility with DJ software
    audio.save(v2_version=3)


def _write_flac_tags(file_path: Path, tags: TagData) -> None:
    """Write tags to FLAC file using Vorbis comments."""
    audio = FLAC(file_path)

    if tags.title:
        audio["TITLE"] = tags.title
    if tags.artist:
        audio["ARTIST"] = tags.artist
    if tags.album:
        audio["ALBUM"] = tags.album
    if tags.year:
        audio["DATE"] = str(tags.year)
    if tags.genre:
        audio["GENRE"] = tags.genre
    if tags.bpm:
        audio["BPM"] = str(int(round(tags.bpm)))
    if tags.key:
        audio["KEY"] = tags.key
        # Also set INITIALKEY for Rekordbox compatibility
        audio["INITIALKEY"] = tags.key
    if tags.comment:
        audio["COMMENT"] = tags.comment
        audio["MUSICBRAINZ_TRACKID"] = tags.comment

    audio.save()


def _write_m4a_tags(file_path: Path, tags: TagData) -> None:
    """Write tags to M4A/AAC file using MP4 atoms."""
    audio = MP4(file_path)

    if tags.title:
        audio["\xa9nam"] = tags.title
    if tags.artist:
        audio["\xa9ART"] = tags.artist
    if tags.album:
        audio["\xa9alb"] = tags.album
    if tags.year:
        audio["\xa9day"] = str(tags.year)
    if tags.genre:
        audio["\xa9gen"] = tags.genre
    if tags.bpm:
        audio["tmpo"] = [int(round(tags.bpm))]
    if tags.comment:
        audio["\xa9cmt"] = tags.comment

    # M4A doesn't have a standard key field, use a custom one
    if tags.key:
        # Use freeform atom for key
        audio["----:com.apple.iTunes:INITIALKEY"] = tags.key.encode("utf-8")

    audio.save()


def write_tags(file_path: Path, tags: TagData) -> None:
    """Write tags to an audio file.

    Detects format and uses appropriate tagger.

    Args:
        file_path: Path to audio file
        tags: Tag data to write

    Raises:
        TagError: If writing fails
    """
    suffix = file_path.suffix.lower()

    try:
        if suffix == ".mp3":
            _write_mp3_tags(file_path, tags)
        elif suffix == ".flac":
            _write_flac_tags(file_path, tags)
        elif suffix in (".m4a", ".aac", ".mp4"):
            _write_m4a_tags(file_path, tags)
        else:
            raise TagError(f"Unsupported format: {suffix}")
    except Exception as e:
        raise TagError(f"Failed to write tags to {file_path}: {e}")


def write_tags_atomic(
    file_path: Path,
    tags: TagData,
    backup: bool = False,
) -> None:
    """Write tags atomically (copy-write-rename pattern).

    This prevents corruption if the process is interrupted.

    Args:
        file_path: Path to audio file
        tags: Tag data to write
        backup: If True, keep a .bak copy of the original

    Raises:
        TagError: If writing fails
    """
    # Create temp file in same directory (for same-filesystem rename)
    temp_fd, temp_path = tempfile.mkstemp(
        suffix=file_path.suffix,
        dir=file_path.parent,
    )
    os.close(temp_fd)
    temp_path = Path(temp_path)

    try:
        # Copy original to temp
        shutil.copy2(file_path, temp_path)

        # Write tags to temp file
        write_tags(temp_path, tags)

        # Verify temp file is valid
        try:
            mutagen.File(temp_path)
        except Exception as e:
            raise TagError(f"Tag verification failed: {e}")

        # Create backup if requested
        if backup:
            backup_path = file_path.with_suffix(file_path.suffix + ".bak")
            shutil.copy2(file_path, backup_path)

        # Atomic rename
        temp_path.replace(file_path)

    except Exception as e:
        # Clean up temp file on error
        if temp_path.exists():
            temp_path.unlink()
        raise TagError(f"Atomic write failed for {file_path}: {e}")


def rename_file(
    file_path: Path,
    tags: TagData,
    bpm: float | None = None,
    key: str | None = None,
    include_bpm_key: bool = True,
    dry_run: bool = False,
) -> Path:
    """Rename file based on tag data.

    Args:
        file_path: Current file path
        tags: Tag data for filename generation
        bpm: BPM value for filename
        key: Key value for filename
        include_bpm_key: Include BPM and key in filename
        dry_run: If True, don't actually rename

    Returns:
        New file path (or original if dry_run or no change)
    """
    new_filename = generate_filename(
        tags,
        bpm=bpm,
        key=key,
        extension=file_path.suffix,
        include_bpm_key=include_bpm_key,
    )

    new_path = file_path.parent / new_filename

    # Check if rename is needed
    if new_path == file_path:
        return file_path

    # Handle duplicate filenames
    if new_path.exists() and new_path != file_path:
        # Add number suffix
        base = new_path.stem
        suffix = new_path.suffix
        counter = 1
        while new_path.exists():
            new_path = file_path.parent / f"{base} ({counter}){suffix}"
            counter += 1

    if not dry_run:
        file_path.rename(new_path)

    return new_path


def read_existing_tags(file_path: Path) -> TagData:
    """Read existing tags from an audio file.

    Args:
        file_path: Path to audio file

    Returns:
        TagData with existing values
    """
    tags = TagData()

    try:
        audio = mutagen.File(file_path, easy=True)
        if audio is None:
            return tags

        # Try to read common fields
        tags.title = _get_tag(audio, "title")
        tags.artist = _get_tag(audio, "artist")
        tags.album = _get_tag(audio, "album")
        tags.genre = _get_tag(audio, "genre")

        # Year
        date = _get_tag(audio, "date")
        if date:
            try:
                tags.year = int(date[:4])
            except (ValueError, IndexError):
                pass

        # BPM
        bpm = _get_tag(audio, "bpm")
        if bpm:
            try:
                tags.bpm = float(bpm)
            except ValueError:
                pass

    except Exception:
        pass

    return tags


def _get_tag(audio: Any, key: str) -> str | None:
    """Get a tag value from mutagen audio object."""
    try:
        value = audio.get(key)
        if value:
            if isinstance(value, list):
                return str(value[0])
            return str(value)
    except Exception:
        pass
    return None


def move_to_quarantine(
    file_path: Path,
    quarantine_dir: Path,
    reason: str | None = None,
) -> Path:
    """Move a file to the quarantine directory.

    Args:
        file_path: Path to file
        quarantine_dir: Quarantine directory path
        reason: Optional reason for quarantine (logged in .reason file)

    Returns:
        New path in quarantine directory
    """
    quarantine_dir.mkdir(parents=True, exist_ok=True)

    new_path = quarantine_dir / file_path.name

    # Handle duplicates
    if new_path.exists():
        base = new_path.stem
        suffix = new_path.suffix
        counter = 1
        while new_path.exists():
            new_path = quarantine_dir / f"{base} ({counter}){suffix}"
            counter += 1

    shutil.move(file_path, new_path)

    # Write reason file
    if reason:
        reason_path = new_path.with_suffix(new_path.suffix + ".reason")
        reason_path.write_text(reason)

    return new_path

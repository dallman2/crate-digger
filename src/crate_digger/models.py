"""Data models for crate-digger."""

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any


class ProcessingState(str, Enum):
    """State of a track in the processing pipeline."""

    PENDING = "pending"
    FINGERPRINTED = "fingerprinted"
    IDENTIFIED = "identified"
    ENRICHED = "enriched"
    ANALYZED = "analyzed"
    TAGGED = "tagged"
    FAILED = "failed"
    QUARANTINED = "quarantined"

    def __ge__(self, other: "ProcessingState") -> bool:
        """Compare states by pipeline order."""
        order = list(ProcessingState)
        return order.index(self) >= order.index(other)

    def __gt__(self, other: "ProcessingState") -> bool:
        """Compare states by pipeline order."""
        order = list(ProcessingState)
        return order.index(self) > order.index(other)

    def __le__(self, other: "ProcessingState") -> bool:
        """Compare states by pipeline order."""
        order = list(ProcessingState)
        return order.index(self) <= order.index(other)

    def __lt__(self, other: "ProcessingState") -> bool:
        """Compare states by pipeline order."""
        order = list(ProcessingState)
        return order.index(self) < order.index(other)


class KeyFormat(str, Enum):
    """Musical key notation format."""

    CAMELOT = "camelot"
    OPENKEY = "openkey"
    MUSICAL = "musical"


@dataclass
class TrackInfo:
    """Complete information about a track."""

    file_path: Path
    fingerprint: str | None = None
    fingerprint_duration: float | None = None
    acoustid_score: float | None = None
    acoustid_recording_id: str | None = None
    musicbrainz_id: str | None = None
    title: str | None = None
    artist: str | None = None
    album: str | None = None
    year: int | None = None
    genre: str | None = None
    bpm: float | None = None
    key: str | None = None
    key_confidence: float | None = None
    cover_art_url: str | None = None

    # Processing metadata
    state: ProcessingState = ProcessingState.PENDING
    error_message: str | None = None
    google_takeout_metadata: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for JSON serialization."""
        return {
            "file_path": str(self.file_path),
            "fingerprint": self.fingerprint,
            "fingerprint_duration": self.fingerprint_duration,
            "acoustid_score": self.acoustid_score,
            "acoustid_recording_id": self.acoustid_recording_id,
            "musicbrainz_id": self.musicbrainz_id,
            "title": self.title,
            "artist": self.artist,
            "album": self.album,
            "year": self.year,
            "genre": self.genre,
            "bpm": self.bpm,
            "key": self.key,
            "key_confidence": self.key_confidence,
            "cover_art_url": self.cover_art_url,
            "state": self.state.value,
            "error_message": self.error_message,
            "google_takeout_metadata": self.google_takeout_metadata,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TrackInfo":
        """Create from dictionary."""
        data = data.copy()
        data["file_path"] = Path(data["file_path"])
        if data.get("state"):
            data["state"] = ProcessingState(data["state"])
        return cls(**data)


@dataclass
class CacheEntry:
    """Entry in the SQLite cache."""

    file_path: str
    file_hash: str
    file_size: int
    state: ProcessingState
    fingerprint: str | None = None
    fingerprint_duration: float | None = None
    acoustid_response: dict[str, Any] | None = None
    musicbrainz_response: dict[str, Any] | None = None
    analysis_result: dict[str, Any] | None = None
    error_message: str | None = None
    updated_at: datetime = field(default_factory=datetime.utcnow)

    def to_track_info(self) -> TrackInfo:
        """Convert cache entry to TrackInfo."""
        track = TrackInfo(
            file_path=Path(self.file_path),
            fingerprint=self.fingerprint,
            fingerprint_duration=self.fingerprint_duration,
            state=self.state,
            error_message=self.error_message,
        )

        # Populate from AcoustID response
        if self.acoustid_response:
            track.acoustid_score = self.acoustid_response.get("score")
            track.acoustid_recording_id = self.acoustid_response.get("recording_id")

        # Populate from MusicBrainz response
        if self.musicbrainz_response:
            track.musicbrainz_id = self.musicbrainz_response.get("id")
            track.title = self.musicbrainz_response.get("title")
            track.artist = self.musicbrainz_response.get("artist")
            track.album = self.musicbrainz_response.get("album")
            track.year = self.musicbrainz_response.get("year")
            track.genre = self.musicbrainz_response.get("genre")
            track.cover_art_url = self.musicbrainz_response.get("cover_art_url")

        # Populate from analysis result
        if self.analysis_result:
            track.bpm = self.analysis_result.get("bpm")
            track.key = self.analysis_result.get("key")
            track.key_confidence = self.analysis_result.get("key_confidence")

        return track


@dataclass
class ProcessingResult:
    """Result of processing a single track."""

    track: TrackInfo
    success: bool
    stage: str
    duration_ms: float
    error: str | None = None


@dataclass
class PipelineStats:
    """Statistics for the processing pipeline."""

    total_files: int = 0
    scanned: int = 0
    fingerprinted: int = 0
    identified: int = 0
    enriched: int = 0
    analyzed: int = 0
    tagged: int = 0
    failed: int = 0
    quarantined: int = 0
    cache_hits: int = 0
    api_calls_acoustid: int = 0
    api_calls_musicbrainz: int = 0

    @property
    def completed(self) -> int:
        """Total completed (tagged + quarantined)."""
        return self.tagged + self.quarantined

    @property
    def progress_percent(self) -> float:
        """Overall progress percentage."""
        if self.total_files == 0:
            return 0.0
        return (self.completed + self.failed) / self.total_files * 100

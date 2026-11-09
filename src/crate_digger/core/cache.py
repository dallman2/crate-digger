"""SQLite cache for fingerprints, API responses, and processing state."""

import hashlib
import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

import aiosqlite

from .models import CacheEntry, ProcessingState

# Schema version for migrations
SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_version (
    version INTEGER PRIMARY KEY
);

CREATE TABLE IF NOT EXISTS tracks (
    file_path TEXT PRIMARY KEY,
    file_hash TEXT NOT NULL,
    file_size INTEGER NOT NULL,
    state TEXT NOT NULL DEFAULT 'pending',
    fingerprint TEXT,
    fingerprint_duration REAL,
    acoustid_response TEXT,
    musicbrainz_response TEXT,
    analysis_result TEXT,
    error_message TEXT,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_tracks_state ON tracks(state);
CREATE INDEX IF NOT EXISTS idx_tracks_file_hash ON tracks(file_hash);
"""


def compute_file_hash(file_path: Path, chunk_size: int = 65536) -> str:
    """Compute SHA-256 hash of file for cache invalidation."""
    hasher = hashlib.sha256()
    with open(file_path, "rb") as f:
        # Hash first and last chunks for speed on large files
        first_chunk = f.read(chunk_size)
        hasher.update(first_chunk)

        # Seek to end and hash last chunk
        f.seek(0, 2)  # End of file
        file_size = f.tell()
        if file_size > chunk_size * 2:
            f.seek(-chunk_size, 2)
            last_chunk = f.read(chunk_size)
            hasher.update(last_chunk)

        # Include file size in hash
        hasher.update(str(file_size).encode())

    return hasher.hexdigest()


class Cache:
    """Async SQLite cache for track processing state."""

    def __init__(self, db_path: Path):
        self.db_path = db_path
        self._connection: aiosqlite.Connection | None = None

    async def connect(self) -> None:
        """Connect to the database and initialize schema."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._connection = await aiosqlite.connect(self.db_path)
        self._connection.row_factory = aiosqlite.Row

        # Initialize schema
        await self._connection.executescript(SCHEMA)

        # Check/set schema version
        cursor = await self._connection.execute("SELECT version FROM schema_version LIMIT 1")
        row = await cursor.fetchone()
        if row is None:
            await self._connection.execute(
                "INSERT INTO schema_version (version) VALUES (?)", (SCHEMA_VERSION,)
            )

        await self._connection.commit()

    async def close(self) -> None:
        """Close the database connection."""
        if self._connection:
            await self._connection.close()
            self._connection = None

    async def __aenter__(self) -> "Cache":
        await self.connect()
        return self

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        await self.close()

    async def get(self, file_path: Path) -> CacheEntry | None:
        """Get cache entry for a file."""
        if not self._connection:
            raise RuntimeError("Cache not connected")

        cursor = await self._connection.execute(
            "SELECT * FROM tracks WHERE file_path = ?", (str(file_path),)
        )
        row = await cursor.fetchone()

        if row is None:
            return None

        return CacheEntry(
            file_path=row["file_path"],
            file_hash=row["file_hash"],
            file_size=row["file_size"],
            state=ProcessingState(row["state"]),
            fingerprint=row["fingerprint"],
            fingerprint_duration=row["fingerprint_duration"],
            acoustid_response=json.loads(row["acoustid_response"])
            if row["acoustid_response"]
            else None,
            musicbrainz_response=json.loads(row["musicbrainz_response"])
            if row["musicbrainz_response"]
            else None,
            analysis_result=json.loads(row["analysis_result"])
            if row["analysis_result"]
            else None,
            error_message=row["error_message"],
            updated_at=datetime.fromisoformat(row["updated_at"]),
        )

    async def get_or_create(
        self, file_path: Path, file_hash: str | None = None
    ) -> tuple[CacheEntry, bool]:
        """Get existing entry or create new one. Returns (entry, is_new)."""
        existing = await self.get(file_path)

        if existing is not None:
            # Check if file has changed
            if file_hash and existing.file_hash != file_hash:
                # File changed, reset entry
                await self.delete(file_path)
            else:
                return existing, False

        # Compute hash if not provided
        if file_hash is None:
            file_hash = compute_file_hash(file_path)

        # Create new entry
        file_size = file_path.stat().st_size
        entry = CacheEntry(
            file_path=str(file_path),
            file_hash=file_hash,
            file_size=file_size,
            state=ProcessingState.PENDING,
            updated_at=datetime.utcnow(),
        )
        await self.save(entry)
        return entry, True

    async def save(self, entry: CacheEntry) -> None:
        """Save or update a cache entry."""
        if not self._connection:
            raise RuntimeError("Cache not connected")

        entry.updated_at = datetime.utcnow()

        await self._connection.execute(
            """
            INSERT OR REPLACE INTO tracks (
                file_path, file_hash, file_size, state, fingerprint, fingerprint_duration,
                acoustid_response, musicbrainz_response, analysis_result,
                error_message, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                entry.file_path,
                entry.file_hash,
                entry.file_size,
                entry.state.value,
                entry.fingerprint,
                entry.fingerprint_duration,
                json.dumps(entry.acoustid_response) if entry.acoustid_response else None,
                json.dumps(entry.musicbrainz_response) if entry.musicbrainz_response else None,
                json.dumps(entry.analysis_result) if entry.analysis_result else None,
                entry.error_message,
                entry.updated_at.isoformat(),
            ),
        )
        await self._connection.commit()

    async def update_state(
        self,
        file_path: Path,
        state: ProcessingState,
        error_message: str | None = None,
    ) -> None:
        """Update just the state of an entry."""
        if not self._connection:
            raise RuntimeError("Cache not connected")

        await self._connection.execute(
            """
            UPDATE tracks SET state = ?, error_message = ?, updated_at = ?
            WHERE file_path = ?
            """,
            (state.value, error_message, datetime.utcnow().isoformat(), str(file_path)),
        )
        await self._connection.commit()

    async def update_fingerprint(
        self, file_path: Path, fingerprint: str, duration: float
    ) -> None:
        """Update fingerprint data for an entry."""
        if not self._connection:
            raise RuntimeError("Cache not connected")

        await self._connection.execute(
            """
            UPDATE tracks SET fingerprint = ?, fingerprint_duration = ?,
                state = ?, updated_at = ?
            WHERE file_path = ?
            """,
            (
                fingerprint,
                duration,
                ProcessingState.FINGERPRINTED.value,
                datetime.utcnow().isoformat(),
                str(file_path),
            ),
        )
        await self._connection.commit()

    async def update_acoustid(
        self, file_path: Path, response: dict[str, Any]
    ) -> None:
        """Update AcoustID response for an entry."""
        if not self._connection:
            raise RuntimeError("Cache not connected")

        await self._connection.execute(
            """
            UPDATE tracks SET acoustid_response = ?, state = ?, updated_at = ?
            WHERE file_path = ?
            """,
            (
                json.dumps(response),
                ProcessingState.IDENTIFIED.value,
                datetime.utcnow().isoformat(),
                str(file_path),
            ),
        )
        await self._connection.commit()

    async def update_musicbrainz(
        self, file_path: Path, response: dict[str, Any]
    ) -> None:
        """Update MusicBrainz response for an entry."""
        if not self._connection:
            raise RuntimeError("Cache not connected")

        await self._connection.execute(
            """
            UPDATE tracks SET musicbrainz_response = ?, state = ?, updated_at = ?
            WHERE file_path = ?
            """,
            (
                json.dumps(response),
                ProcessingState.ENRICHED.value,
                datetime.utcnow().isoformat(),
                str(file_path),
            ),
        )
        await self._connection.commit()

    async def update_analysis(
        self, file_path: Path, result: dict[str, Any]
    ) -> None:
        """Update analysis result for an entry."""
        if not self._connection:
            raise RuntimeError("Cache not connected")

        await self._connection.execute(
            """
            UPDATE tracks SET analysis_result = ?, state = ?, updated_at = ?
            WHERE file_path = ?
            """,
            (
                json.dumps(result),
                ProcessingState.ANALYZED.value,
                datetime.utcnow().isoformat(),
                str(file_path),
            ),
        )
        await self._connection.commit()

    async def delete(self, file_path: Path) -> None:
        """Delete a cache entry."""
        if not self._connection:
            raise RuntimeError("Cache not connected")

        await self._connection.execute(
            "DELETE FROM tracks WHERE file_path = ?", (str(file_path),)
        )
        await self._connection.commit()

    async def clear(self) -> None:
        """Clear all cache entries."""
        if not self._connection:
            raise RuntimeError("Cache not connected")

        await self._connection.execute("DELETE FROM tracks")
        await self._connection.commit()

    async def get_by_state(self, state: ProcessingState) -> list[CacheEntry]:
        """Get all entries in a given state."""
        if not self._connection:
            raise RuntimeError("Cache not connected")

        cursor = await self._connection.execute(
            "SELECT * FROM tracks WHERE state = ?", (state.value,)
        )
        rows = await cursor.fetchall()

        return [
            CacheEntry(
                file_path=row["file_path"],
                file_hash=row["file_hash"],
                file_size=row["file_size"],
                state=ProcessingState(row["state"]),
                fingerprint=row["fingerprint"],
                fingerprint_duration=row["fingerprint_duration"],
                acoustid_response=json.loads(row["acoustid_response"])
                if row["acoustid_response"]
                else None,
                musicbrainz_response=json.loads(row["musicbrainz_response"])
                if row["musicbrainz_response"]
                else None,
                analysis_result=json.loads(row["analysis_result"])
                if row["analysis_result"]
                else None,
                error_message=row["error_message"],
                updated_at=datetime.fromisoformat(row["updated_at"]),
            )
            for row in rows
        ]

    async def get_stats(self) -> dict[str, int]:
        """Get counts by state."""
        if not self._connection:
            raise RuntimeError("Cache not connected")

        cursor = await self._connection.execute(
            "SELECT state, COUNT(*) as count FROM tracks GROUP BY state"
        )
        rows = await cursor.fetchall()

        stats = {state.value: 0 for state in ProcessingState}
        for row in rows:
            stats[row["state"]] = row["count"]

        cursor = await self._connection.execute("SELECT COUNT(*) as total FROM tracks")
        row = await cursor.fetchone()
        stats["total"] = row["total"] if row else 0

        return stats


class SyncCache:
    """Synchronous wrapper for use in ProcessPoolExecutor workers."""

    def __init__(self, db_path: Path):
        self.db_path = db_path
        self._connection: sqlite3.Connection | None = None

    def connect(self) -> None:
        """Connect to the database."""
        self._connection = sqlite3.connect(self.db_path)
        self._connection.row_factory = sqlite3.Row

    def close(self) -> None:
        """Close the connection."""
        if self._connection:
            self._connection.close()
            self._connection = None

    def __enter__(self) -> "SyncCache":
        self.connect()
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()

    def update_fingerprint(
        self, file_path: Path, fingerprint: str, duration: float
    ) -> None:
        """Update fingerprint data for an entry."""
        if not self._connection:
            raise RuntimeError("Cache not connected")

        self._connection.execute(
            """
            UPDATE tracks SET fingerprint = ?, fingerprint_duration = ?,
                state = ?, updated_at = ?
            WHERE file_path = ?
            """,
            (
                fingerprint,
                duration,
                ProcessingState.FINGERPRINTED.value,
                datetime.utcnow().isoformat(),
                str(file_path),
            ),
        )
        self._connection.commit()

    def update_analysis(self, file_path: Path, result: dict[str, Any]) -> None:
        """Update analysis result for an entry."""
        if not self._connection:
            raise RuntimeError("Cache not connected")

        self._connection.execute(
            """
            UPDATE tracks SET analysis_result = ?, state = ?, updated_at = ?
            WHERE file_path = ?
            """,
            (
                json.dumps(result),
                ProcessingState.ANALYZED.value,
                datetime.utcnow().isoformat(),
                str(file_path),
            ),
        )
        self._connection.commit()

    def update_state(
        self,
        file_path: Path,
        state: ProcessingState,
        error_message: str | None = None,
    ) -> None:
        """Update just the state of an entry."""
        if not self._connection:
            raise RuntimeError("Cache not connected")

        self._connection.execute(
            """
            UPDATE tracks SET state = ?, error_message = ?, updated_at = ?
            WHERE file_path = ?
            """,
            (state.value, error_message, datetime.utcnow().isoformat(), str(file_path)),
        )
        self._connection.commit()

"""Async AcoustID and MusicBrainz API clients with rate limiting."""

import asyncio
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import aiohttp
import acoustid

# API endpoints
MUSICBRAINZ_API_URL = "https://musicbrainz.org/ws/2"

# User agent required by MusicBrainz
USER_AGENT = "CrateDigger/0.1.0 (https://github.com/dallman/crate-digger)"


class RateLimiter:
    """Token bucket rate limiter for async operations."""

    def __init__(self, rate: float, burst: float | None = None):
        """Initialize rate limiter.

        Args:
            rate: Requests per second
            burst: Maximum burst size (defaults to rate)
        """
        self.rate = rate
        self.burst = burst if burst is not None else rate
        self.tokens = self.burst
        self.last_update = time.monotonic()
        self.lock = asyncio.Lock()

    async def acquire(self) -> None:
        """Acquire a token, waiting if necessary."""
        async with self.lock:
            now = time.monotonic()
            elapsed = now - self.last_update
            self.tokens = min(self.burst, self.tokens + elapsed * self.rate)
            self.last_update = now

            if self.tokens < 1:
                wait_time = (1 - self.tokens) / self.rate
                await asyncio.sleep(wait_time)
                self.tokens = 0
                self.last_update = time.monotonic()
            else:
                self.tokens -= 1


@dataclass
class AcoustIDResult:
    """Result from AcoustID lookup."""

    recording_id: str | None
    score: float
    title: str | None = None
    artist: str | None = None

    @classmethod
    def from_response(cls, data: dict[str, Any]) -> "AcoustIDResult | None":
        """Parse AcoustID API response."""
        results = data.get("results", [])
        if not results:
            return None

        # Get best match
        best = max(results, key=lambda x: x.get("score", 0))
        score = best.get("score", 0)

        # Get recording info
        recordings = best.get("recordings", [])
        if not recordings:
            return cls(recording_id=None, score=score)

        recording = recordings[0]
        recording_id = recording.get("id")

        # Get title and artist if available
        title = recording.get("title")
        artists = recording.get("artists", [])
        artist = artists[0].get("name") if artists else None

        return cls(
            recording_id=recording_id,
            score=score,
            title=title,
            artist=artist,
        )


@dataclass
class MusicBrainzResult:
    """Result from MusicBrainz lookup."""

    id: str
    title: str | None = None
    artist: str | None = None
    album: str | None = None
    year: int | None = None
    genre: str | None = None
    cover_art_url: str | None = None

    @classmethod
    def from_response(cls, data: dict[str, Any]) -> "MusicBrainzResult":
        """Parse MusicBrainz API response."""
        recording_id = data.get("id", "")
        title = data.get("title")

        # Get artist
        artist_credit = data.get("artist-credit", [])
        artist = None
        if artist_credit:
            # Join multiple artists
            artist_parts = []
            for credit in artist_credit:
                if "artist" in credit:
                    artist_parts.append(credit["artist"].get("name", ""))
                if "joinphrase" in credit:
                    artist_parts.append(credit["joinphrase"])
            artist = "".join(artist_parts).strip()

        # Get album from releases
        releases = data.get("releases", [])
        album = None
        year = None
        cover_art_url = None

        if releases:
            # Prefer official releases
            release = releases[0]
            for r in releases:
                status = r.get("status", "")
                if status == "Official":
                    release = r
                    break

            album = release.get("title")

            # Get year from release date
            date = release.get("date", "")
            if date and len(date) >= 4:
                try:
                    year = int(date[:4])
                except ValueError:
                    pass

            # Cover art URL (from Cover Art Archive)
            release_id = release.get("id")
            if release_id:
                cover_art_url = f"https://coverartarchive.org/release/{release_id}/front"

        # Get genre from tags
        tags = data.get("tags", [])
        genre = None
        if tags:
            # Get highest-voted tag
            best_tag = max(tags, key=lambda x: x.get("count", 0))
            genre = best_tag.get("name")

        return cls(
            id=recording_id,
            title=title,
            artist=artist,
            album=album,
            year=year,
            genre=genre,
            cover_art_url=cover_art_url,
        )


class AcoustIDClient:
    """Client for AcoustID API using pyacoustid."""

    def __init__(self, api_key: str, rate_limit: float = 3.0):
        """Initialize client.

        Args:
            api_key: AcoustID API key
            rate_limit: Requests per second (default 3)
        """
        self.api_key = api_key
        self.rate_limiter = RateLimiter(rate_limit)
        self.request_count = 0

    async def __aenter__(self) -> "AcoustIDClient":
        return self

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        pass

    async def lookup_file(
        self,
        file_path: Path,
    ) -> AcoustIDResult | None:
        """Look up an audio file in AcoustID.

        Uses pyacoustid which handles fingerprinting and API format correctly.

        Args:
            file_path: Path to audio file

        Returns:
            AcoustIDResult or None if no match
        """
        await self.rate_limiter.acquire()
        self.request_count += 1

        loop = asyncio.get_event_loop()

        try:
            # Run blocking acoustid.match in executor
            results = await loop.run_in_executor(
                None,
                lambda: list(acoustid.match(self.api_key, str(file_path)))
            )

            if not results:
                return None

            # Get best match (first result has highest score)
            score, recording_id, title, artist = results[0]

            return AcoustIDResult(
                recording_id=recording_id,
                score=score,
                title=title,
                artist=artist,
            )

        except acoustid.NoResultsError:
            return None
        except Exception:
            return None

    async def lookup(
        self,
        fingerprint: str,
        duration: float,
    ) -> AcoustIDResult | None:
        """Look up a fingerprint in AcoustID.

        Note: This method is deprecated. Use lookup_file() instead.
        pyacoustid handles fingerprint format correctly.

        Args:
            fingerprint: Fingerprint string (not used, kept for compatibility)
            duration: Duration in seconds (not used, kept for compatibility)

        Returns:
            None (use lookup_file instead)
        """
        # This method can't work reliably without the file path
        # because fpcalc -raw output format doesn't match what the API expects
        return None


class MusicBrainzClient:
    """Async client for MusicBrainz API."""

    def __init__(self, rate_limit: float = 1.0):
        """Initialize client.

        Args:
            rate_limit: Requests per second (default 1, per MusicBrainz ToS)
        """
        self.rate_limiter = RateLimiter(rate_limit)
        self._session: aiohttp.ClientSession | None = None
        self.request_count = 0

    async def __aenter__(self) -> "MusicBrainzClient":
        self._session = aiohttp.ClientSession(
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "application/json",
            }
        )
        return self

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        if self._session:
            await self._session.close()
            self._session = None

    async def lookup_recording(
        self,
        recording_id: str,
    ) -> MusicBrainzResult | None:
        """Look up a recording by MusicBrainz ID.

        Args:
            recording_id: MusicBrainz recording MBID

        Returns:
            MusicBrainzResult or None if not found
        """
        if not self._session:
            raise RuntimeError("Client not connected. Use 'async with' context.")

        await self.rate_limiter.acquire()

        url = f"{MUSICBRAINZ_API_URL}/recording/{recording_id}"
        params = {
            "inc": "artists+releases+tags",
            "fmt": "json",
        }

        try:
            async with self._session.get(url, params=params) as response:
                self.request_count += 1

                if response.status == 404:
                    return None

                if response.status != 200:
                    return None

                data = await response.json()
                return MusicBrainzResult.from_response(data)

        except (aiohttp.ClientError, asyncio.TimeoutError):
            return None

    async def search_recording(
        self,
        title: str,
        artist: str | None = None,
    ) -> MusicBrainzResult | None:
        """Search for a recording by title and artist.

        Fallback when we don't have an AcoustID match.

        Args:
            title: Track title
            artist: Artist name (optional but recommended)

        Returns:
            MusicBrainzResult or None if not found
        """
        if not self._session:
            raise RuntimeError("Client not connected. Use 'async with' context.")

        await self.rate_limiter.acquire()

        # Build Lucene query
        query_parts = [f'recording:"{title}"']
        if artist:
            query_parts.append(f'artist:"{artist}"')
        query = " AND ".join(query_parts)

        url = f"{MUSICBRAINZ_API_URL}/recording"
        params = {
            "query": query,
            "limit": "1",
            "fmt": "json",
        }

        try:
            async with self._session.get(url, params=params) as response:
                self.request_count += 1

                if response.status != 200:
                    return None

                data = await response.json()
                recordings = data.get("recordings", [])

                if not recordings:
                    return None

                return MusicBrainzResult.from_response(recordings[0])

        except (aiohttp.ClientError, asyncio.TimeoutError):
            return None


class EnrichmentPipeline:
    """Combined AcoustID + MusicBrainz enrichment pipeline."""

    def __init__(
        self,
        api_key: str,
        acoustid_rate: float = 3.0,
        musicbrainz_rate: float = 1.0,
    ):
        """Initialize pipeline.

        Args:
            api_key: AcoustID API key
            acoustid_rate: AcoustID requests per second
            musicbrainz_rate: MusicBrainz requests per second
        """
        self.api_key = api_key
        self.acoustid_rate = acoustid_rate
        self.musicbrainz_rate = musicbrainz_rate
        self._acoustid: AcoustIDClient | None = None
        self._musicbrainz: MusicBrainzClient | None = None

    async def __aenter__(self) -> "EnrichmentPipeline":
        self._acoustid = AcoustIDClient(self.api_key, self.acoustid_rate)
        self._musicbrainz = MusicBrainzClient(self.musicbrainz_rate)
        await self._acoustid.__aenter__()
        await self._musicbrainz.__aenter__()
        return self

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        if self._acoustid:
            await self._acoustid.__aexit__(exc_type, exc_val, exc_tb)
        if self._musicbrainz:
            await self._musicbrainz.__aexit__(exc_type, exc_val, exc_tb)

    async def enrich(
        self,
        file_path: Path,
        min_score: float = 0.7,
        fallback_title: str | None = None,
        fallback_artist: str | None = None,
    ) -> tuple[AcoustIDResult | None, MusicBrainzResult | None]:
        """Enrich a track using acoustic fingerprinting.

        Args:
            file_path: Path to audio file
            min_score: Minimum AcoustID score to accept
            fallback_title: Title to use for text search if fingerprint fails
            fallback_artist: Artist to use for text search if fingerprint fails

        Returns:
            Tuple of (AcoustIDResult, MusicBrainzResult), either may be None
        """
        if not self._acoustid or not self._musicbrainz:
            raise RuntimeError("Pipeline not connected. Use 'async with' context.")

        # Step 1: AcoustID lookup (handles fingerprinting internally)
        acoustid_result = await self._acoustid.lookup_file(file_path)

        if acoustid_result and acoustid_result.recording_id:
            if acoustid_result.score >= min_score:
                # Step 2: MusicBrainz lookup
                mb_result = await self._musicbrainz.lookup_recording(
                    acoustid_result.recording_id
                )
                return acoustid_result, mb_result

        # Fallback: text search if we have title info
        if fallback_title:
            mb_result = await self._musicbrainz.search_recording(
                fallback_title, fallback_artist
            )
            return acoustid_result, mb_result

        return acoustid_result, None

    @property
    def stats(self) -> dict[str, int]:
        """Get request statistics."""
        return {
            "acoustid_requests": self._acoustid.request_count if self._acoustid else 0,
            "musicbrainz_requests": (
                self._musicbrainz.request_count if self._musicbrainz else 0
            ),
        }

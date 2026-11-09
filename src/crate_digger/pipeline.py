"""Async pipeline orchestrator connecting all stages with queues."""

import asyncio
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .analyzer import AnalysisResult, analyze_audio, check_librosa, convert_key
from .cache import Cache, compute_file_hash
from .enricher import EnrichmentPipeline
from .fingerprint import (
    FingerprintBatcher,
    check_fpcalc,
    generate_fingerprints_async,
)
from .models import PipelineStats, ProcessingState, TrackInfo
from .scanner import scan_directory_list, sample_files
from .tagger import TagData, move_to_quarantine, rename_file, write_tags_atomic


@dataclass
class PipelineConfig:
    """Configuration for the processing pipeline."""

    api_key: str
    input_dir: Path
    output_dir: Path | None = None
    cache_dir: Path | None = None
    quarantine_dir: Path | None = None

    # Processing options
    dry_run: bool = False
    rename_files: bool = False
    backup: bool = False
    key_format: str = "camelot"
    min_confidence: float = 0.7

    # Sampling
    sample_size: int | None = None
    sample_seed: int | None = None

    # Parallelization
    fp_workers: int = 8
    analysis_workers: int = 4

    def __post_init__(self) -> None:
        """Set default directories."""
        if self.cache_dir is None:
            self.cache_dir = self.input_dir / ".crate-digger"
        if self.quarantine_dir is None:
            self.quarantine_dir = self.input_dir / "manual_review"


@dataclass
class PipelineCallbacks:
    """Callbacks for pipeline progress updates."""

    on_scan_complete: Callable[[int], None] | None = None
    on_fingerprint_progress: Callable[[int, int], None] | None = None
    on_api_progress: Callable[[int, int, str], None] | None = None
    on_analysis_progress: Callable[[int, int], None] | None = None
    on_tag_progress: Callable[[int, int], None] | None = None
    on_track_complete: Callable[[TrackInfo], None] | None = None
    on_track_error: Callable[[Path, str], None] | None = None
    on_stats_update: Callable[[PipelineStats], None] | None = None


class Pipeline:
    """Main processing pipeline."""

    def __init__(
        self,
        config: PipelineConfig,
        callbacks: PipelineCallbacks | None = None,
    ):
        self.config = config
        self.callbacks = callbacks or PipelineCallbacks()
        self.stats = PipelineStats()
        self._cache: Cache | None = None
        self._enricher: EnrichmentPipeline | None = None

    async def run(self) -> PipelineStats:
        """Run the full pipeline.

        Returns:
            Final pipeline statistics
        """
        # Validate prerequisites
        if not check_fpcalc():
            raise RuntimeError(
                "fpcalc not found. Install Chromaprint:\n"
                "  macOS: brew install chromaprint\n"
                "  Linux: apt install libchromaprint-tools"
            )

        # Initialize cache
        cache_path = self.config.cache_dir / "cache.db"
        self._cache = Cache(cache_path)
        await self._cache.connect()

        try:
            # Stage 1: Scan
            files = await self._scan()
            if not files:
                return self.stats

            # Stage 2: Fingerprint
            await self._fingerprint(files)

            # Stage 3: Enrich (AcoustID + MusicBrainz)
            await self._enrich(files)

            # Stage 4: Analyze (BPM/Key)
            await self._analyze(files)

            # Stage 5: Tag and optionally rename
            await self._tag(files)

            return self.stats

        finally:
            await self._cache.close()

    async def _scan(self) -> list[tuple[Path, dict[str, Any] | None]]:
        """Stage 1: Scan for audio files."""
        # Scan directory
        all_files = scan_directory_list(self.config.input_dir)

        # Sample if requested
        if self.config.sample_size:
            all_files = sample_files(
                all_files,
                self.config.sample_size,
                self.config.sample_seed,
            )

        self.stats.total_files = len(all_files)

        # Register files in cache
        for file_path, takeout_meta in all_files:
            file_hash = compute_file_hash(file_path)
            entry, is_new = await self._cache.get_or_create(file_path, file_hash)

            if not is_new:
                self.stats.cache_hits += 1

            self.stats.scanned += 1

        if self.callbacks.on_scan_complete:
            self.callbacks.on_scan_complete(self.stats.total_files)

        self._update_stats()
        return all_files

    async def _fingerprint(
        self, files: list[tuple[Path, dict[str, Any] | None]]
    ) -> None:
        """Stage 2: Generate fingerprints."""
        # Get files that need fingerprinting
        to_fingerprint = []
        for file_path, _ in files:
            entry = await self._cache.get(file_path)
            if entry and entry.state < ProcessingState.FINGERPRINTED:
                to_fingerprint.append(file_path)

        if not to_fingerprint:
            return

        # Process in parallel
        completed = 0

        def on_progress(path: Path, success: bool, error: str | None) -> None:
            nonlocal completed
            completed += 1
            if self.callbacks.on_fingerprint_progress:
                self.callbacks.on_fingerprint_progress(completed, len(to_fingerprint))

        results = await generate_fingerprints_async(
            to_fingerprint,
            max_workers=self.config.fp_workers,
            progress_callback=on_progress,
        )

        # Update cache
        for path, (fingerprint, duration, error) in results.items():
            if error:
                await self._cache.update_state(
                    path, ProcessingState.FAILED, error
                )
                self.stats.failed += 1
                if self.callbacks.on_track_error:
                    self.callbacks.on_track_error(path, error)
            else:
                await self._cache.update_fingerprint(path, fingerprint, duration)
                self.stats.fingerprinted += 1

        self._update_stats()

    async def _enrich(
        self, files: list[tuple[Path, dict[str, Any] | None]]
    ) -> None:
        """Stage 3: Enrich with AcoustID and MusicBrainz."""
        # Get files that need enrichment (PENDING or FINGERPRINTED)
        to_enrich = []
        for file_path, takeout_meta in files:
            entry = await self._cache.get(file_path)
            if entry and entry.state in (ProcessingState.PENDING, ProcessingState.FINGERPRINTED):
                to_enrich.append((file_path, entry, takeout_meta))

        if not to_enrich:
            return

        # Create enrichment pipeline
        async with EnrichmentPipeline(self.config.api_key) as enricher:
            for i, (file_path, entry, takeout_meta) in enumerate(to_enrich):
                try:
                    # Get fallback metadata from Google Takeout
                    fallback_title = None
                    fallback_artist = None
                    if takeout_meta:
                        fallback_title = takeout_meta.get("title")
                        fallback_artist = takeout_meta.get("artist")

                    # Enrich (pyacoustid handles fingerprinting internally)
                    acoustid_result, mb_result = await enricher.enrich(
                        file_path,
                        min_score=self.config.min_confidence,
                        fallback_title=fallback_title,
                        fallback_artist=fallback_artist,
                    )

                    self.stats.api_calls_acoustid += 1

                    # Store AcoustID result
                    if acoustid_result:
                        await self._cache.update_acoustid(
                            file_path,
                            {
                                "score": acoustid_result.score,
                                "recording_id": acoustid_result.recording_id,
                                "title": acoustid_result.title,
                                "artist": acoustid_result.artist,
                            },
                        )

                        # Check confidence threshold
                        if acoustid_result.score < self.config.min_confidence:
                            # Quarantine low-confidence match
                            await self._cache.update_state(
                                file_path,
                                ProcessingState.QUARANTINED,
                                f"Low confidence: {acoustid_result.score:.2f}",
                            )
                            self.stats.quarantined += 1
                            continue

                    # Handle no match found
                    if not acoustid_result:
                        await self._cache.update_state(
                            file_path,
                            ProcessingState.IDENTIFIED,
                            "No AcoustID match found",
                        )
                        self.stats.identified += 1
                        continue

                    # Store MusicBrainz result
                    if mb_result:
                        self.stats.api_calls_musicbrainz += 1
                        await self._cache.update_musicbrainz(
                            file_path,
                            {
                                "id": mb_result.id,
                                "title": mb_result.title,
                                "artist": mb_result.artist,
                                "album": mb_result.album,
                                "year": mb_result.year,
                                "genre": mb_result.genre,
                                "cover_art_url": mb_result.cover_art_url,
                            },
                        )
                        self.stats.enriched += 1
                    else:
                        # AcoustID matched but no MusicBrainz data
                        await self._cache.update_state(
                            file_path,
                            ProcessingState.IDENTIFIED,
                            f"Matched but no MusicBrainz data (score: {acoustid_result.score:.2f})",
                        )
                        self.stats.identified += 1

                except Exception as e:
                    await self._cache.update_state(
                        file_path, ProcessingState.FAILED, str(e)
                    )
                    self.stats.failed += 1
                    if self.callbacks.on_track_error:
                        self.callbacks.on_track_error(file_path, str(e))

                if self.callbacks.on_api_progress:
                    self.callbacks.on_api_progress(
                        i + 1, len(to_enrich), "enriching"
                    )

        self._update_stats()

    async def _analyze(
        self, files: list[tuple[Path, dict[str, Any] | None]]
    ) -> None:
        """Stage 4: Analyze BPM and key."""
        if not check_librosa():
            # Skip analysis if librosa not available
            return

        # Get files that need analysis
        to_analyze = []
        for file_path, _ in files:
            entry = await self._cache.get(file_path)
            if entry and entry.state in (
                ProcessingState.IDENTIFIED,
                ProcessingState.ENRICHED,
            ):
                to_analyze.append(file_path)

        if not to_analyze:
            return

        # Process in batches (run in executor to not block)
        loop = asyncio.get_event_loop()

        for i, file_path in enumerate(to_analyze):
            try:
                result = await loop.run_in_executor(
                    None, analyze_audio, file_path
                )

                # Convert key to preferred format
                key_str = convert_key(
                    result.key, result.scale, self.config.key_format
                )

                await self._cache.update_analysis(
                    file_path,
                    {
                        "bpm": result.bpm,
                        "bpm_confidence": result.bpm_confidence,
                        "key": key_str,
                        "key_raw": result.full_key,
                        "key_confidence": result.key_confidence,
                    },
                )
                self.stats.analyzed += 1

            except Exception as e:
                # Analysis failure is non-fatal, just skip
                await self._cache.update_state(
                    file_path, ProcessingState.ANALYZED, f"Analysis skipped: {e}"
                )

            if self.callbacks.on_analysis_progress:
                self.callbacks.on_analysis_progress(i + 1, len(to_analyze))

        self._update_stats()

    async def _tag(
        self, files: list[tuple[Path, dict[str, Any] | None]]
    ) -> None:
        """Stage 5: Write tags and optionally rename."""
        # Get files ready for tagging
        to_tag = []
        for file_path, _ in files:
            entry = await self._cache.get(file_path)
            if entry and entry.state == ProcessingState.ANALYZED:
                to_tag.append((file_path, entry))

        if not to_tag:
            return

        for i, (file_path, entry) in enumerate(to_tag):
            try:
                # Build tag data
                tags = TagData()

                if entry.musicbrainz_response:
                    mb = entry.musicbrainz_response
                    tags.title = mb.get("title")
                    tags.artist = mb.get("artist")
                    tags.album = mb.get("album")
                    tags.year = mb.get("year")
                    tags.genre = mb.get("genre")
                    tags.comment = mb.get("id")  # Store MusicBrainz ID

                if entry.analysis_result:
                    analysis = entry.analysis_result
                    tags.bpm = analysis.get("bpm")
                    tags.key = analysis.get("key")

                if self.config.dry_run:
                    # Just log what we would do - don't mark as tagged
                    self.stats.tagged += 1
                else:
                    # Write tags
                    write_tags_atomic(
                        file_path,
                        tags,
                        backup=self.config.backup,
                    )

                    # Rename if requested
                    if self.config.rename_files:
                        rename_file(
                            file_path,
                            tags,
                            bpm=tags.bpm,
                            key=tags.key,
                        )

                    await self._cache.update_state(file_path, ProcessingState.TAGGED)
                    self.stats.tagged += 1

                # Notify completion
                if self.callbacks.on_track_complete:
                    track = entry.to_track_info()
                    self.callbacks.on_track_complete(track)

            except Exception as e:
                await self._cache.update_state(
                    file_path, ProcessingState.FAILED, str(e)
                )
                self.stats.failed += 1
                if self.callbacks.on_track_error:
                    self.callbacks.on_track_error(file_path, str(e))

            if self.callbacks.on_tag_progress:
                self.callbacks.on_tag_progress(i + 1, len(to_tag))

        self._update_stats()

    def _update_stats(self) -> None:
        """Update stats callback."""
        if self.callbacks.on_stats_update:
            self.callbacks.on_stats_update(self.stats)


async def run_pipeline(
    config: PipelineConfig,
    callbacks: PipelineCallbacks | None = None,
) -> PipelineStats:
    """Convenience function to run the pipeline.

    Args:
        config: Pipeline configuration
        callbacks: Optional progress callbacks

    Returns:
        Final pipeline statistics
    """
    pipeline = Pipeline(config, callbacks)
    return await pipeline.run()

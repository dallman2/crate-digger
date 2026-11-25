"""Parallel BPM and key extraction using librosa."""

import asyncio
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

# Try to import librosa
try:
    import librosa
    import numpy as np

    LIBROSA_AVAILABLE = True
except ImportError:
    LIBROSA_AVAILABLE = False
    librosa = None  # type: ignore
    np = None  # type: ignore


class AnalysisError(Exception):
    """Error during audio analysis."""

    pass


def check_librosa() -> bool:
    """Check if librosa is available."""
    return LIBROSA_AVAILABLE


@dataclass
class AnalysisResult:
    """Result of BPM and key analysis."""

    bpm: float
    bpm_confidence: float
    key: str
    scale: str
    key_confidence: float

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary."""
        return {
            "bpm": self.bpm,
            "bpm_confidence": self.bpm_confidence,
            "key": self.key,
            "scale": self.scale,
            "key_confidence": self.key_confidence,
        }

    @property
    def full_key(self) -> str:
        """Get full key notation (e.g., 'A minor')."""
        return f"{self.key} {self.scale}"

    @property
    def key_notation(self) -> str:
        """Get standard key notation (e.g., 'Am' or 'A')."""
        if self.scale == "minor":
            return f"{self.key}m"
        return self.key


# Key names for chroma to key conversion
KEY_NAMES = ['C', 'C#', 'D', 'D#', 'E', 'F', 'F#', 'G', 'G#', 'A', 'A#', 'B']


def _estimate_key(y: Any, sr: int) -> tuple[str, str, float]:
    """Estimate musical key using chroma features.
    
    Returns (key, scale, confidence)
    """
    # Compute chroma features
    chroma = librosa.feature.chroma_cqt(y=y, sr=sr)
    
    # Average chroma across time
    return estimate_key_from_chroma(np.mean(chroma, axis=1))


def estimate_key_from_chroma(chroma_avg: Any) -> tuple[str, str, float]:
    """Krumhansl-Schmuckler key from a 12-bin time-averaged chroma vector.

    Returns (key, scale, confidence). Also used by `crate split` for per-segment keys.
    """
    # Major and minor key profiles (Krumhansl-Schmuckler)
    major_profile = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88])
    minor_profile = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17])
    
    # Correlate with all possible keys
    major_corrs = []
    minor_corrs = []
    
    for i in range(12):
        # Rotate chroma to test each key
        rotated = np.roll(chroma_avg, -i)
        major_corrs.append(np.corrcoef(rotated, major_profile)[0, 1])
        minor_corrs.append(np.corrcoef(rotated, minor_profile)[0, 1])
    
    # Find best match
    best_major_idx = np.argmax(major_corrs)
    best_minor_idx = np.argmax(minor_corrs)
    best_major_corr = major_corrs[best_major_idx]
    best_minor_corr = minor_corrs[best_minor_idx]
    
    if best_major_corr > best_minor_corr:
        return KEY_NAMES[best_major_idx], "major", float(best_major_corr)
    else:
        return KEY_NAMES[best_minor_idx], "minor", float(best_minor_corr)


def analyze_audio(file_path: Path) -> AnalysisResult:
    """Analyze a single audio file for BPM and key.

    Args:
        file_path: Path to audio file

    Returns:
        AnalysisResult with BPM and key information

    Raises:
        AnalysisError: If analysis fails
        ImportError: If librosa is not available
    """
    if not LIBROSA_AVAILABLE:
        raise ImportError(
            "librosa not available. Install with: uv sync --extra analysis"
        )

    try:
        # Load audio (librosa handles format conversion)
        y, sr = librosa.load(file_path, sr=None, mono=True)
        
        # Extract BPM
        tempo, beat_frames = librosa.beat.beat_track(y=y, sr=sr)
        
        # tempo might be an array in newer librosa versions
        if hasattr(tempo, '__len__'):
            bpm = float(tempo[0]) if len(tempo) > 0 else 120.0
        else:
            bpm = float(tempo)
        
        # Estimate BPM confidence based on beat strength
        onset_env = librosa.onset.onset_strength(y=y, sr=sr)
        pulse = librosa.beat.plp(onset_envelope=onset_env, sr=sr)
        bpm_confidence = float(np.max(pulse)) if len(pulse) > 0 else 0.5

        # Extract key
        key, scale, key_confidence = _estimate_key(y, sr)

        return AnalysisResult(
            bpm=bpm,
            bpm_confidence=min(bpm_confidence, 1.0),
            key=key,
            scale=scale,
            key_confidence=key_confidence,
        )

    except Exception as e:
        raise AnalysisError(f"Analysis failed for {file_path}: {e}")


def _analysis_worker(file_path: Path) -> tuple[Path, AnalysisResult | None, str | None]:
    """Worker function for ProcessPoolExecutor.

    Args:
        file_path: Path to audio file

    Returns:
        Tuple of (file_path, result, error_message)
    """
    try:
        result = analyze_audio(file_path)
        return file_path, result, None
    except (AnalysisError, ImportError) as e:
        return file_path, None, str(e)
    except Exception as e:
        return file_path, None, f"Unexpected error: {e}"


def analyze_files_parallel(
    files: list[Path],
    max_workers: int = 4,
    progress_callback: Callable[[Path, bool, str | None], None] | None = None,
) -> dict[Path, tuple[AnalysisResult | None, str | None]]:
    """Analyze multiple files in parallel.

    Args:
        files: List of file paths
        max_workers: Maximum number of parallel workers
        progress_callback: Optional callback(file_path, success, error)

    Returns:
        Dict mapping file_path to (result, error_message)
    """
    if not LIBROSA_AVAILABLE:
        raise ImportError(
            "librosa not available. Install with: uv sync --extra analysis"
        )

    results: dict[Path, tuple[AnalysisResult | None, str | None]] = {}

    with ProcessPoolExecutor(max_workers=max_workers) as executor:
        future_to_path = {
            executor.submit(_analysis_worker, path): path for path in files
        }

        for future in as_completed(future_to_path):
            file_path, result, error = future.result()
            results[file_path] = (result, error)

            if progress_callback:
                progress_callback(file_path, error is None, error)

    return results


async def analyze_files_async(
    files: list[Path],
    max_workers: int = 4,
    progress_callback: Callable[[Path, bool, str | None], None] | None = None,
) -> dict[Path, tuple[AnalysisResult | None, str | None]]:
    """Async wrapper for parallel audio analysis.

    Args:
        files: List of file paths
        max_workers: Maximum number of parallel workers
        progress_callback: Optional callback(file_path, success, error)

    Returns:
        Dict mapping file_path to (result, error_message)
    """
    loop = asyncio.get_event_loop()

    return await loop.run_in_executor(
        None,
        lambda: analyze_files_parallel(files, max_workers, progress_callback),
    )


# Key conversion tables
CAMELOT_WHEEL = {
    # Minor keys (A column)
    "A minor": "8A",
    "E minor": "9A",
    "B minor": "10A",
    "F# minor": "11A",
    "Gb minor": "11A",
    "C# minor": "12A",
    "Db minor": "12A",
    "G# minor": "1A",
    "Ab minor": "1A",
    "D# minor": "2A",
    "Eb minor": "2A",
    "A# minor": "3A",
    "Bb minor": "3A",
    "F minor": "4A",
    "C minor": "5A",
    "G minor": "6A",
    "D minor": "7A",
    # Major keys (B column)
    "C major": "8B",
    "G major": "9B",
    "D major": "10B",
    "A major": "11B",
    "E major": "12B",
    "B major": "1B",
    "F# major": "2B",
    "Gb major": "2B",
    "C# major": "3B",
    "Db major": "3B",
    "G# major": "4B",
    "Ab major": "4B",
    "D# major": "5B",
    "Eb major": "5B",
    "A# major": "6B",
    "Bb major": "6B",
    "F major": "7B",
}

# Open Key is similar to Camelot but uses different numbering
OPENKEY_WHEEL = {
    # Minor keys
    "A minor": "1m",
    "E minor": "2m",
    "B minor": "3m",
    "F# minor": "4m",
    "Gb minor": "4m",
    "C# minor": "5m",
    "Db minor": "5m",
    "G# minor": "6m",
    "Ab minor": "6m",
    "D# minor": "7m",
    "Eb minor": "7m",
    "A# minor": "8m",
    "Bb minor": "8m",
    "F minor": "9m",
    "C minor": "10m",
    "G minor": "11m",
    "D minor": "12m",
    # Major keys
    "C major": "1d",
    "G major": "2d",
    "D major": "3d",
    "A major": "4d",
    "E major": "5d",
    "B major": "6d",
    "F# major": "7d",
    "Gb major": "7d",
    "C# major": "8d",
    "Db major": "8d",
    "G# major": "9d",
    "Ab major": "9d",
    "D# major": "10d",
    "Eb major": "10d",
    "A# major": "11d",
    "Bb major": "11d",
    "F major": "12d",
}


def key_to_camelot(key: str, scale: str) -> str:
    """Convert key and scale to Camelot notation.

    Args:
        key: Key name (e.g., 'A', 'F#')
        scale: Scale type ('major' or 'minor')

    Returns:
        Camelot notation (e.g., '8A', '11B')
    """
    full_key = f"{key} {scale}"
    return CAMELOT_WHEEL.get(full_key, "")


def key_to_openkey(key: str, scale: str) -> str:
    """Convert key and scale to Open Key notation.

    Args:
        key: Key name (e.g., 'A', 'F#')
        scale: Scale type ('major' or 'minor')

    Returns:
        Open Key notation (e.g., '1m', '4d')
    """
    full_key = f"{key} {scale}"
    return OPENKEY_WHEEL.get(full_key, "")


def key_to_musical(key: str, scale: str) -> str:
    """Convert key and scale to standard musical notation.

    Args:
        key: Key name (e.g., 'A', 'F#')
        scale: Scale type ('major' or 'minor')

    Returns:
        Musical notation (e.g., 'Am', 'F#')
    """
    if scale == "minor":
        return f"{key}m"
    return key


def convert_key(key: str, scale: str, format: str) -> str:
    """Convert key to specified format.

    Args:
        key: Key name (e.g., 'A', 'F#')
        scale: Scale type ('major' or 'minor')
        format: Target format ('camelot', 'openkey', or 'musical')

    Returns:
        Key in specified notation
    """
    if format == "camelot":
        return key_to_camelot(key, scale)
    elif format == "openkey":
        return key_to_openkey(key, scale)
    else:  # musical
        return key_to_musical(key, scale)


class AnalysisBatcher:
    """Batched audio analysis with progress tracking."""

    def __init__(
        self,
        max_workers: int = 4,
        batch_size: int = 50,
        key_format: str = "camelot",
    ):
        self.max_workers = max_workers
        self.batch_size = batch_size
        self.key_format = key_format
        self.completed = 0
        self.failed = 0
        self.total = 0

    async def process_files(
        self,
        files: list[Path],
        on_complete: Callable[[Path, AnalysisResult], None] | None = None,
        on_error: Callable[[Path, str], None] | None = None,
        on_batch_complete: Callable[[int, int], None] | None = None,
    ) -> dict[Path, tuple[AnalysisResult | None, str | None]]:
        """Process files in batches.

        Args:
            files: List of file paths
            on_complete: Callback(path, result) on success
            on_error: Callback(path, error_message) on failure
            on_batch_complete: Callback(completed, total) after each batch

        Returns:
            Dict mapping file_path to (result, error_message)
        """
        self.total = len(files)
        self.completed = 0
        self.failed = 0

        all_results: dict[Path, tuple[AnalysisResult | None, str | None]] = {}

        for i in range(0, len(files), self.batch_size):
            batch = files[i : i + self.batch_size]

            results = await analyze_files_async(
                batch,
                max_workers=self.max_workers,
            )

            for path, (result, error) in results.items():
                all_results[path] = (result, error)

                if error:
                    self.failed += 1
                    if on_error:
                        on_error(path, error)
                else:
                    self.completed += 1
                    if on_complete and result:
                        on_complete(path, result)

            if on_batch_complete:
                on_batch_complete(self.completed + self.failed, self.total)

        return all_results


# Convenience function to check if analysis is available
def check_essentia() -> bool:
    """Check if audio analysis is available (librosa)."""
    return LIBROSA_AVAILABLE

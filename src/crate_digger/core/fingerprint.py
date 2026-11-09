"""Parallel audio fingerprint generation using Chromaprint/fpcalc."""

import asyncio
import shutil
import subprocess
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from typing import Callable

# Check for fpcalc availability
FPCALC_PATH = shutil.which("fpcalc")


class FingerprintError(Exception):
    """Error during fingerprint generation."""

    pass


def check_fpcalc() -> bool:
    """Check if fpcalc is available."""
    return FPCALC_PATH is not None


def get_fpcalc_path() -> str:
    """Get path to fpcalc executable."""
    if FPCALC_PATH is None:
        raise FingerprintError(
            "fpcalc not found. Install Chromaprint:\n"
            "  macOS: brew install chromaprint\n"
            "  Linux: apt install libchromaprint-tools"
        )
    return FPCALC_PATH


def generate_fingerprint(
    file_path: Path,
    duration: int = 120,
) -> tuple[str, float]:
    """Generate acoustic fingerprint for a single file.

    Args:
        file_path: Path to audio file
        duration: Duration in seconds to analyze (default 120)

    Returns:
        Tuple of (fingerprint_string, actual_duration)

    Raises:
        FingerprintError: If fingerprint generation fails
    """
    fpcalc = get_fpcalc_path()

    try:
        result = subprocess.run(
            [fpcalc, "-length", str(duration), "-raw", str(file_path)],
            capture_output=True,
            text=True,
            timeout=60,
        )

        if result.returncode != 0:
            raise FingerprintError(
                f"fpcalc failed for {file_path}: {result.stderr.strip()}"
            )

        # Parse output
        fingerprint = None
        file_duration = 0.0

        for line in result.stdout.strip().split("\n"):
            if line.startswith("FINGERPRINT="):
                fingerprint = line[12:]
            elif line.startswith("DURATION="):
                try:
                    file_duration = float(line[9:])
                except ValueError:
                    pass

        if fingerprint is None:
            raise FingerprintError(f"No fingerprint in fpcalc output for {file_path}")

        return fingerprint, file_duration

    except subprocess.TimeoutExpired:
        raise FingerprintError(f"fpcalc timed out for {file_path}")
    except OSError as e:
        raise FingerprintError(f"Failed to run fpcalc for {file_path}: {e}")


def _fingerprint_worker(args: tuple[Path, int]) -> tuple[Path, str, float, str | None]:
    """Worker function for ProcessPoolExecutor.

    Args:
        args: Tuple of (file_path, duration)

    Returns:
        Tuple of (file_path, fingerprint, duration, error_message)
    """
    file_path, duration = args

    try:
        fingerprint, file_duration = generate_fingerprint(file_path, duration)
        return file_path, fingerprint, file_duration, None
    except FingerprintError as e:
        return file_path, "", 0.0, str(e)
    except Exception as e:
        return file_path, "", 0.0, f"Unexpected error: {e}"


def generate_fingerprints_parallel(
    files: list[Path],
    max_workers: int = 8,
    duration: int = 120,
    progress_callback: Callable[[Path, bool, str | None], None] | None = None,
) -> dict[Path, tuple[str, float, str | None]]:
    """Generate fingerprints for multiple files in parallel.

    Args:
        files: List of file paths
        max_workers: Maximum number of parallel workers
        duration: Duration in seconds to analyze
        progress_callback: Optional callback(file_path, success, error) called after each file

    Returns:
        Dict mapping file_path to (fingerprint, duration, error_message)
    """
    if not check_fpcalc():
        raise FingerprintError(
            "fpcalc not found. Install Chromaprint:\n"
            "  macOS: brew install chromaprint\n"
            "  Linux: apt install libchromaprint-tools"
        )

    results: dict[Path, tuple[str, float, str | None]] = {}

    with ProcessPoolExecutor(max_workers=max_workers) as executor:
        # Submit all jobs
        future_to_path = {
            executor.submit(_fingerprint_worker, (path, duration)): path
            for path in files
        }

        # Collect results as they complete
        for future in as_completed(future_to_path):
            file_path, fingerprint, file_duration, error = future.result()
            results[file_path] = (fingerprint, file_duration, error)

            if progress_callback:
                progress_callback(file_path, error is None, error)

    return results


async def generate_fingerprints_async(
    files: list[Path],
    max_workers: int = 8,
    duration: int = 120,
    progress_callback: Callable[[Path, bool, str | None], None] | None = None,
) -> dict[Path, tuple[str, float, str | None]]:
    """Async wrapper for parallel fingerprint generation.

    Runs the CPU-bound fingerprinting in a ProcessPoolExecutor while
    allowing other async tasks to run.

    Args:
        files: List of file paths
        max_workers: Maximum number of parallel workers
        duration: Duration in seconds to analyze
        progress_callback: Optional callback(file_path, success, error)

    Returns:
        Dict mapping file_path to (fingerprint, duration, error_message)
    """
    loop = asyncio.get_event_loop()

    # Run in executor to not block the event loop
    return await loop.run_in_executor(
        None,
        lambda: generate_fingerprints_parallel(
            files, max_workers, duration, progress_callback
        ),
    )


class FingerprintBatcher:
    """Batched fingerprint generation with progress tracking."""

    def __init__(
        self,
        max_workers: int = 8,
        duration: int = 120,
        batch_size: int = 100,
    ):
        self.max_workers = max_workers
        self.duration = duration
        self.batch_size = batch_size
        self.completed = 0
        self.failed = 0
        self.total = 0

    async def process_files(
        self,
        files: list[Path],
        on_complete: Callable[[Path, str, float], None] | None = None,
        on_error: Callable[[Path, str], None] | None = None,
        on_batch_complete: Callable[[int, int], None] | None = None,
    ) -> dict[Path, tuple[str, float, str | None]]:
        """Process files in batches.

        Args:
            files: List of file paths
            on_complete: Callback(path, fingerprint, duration) on success
            on_error: Callback(path, error_message) on failure
            on_batch_complete: Callback(completed, total) after each batch

        Returns:
            Dict mapping file_path to (fingerprint, duration, error_message)
        """
        self.total = len(files)
        self.completed = 0
        self.failed = 0

        all_results: dict[Path, tuple[str, float, str | None]] = {}

        # Process in batches
        for i in range(0, len(files), self.batch_size):
            batch = files[i : i + self.batch_size]

            results = await generate_fingerprints_async(
                batch,
                max_workers=self.max_workers,
                duration=self.duration,
            )

            for path, (fingerprint, duration, error) in results.items():
                all_results[path] = (fingerprint, duration, error)

                if error:
                    self.failed += 1
                    if on_error:
                        on_error(path, error)
                else:
                    self.completed += 1
                    if on_complete:
                        on_complete(path, fingerprint, duration)

            if on_batch_complete:
                on_batch_complete(self.completed + self.failed, self.total)

        return all_results

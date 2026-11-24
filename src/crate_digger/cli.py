"""CLI entry point with argparse, progress display, and sample mode."""

import argparse
import asyncio
import csv
import sys
from pathlib import Path

from rich.console import Console
from rich.live import Live
from rich.panel import Panel
from rich.progress import (
    BarColumn,
    MofNCompleteColumn,
    Progress,
    SpinnerColumn,
    TaskProgressColumn,
    TextColumn,
    TimeElapsedColumn,
    TimeRemainingColumn,
)
from rich.table import Table

from . import __version__
from .config import create_default_config_file, get_api_key, get_config_path, load_config
from .fingerprint import check_fpcalc
from .models import PipelineStats, TrackInfo
from .pipeline import PipelineCallbacks, PipelineConfig, Pipeline
from .scanner import count_by_extension, estimate_total_size, format_size, scan_directory_list

console = Console()


def create_parser() -> argparse.ArgumentParser:
    """Create the argument parser."""
    parser = argparse.ArgumentParser(
        prog="crate-digger",
        description="Music metadata reconstruction tool using acoustic fingerprinting",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Process entire library
  crate-digger ~/Music

  # Test with 50 random files (dry run)
  crate-digger --sample 50 --dry-run ~/Music

  # Process with specific API key
  crate-digger --api-key YOUR_KEY ~/Music

  # Resume interrupted processing
  crate-digger --resume ~/Music

  # Download from YouTube / YouTube Music / SoundCloud, then process
  crate-digger --url https://soundcloud.com/artist/track ~/Music/new

Environment Variables:
  ACOUSTID_API_KEY    AcoustID API key
  CRATE_DIGGER_CONFIG Path to config file

Config File:
  ~/.config/crate-digger/config.toml
""",
    )

    parser.add_argument(
        "input_directory",
        type=Path,
        nargs="?",
        help="Directory containing audio files to process "
        "(with --url: where downloads are saved; default ./crate-digger-downloads)",
    )

    parser.add_argument(
        "--url",
        action="append",
        default=[],
        metavar="URL",
        help="Download audio from a YouTube, YouTube Music or SoundCloud link "
        "(track, playlist or set) before processing. Repeatable.",
    )

    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )

    # API and authentication
    parser.add_argument(
        "--api-key",
        type=str,
        help="AcoustID API key (or set ACOUSTID_API_KEY env var)",
    )

    # Output options
    parser.add_argument(
        "--output-dir",
        type=Path,
        help="Output directory (default: in-place)",
    )
    parser.add_argument(
        "--cache-dir",
        type=Path,
        help="Cache database location (default: .crate-digger/ in input dir)",
    )
    parser.add_argument(
        "--quarantine",
        type=Path,
        help="Directory for low-confidence files",
    )

    # Processing options
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Generate report without modifying files",
    )
    parser.add_argument(
        "--key-format",
        choices=["camelot", "openkey", "musical"],
        default="camelot",
        help="Key notation format (default: camelot)",
    )
    parser.add_argument(
        "--confidence",
        type=float,
        default=0.7,
        help="Minimum AcoustID score 0.0-1.0 (default: 0.7)",
    )
    parser.add_argument(
        "--rename",
        action="store_true",
        help='Rename files to "{Artist} - {Title}" format',
    )
    parser.add_argument(
        "--backup",
        action="store_true",
        help="Keep backup of original files",
    )

    # Parallelization
    parser.add_argument(
        "--fp-workers",
        type=int,
        default=8,
        help="Fingerprint workers (default: 8)",
    )
    parser.add_argument(
        "--analysis-workers",
        type=int,
        default=4,
        help="BPM/key analysis workers (default: 4)",
    )

    # Resume and reset
    parser.add_argument(
        "--resume",
        action="store_true",
        help="Resume from last checkpoint",
    )
    parser.add_argument(
        "--reset",
        action="store_true",
        help="Clear cache and start fresh",
    )

    # Sampling
    parser.add_argument(
        "--sample",
        type=int,
        metavar="N",
        help="Process N random files only (for testing)",
    )
    parser.add_argument(
        "--seed",
        type=int,
        help="Random seed for --sample reproducibility",
    )

    # Output control
    parser.add_argument(
        "--verbose", "-v",
        action="store_true",
        help="Show detailed progress",
    )
    parser.add_argument(
        "--quiet", "-q",
        action="store_true",
        help="Suppress output except errors",
    )
    parser.add_argument(
        "--report",
        type=Path,
        help="Write CSV report to file",
    )

    # Config management
    parser.add_argument(
        "--init-config",
        action="store_true",
        help="Create default config file and exit",
    )

    # Rekordbox export
    parser.add_argument(
        "--rekordbox-xml",
        type=Path,
        metavar="PATH",
        help="Export to Rekordbox XML file (use this to import BPM/Key into Rekordbox)",
    )

    return parser


class ProgressDisplay:
    """Rich progress display for the pipeline."""

    def __init__(self, verbose: bool = False):
        self.verbose = verbose
        self.progress = Progress(
            SpinnerColumn(),
            TextColumn("[bold blue]{task.description}"),
            BarColumn(),
            MofNCompleteColumn(),
            TaskProgressColumn(),
            TimeElapsedColumn(),
            TimeRemainingColumn(),
            console=console,
        )
        self.scan_task = None
        self.fp_task = None
        self.api_task = None
        self.analysis_task = None
        self.tag_task = None

    def create_callbacks(self) -> PipelineCallbacks:
        """Create pipeline callbacks for progress updates."""
        return PipelineCallbacks(
            on_scan_complete=self._on_scan_complete,
            on_fingerprint_progress=self._on_fingerprint_progress,
            on_api_progress=self._on_api_progress,
            on_analysis_progress=self._on_analysis_progress,
            on_tag_progress=self._on_tag_progress,
            on_track_complete=self._on_track_complete,
            on_track_error=self._on_track_error,
            on_stats_update=self._on_stats_update,
        )

    def _on_scan_complete(self, total: int) -> None:
        if self.scan_task:
            self.progress.update(self.scan_task, completed=total, total=total)
        self.fp_task = self.progress.add_task("Fingerprinting", total=total)
        self.api_task = self.progress.add_task("API Enrichment", total=total)
        self.analysis_task = self.progress.add_task("BPM/Key Analysis", total=total)
        self.tag_task = self.progress.add_task("Writing Tags", total=total)

    def _on_fingerprint_progress(self, completed: int, total: int) -> None:
        if self.fp_task:
            self.progress.update(self.fp_task, completed=completed, total=total)

    def _on_api_progress(self, completed: int, total: int, stage: str) -> None:
        if self.api_task:
            self.progress.update(self.api_task, completed=completed, total=total)

    def _on_analysis_progress(self, completed: int, total: int) -> None:
        if self.analysis_task:
            self.progress.update(self.analysis_task, completed=completed, total=total)

    def _on_tag_progress(self, completed: int, total: int) -> None:
        if self.tag_task:
            self.progress.update(self.tag_task, completed=completed, total=total)

    def _on_track_complete(self, track: TrackInfo) -> None:
        if self.verbose:
            console.print(f"  [green]✓[/green] {track.file_path.name}")

    def _on_track_error(self, path: Path, error: str) -> None:
        if self.verbose:
            console.print(f"  [red]✗[/red] {path.name}: {error}")

    def _on_stats_update(self, stats: PipelineStats) -> None:
        pass

    def start_scan(self, total: int) -> None:
        """Start the scanning phase."""
        self.scan_task = self.progress.add_task("Scanning", total=total)

    def __enter__(self) -> "ProgressDisplay":
        self.progress.start()
        return self

    def __exit__(self, *args) -> None:
        self.progress.stop()


def print_summary(stats: PipelineStats, dry_run: bool = False) -> None:
    """Print final summary."""
    table = Table(title="Processing Summary")
    table.add_column("Metric", style="cyan")
    table.add_column("Count", style="green", justify="right")

    table.add_row("Total Files", str(stats.total_files))
    table.add_row("Fingerprinted", str(stats.fingerprinted))
    table.add_row("Identified", str(stats.identified))
    table.add_row("Enriched", str(stats.enriched))
    table.add_row("Analyzed", str(stats.analyzed))
    table.add_row("Tagged", str(stats.tagged))
    table.add_row("Failed", str(stats.failed))
    table.add_row("Quarantined", str(stats.quarantined))
    table.add_row("Cache Hits", str(stats.cache_hits))
    table.add_row("AcoustID API Calls", str(stats.api_calls_acoustid))
    table.add_row("MusicBrainz API Calls", str(stats.api_calls_musicbrainz))

    console.print()
    console.print(table)

    if dry_run:
        console.print("\n[yellow]Dry run - no files were modified[/yellow]")


def write_report(path: Path, stats: PipelineStats) -> None:
    """Write CSV report."""
    with open(path, "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["Metric", "Value"])
        writer.writerow(["Total Files", stats.total_files])
        writer.writerow(["Fingerprinted", stats.fingerprinted])
        writer.writerow(["Identified", stats.identified])
        writer.writerow(["Enriched", stats.enriched])
        writer.writerow(["Analyzed", stats.analyzed])
        writer.writerow(["Tagged", stats.tagged])
        writer.writerow(["Failed", stats.failed])
        writer.writerow(["Quarantined", stats.quarantined])


def download_from_urls(args: argparse.Namespace) -> int:
    """Download --url links into the input directory. Returns 0 on success."""
    from .downloader import DownloadError, UnsupportedURLError, check_downloader, download_urls

    if not check_downloader():
        console.print(
            "[red]Error:[/red] --url needs yt-dlp and ffmpeg.\n"
            "  pip install yt-dlp\n"
            "  macOS: brew install ffmpeg   Linux: apt install ffmpeg"
        )
        return 1
    try:
        files = download_urls(args.url, args.input_directory, quiet=args.quiet)
    except (UnsupportedURLError, DownloadError) as e:
        console.print(f"[red]Error:[/red] {e}")
        return 1
    if not args.quiet:
        console.print(f"Downloaded {len(files)} new file(s) to {args.input_directory}\n")
    return 0


async def run_async(args: argparse.Namespace) -> int:
    """Run the pipeline asynchronously."""
    # Load config
    config = load_config()

    # Get API key
    api_key = get_api_key(args.api_key, config)
    if not api_key:
        console.print(
            "[red]Error:[/red] No AcoustID API key found.\n"
            "Provide via --api-key, ACOUSTID_API_KEY env var, or config file.\n"
            "Get a free key at: https://acoustid.org/new-application"
        )
        return 1

    # Download any URLs first; downloads land in the input directory
    if args.url:
        if download_from_urls(args) != 0:
            return 1

    # Validate input directory
    if not args.input_directory.exists():
        console.print(f"[red]Error:[/red] Directory not found: {args.input_directory}")
        return 1

    if not args.input_directory.is_dir():
        console.print(f"[red]Error:[/red] Not a directory: {args.input_directory}")
        return 1

    # Check prerequisites
    if not check_fpcalc():
        console.print(
            "[red]Error:[/red] fpcalc not found. Install Chromaprint:\n"
            "  macOS: brew install chromaprint\n"
            "  Linux: apt install libchromaprint-tools"
        )
        return 1

    # Show what we're processing
    if not args.quiet:
        console.print(f"\n[bold]Crate-Digger v{__version__}[/bold]")
        console.print(f"Input: {args.input_directory}")
        if args.sample:
            console.print(f"Sample: {args.sample} random files")
        if args.dry_run:
            console.print("[yellow]Dry run mode - no files will be modified[/yellow]")
        console.print()

    # Quick scan to show stats
    if not args.quiet:
        console.print("Scanning directory...")
        files = scan_directory_list(args.input_directory)
        ext_counts = count_by_extension(files)
        total_size = estimate_total_size(files)

        console.print(f"  Found {len(files)} audio files ({format_size(total_size)})")
        for ext, count in sorted(ext_counts.items(), key=lambda x: -x[1]):
            console.print(f"    {ext}: {count}")
        console.print()

    # Create pipeline config
    pipeline_config = PipelineConfig(
        api_key=api_key,
        input_dir=args.input_directory,
        output_dir=args.output_dir,
        cache_dir=args.cache_dir,
        quarantine_dir=args.quarantine,
        dry_run=args.dry_run,
        rename_files=args.rename,
        backup=args.backup,
        key_format=args.key_format,
        min_confidence=args.confidence,
        sample_size=args.sample,
        sample_seed=args.seed,
        fp_workers=args.fp_workers,
        analysis_workers=args.analysis_workers,
    )

    # Run with progress display
    if args.quiet:
        pipeline = Pipeline(pipeline_config)
        stats = await pipeline.run()
    else:
        display = ProgressDisplay(verbose=args.verbose)
        callbacks = display.create_callbacks()

        with display:
            display.start_scan(0)  # Will be updated when scan completes
            pipeline = Pipeline(pipeline_config, callbacks)
            stats = await pipeline.run()

        print_summary(stats, args.dry_run)

    # Write report if requested
    if args.report:
        write_report(args.report, stats)
        console.print(f"\nReport written to: {args.report}")

    # Export to Rekordbox XML if requested
    if args.rekordbox_xml:
        from .rekordbox_xml import export_to_rekordbox_xml
        cache_path = pipeline_config.cache_dir / "cache.db"
        count = await export_to_rekordbox_xml(
            cache_path,
            args.rekordbox_xml,
            collection_name="Crate Digger Import",
        )
        console.print(f"\n[green]Exported {count} tracks to Rekordbox XML:[/green] {args.rekordbox_xml}")
        console.print("\nTo import into Rekordbox:")
        console.print("  1. Open Rekordbox")
        console.print("  2. Go to File > Import > rekordbox xml")
        console.print(f"  3. Select: {args.rekordbox_xml}")
        console.print("  4. Your tracks will appear with correct BPM and Key!")

    return 0 if stats.failed == 0 else 1


def main() -> int:
    """Main entry point."""
    parser = create_parser()
    args = parser.parse_args()

    # Handle --init-config
    if args.init_config:
        config_path = get_config_path()
        if config_path.exists():
            console.print(f"Config file already exists: {config_path}")
            return 1
        create_default_config_file(config_path)
        console.print(f"Created config file: {config_path}")
        console.print("Edit this file to add your AcoustID API key.")
        return 0

    # With --url the input directory is optional (defaults to a downloads folder)
    if args.url and args.input_directory is None:
        args.input_directory = Path("crate-digger-downloads")

    # Require input directory for normal operation
    if not hasattr(args, "input_directory") or args.input_directory is None:
        parser.print_help()
        return 1

    # Handle --reset
    if args.reset:
        cache_dir = args.cache_dir or (args.input_directory / ".crate-digger")
        cache_file = cache_dir / "cache.db"
        if cache_file.exists():
            cache_file.unlink()
            console.print(f"Cleared cache: {cache_file}")

    # Run async pipeline
    try:
        return asyncio.run(run_async(args))
    except KeyboardInterrupt:
        console.print("\n[yellow]Interrupted. Progress has been saved.[/yellow]")
        console.print("Run with --resume to continue.")
        return 130


if __name__ == "__main__":
    sys.exit(main())

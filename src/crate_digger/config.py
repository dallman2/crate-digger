"""Configuration file support and API key resolution."""

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# Use tomli for Python < 3.11, tomllib for 3.11+
if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib


# Default config file locations
DEFAULT_CONFIG_PATHS = [
    Path.home() / ".config" / "crate-digger" / "config.toml",
    Path.home() / ".crate-digger" / "config.toml",
    Path.home() / ".crate-digger.toml",
]

# Environment variable names
ENV_API_KEY = "ACOUSTID_API_KEY"
ENV_CONFIG_FILE = "CRATE_DIGGER_CONFIG"


@dataclass
class Config:
    """Application configuration."""

    # API keys
    acoustid_api_key: str | None = None

    # Default processing options
    key_format: str = "camelot"
    confidence_threshold: float = 0.7
    rename_files: bool = False
    backup: bool = False

    # Parallelization defaults
    fp_workers: int = 8
    analysis_workers: int = 4

    # Paths
    default_cache_dir: Path | None = None
    default_quarantine_dir: Path | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Config":
        """Create config from dictionary (parsed TOML)."""
        config = cls()

        # AcoustID section
        acoustid = data.get("acoustid", {})
        if "api_key" in acoustid:
            config.acoustid_api_key = acoustid["api_key"]

        # Defaults section
        defaults = data.get("defaults", {})
        if "key_format" in defaults:
            config.key_format = defaults["key_format"]
        if "confidence_threshold" in defaults:
            config.confidence_threshold = defaults["confidence_threshold"]
        if "rename_files" in defaults:
            config.rename_files = defaults["rename_files"]
        if "backup" in defaults:
            config.backup = defaults["backup"]

        # Workers section
        workers = data.get("workers", {})
        if "fingerprint" in workers:
            config.fp_workers = workers["fingerprint"]
        if "analysis" in workers:
            config.analysis_workers = workers["analysis"]

        # Paths section
        paths = data.get("paths", {})
        if "cache_dir" in paths:
            config.default_cache_dir = Path(paths["cache_dir"]).expanduser()
        if "quarantine_dir" in paths:
            config.default_quarantine_dir = Path(paths["quarantine_dir"]).expanduser()

        return config

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for serialization."""
        return {
            "acoustid": {
                "api_key": self.acoustid_api_key,
            },
            "defaults": {
                "key_format": self.key_format,
                "confidence_threshold": self.confidence_threshold,
                "rename_files": self.rename_files,
                "backup": self.backup,
            },
            "workers": {
                "fingerprint": self.fp_workers,
                "analysis": self.analysis_workers,
            },
            "paths": {
                "cache_dir": str(self.default_cache_dir) if self.default_cache_dir else None,
                "quarantine_dir": (
                    str(self.default_quarantine_dir) if self.default_quarantine_dir else None
                ),
            },
        }


def find_config_file() -> Path | None:
    """Find the configuration file.

    Checks in order:
    1. CRATE_DIGGER_CONFIG environment variable
    2. Default config paths

    Returns:
        Path to config file or None if not found
    """
    # Check environment variable
    env_path = os.environ.get(ENV_CONFIG_FILE)
    if env_path:
        path = Path(env_path).expanduser()
        if path.exists():
            return path

    # Check default locations
    for path in DEFAULT_CONFIG_PATHS:
        if path.exists():
            return path

    return None


def load_config_file(path: Path) -> Config:
    """Load configuration from a TOML file.

    Args:
        path: Path to config file

    Returns:
        Config object

    Raises:
        FileNotFoundError: If file doesn't exist
        ValueError: If file is invalid
    """
    if not path.exists():
        raise FileNotFoundError(f"Config file not found: {path}")

    try:
        with open(path, "rb") as f:
            data = tomllib.load(f)
        return Config.from_dict(data)
    except tomllib.TOMLDecodeError as e:
        raise ValueError(f"Invalid TOML in {path}: {e}")


def load_config() -> Config:
    """Load configuration from file and environment.

    Resolution order (later overrides earlier):
    1. Default values
    2. Config file (if found)
    3. Environment variables

    Returns:
        Config object
    """
    config = Config()

    # Load from config file if found
    config_path = find_config_file()
    if config_path:
        file_config = load_config_file(config_path)
        config = file_config

    # Override with environment variables
    env_api_key = os.environ.get(ENV_API_KEY)
    if env_api_key:
        config.acoustid_api_key = env_api_key

    return config


def get_api_key(
    cli_key: str | None = None,
    config: Config | None = None,
) -> str | None:
    """Get the AcoustID API key from various sources.

    Resolution order (first found wins):
    1. CLI argument
    2. Environment variable
    3. Config file

    Args:
        cli_key: API key from command line
        config: Loaded config object

    Returns:
        API key or None if not found
    """
    # CLI argument takes precedence
    if cli_key:
        return cli_key

    # Environment variable
    env_key = os.environ.get(ENV_API_KEY)
    if env_key:
        return env_key

    # Config file
    if config and config.acoustid_api_key:
        return config.acoustid_api_key

    return None


def create_default_config_file(path: Path | None = None) -> Path:
    """Create a default configuration file.

    Args:
        path: Path to create file at (defaults to first DEFAULT_CONFIG_PATHS)

    Returns:
        Path to created file
    """
    if path is None:
        path = DEFAULT_CONFIG_PATHS[0]

    # Create parent directory
    path.parent.mkdir(parents=True, exist_ok=True)

    # Default config content
    content = '''# Crate-Digger Configuration
# See: https://github.com/dallman/crate-digger

[acoustid]
# Get your free API key at: https://acoustid.org/new-application
api_key = ""

[defaults]
# Key notation format: "camelot", "openkey", or "musical"
key_format = "camelot"

# Minimum AcoustID confidence score (0.0 - 1.0)
confidence_threshold = 0.7

# Rename files to "{Artist} - {Title} ({BPM} - {Key}).ext" format
rename_files = false

# Keep backup of original files before modifying
backup = false

[workers]
# Number of parallel workers for fingerprinting (CPU-bound)
fingerprint = 8

# Number of parallel workers for BPM/key analysis (CPU-bound)
analysis = 4

# [paths]
# Optional: Override default paths
# cache_dir = "~/.cache/crate-digger"
# quarantine_dir = "~/Music/manual_review"
'''

    path.write_text(content)
    return path


def get_config_path() -> Path:
    """Get the path where config file should be stored."""
    return DEFAULT_CONFIG_PATHS[0]

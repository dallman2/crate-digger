"""Utility functions and re-exports for convenience."""

# Re-export rate limiter
from .enricher import RateLimiter

# Re-export key conversion functions
from .analyzer import (
    CAMELOT_WHEEL,
    OPENKEY_WHEEL,
    convert_key,
    key_to_camelot,
    key_to_musical,
    key_to_openkey,
)

# Re-export file utilities
from .cache import compute_file_hash
from .scanner import (
    AUDIO_EXTENSIONS,
    format_size,
    is_audio_file,
)
from .tagger import sanitize_filename, generate_filename

__all__ = [
    # Rate limiting
    "RateLimiter",
    # Key conversion
    "CAMELOT_WHEEL",
    "OPENKEY_WHEEL",
    "convert_key",
    "key_to_camelot",
    "key_to_openkey",
    "key_to_musical",
    # File utilities
    "compute_file_hash",
    "AUDIO_EXTENSIONS",
    "is_audio_file",
    "format_size",
    "sanitize_filename",
    "generate_filename",
]

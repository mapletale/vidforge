"""Application-wide constants."""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version

APP_NAME = "vidforge"

try:  # the single source of the version is pyproject.toml
    APP_VERSION = version(APP_NAME)
except PackageNotFoundError:  # running from source without installing
    APP_VERSION = "0+dev"

#: Extensions treated as video files.
VIDEO_EXTENSIONS = frozenset(
    {".mkv", ".mp4", ".avi", ".mov", ".ts", ".m2ts", ".wmv"}
)

#: Prefix of temporary files. Anything starting with it is left over from an
#: interrupted run: it is ignored when scanning and cleaned up at start.
TMP_PREFIX = ".vidforge-tmp-"

#: Allowed duration mismatch between source and result when verifying.
DURATION_TOLERANCE_SEC = 5.0
DURATION_TOLERANCE_RATIO = 0.02

#: Strict tolerance for replace mode: the original is deleted afterwards.
DURATION_TOLERANCE_STRICT_SEC = 3.0
DURATION_TOLERANCE_STRICT_RATIO = 0.005

#: How many recent events to show in the dashboard log.
EVENT_LOG_SIZE = 12

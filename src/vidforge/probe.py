"""Media file checks via ffprobe (when available)."""

from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .constants import (
    DURATION_TOLERANCE_RATIO,
    DURATION_TOLERANCE_SEC,
    DURATION_TOLERANCE_STRICT_RATIO,
    DURATION_TOLERANCE_STRICT_SEC,
)
from .tracks import SourceTracks, streams_from_ffprobe

_PROBE_TIMEOUT = 60


@dataclass(frozen=True, slots=True)
class MediaInfo:
    duration: float | None
    has_video: bool

    @property
    def usable(self) -> bool:
        return self.has_video and (self.duration is None or self.duration > 0)


class Prober:
    """ffprobe wrapper. Also works without it, in a degraded mode."""

    def __init__(self) -> None:
        self._binary = shutil.which("ffprobe")

    @property
    def available(self) -> bool:
        return self._binary is not None

    def inspect(self, path: Path) -> MediaInfo | None:
        """None: the file could not be parsed (broken, or no ffprobe)."""
        if self._binary is None:
            return None
        cmd = [
            self._binary,
            "-v", "error",
            "-show_entries", "format=duration:stream=codec_type",
            "-of", "json",
            str(path),
        ]
        try:
            proc = subprocess.run(
                cmd, capture_output=True, text=True, timeout=_PROBE_TIMEOUT
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        if proc.returncode != 0:
            return None
        try:
            data = json.loads(proc.stdout or "{}")
        except json.JSONDecodeError:
            return None

        raw_duration = (data.get("format") or {}).get("duration")
        try:
            duration = float(raw_duration) if raw_duration is not None else None
        except (TypeError, ValueError):
            duration = None

        streams = data.get("streams") or []
        has_video = any(s.get("codec_type") == "video" for s in streams)
        return MediaInfo(duration=duration, has_video=has_video)

    def tracks(self, path: Path) -> SourceTracks | None:
        """Audio and subtitle tracks of a source. None: no ffprobe or broken."""
        if self._binary is None:
            return None
        cmd = [
            self._binary,
            "-v", "error",
            "-show_entries",
            "stream=codec_type,codec_name,channels,closed_captions"
            ":stream_tags=language,title"
            ":stream_disposition=default,forced,comment",
            "-of", "json",
            str(path),
        ]
        try:
            proc = subprocess.run(
                cmd, capture_output=True, text=True, timeout=_PROBE_TIMEOUT
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        if proc.returncode != 0:
            return None
        try:
            return streams_from_ffprobe(json.loads(proc.stdout or "{}"))
        except (json.JSONDecodeError, TypeError, ValueError):
            return None

    # ------------------------------------------------------------------

    def is_playable(self, path: Path) -> bool:
        """Whether the file can be used as a finished result."""
        try:
            if path.stat().st_size <= 0:
                return False
        except OSError:
            return False
        if not self.available:
            return True  # degraded mode: judge by size only
        info = self.inspect(path)
        return info is not None and info.usable

    def verify_transcode(
        self, source: Path, result: Path, strict: bool = False
    ) -> tuple[bool, str]:
        """Checks that the result is not truncated relative to the source."""
        try:
            if result.stat().st_size <= 0:
                return False, "result is empty"
        except OSError:
            return False, "result not found"

        if not self.available:
            if strict:
                return False, "no ffprobe: cannot replace without a duration check"
            return True, ""

        result_info = self.inspect(result)
        if result_info is None or not result_info.has_video:
            return False, "ffprobe cannot read the result"

        source_info = self.inspect(source)
        if (
            source_info is None
            or source_info.duration is None
            or result_info.duration is None
        ):
            if strict:
                return False, "duration cannot be determined: replacing is not allowed"
            return True, ""

        expected = source_info.duration
        actual = result_info.duration
        if strict:
            tolerance = max(
                DURATION_TOLERANCE_STRICT_SEC,
                expected * DURATION_TOLERANCE_STRICT_RATIO,
            )
        else:
            tolerance = max(
                DURATION_TOLERANCE_SEC, expected * DURATION_TOLERANCE_RATIO
            )
        if abs(expected - actual) > tolerance:
            return (
                False,
                f"duration {actual:.0f}s instead of {expected:.0f}s",
            )
        return True, ""

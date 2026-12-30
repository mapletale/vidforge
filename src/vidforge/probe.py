"""Media file checks via ffprobe (when available)."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from dataclasses import dataclass, replace
from pathlib import Path

from .constants import (
    DURATION_TOLERANCE_RATIO,
    DURATION_TOLERANCE_SEC,
    DURATION_TOLERANCE_STRICT_RATIO,
    DURATION_TOLERANCE_STRICT_SEC,
)
from .picture import COMBED_SHARE, Picture, picture_from_ffprobe
from .tracks import SourceTracks, streams_from_ffprobe

_PROBE_TIMEOUT = 60
#: Frames in each of the three pieces decoded to look for combing.
_COMB_FRAMES = 150


@dataclass(frozen=True, slots=True)
class MediaInfo:
    duration: float | None
    has_video: bool
    audio_count: int = 0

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
        audio_count = sum(s.get("codec_type") == "audio" for s in streams)
        return MediaInfo(duration, has_video, audio_count)

    def tracks(self, path: Path) -> SourceTracks | None:
        """Audio and subtitle tracks of a source. None: no ffprobe or broken."""
        if self._binary is None:
            return None
        cmd = [
            self._binary,
            "-v", "error",
            "-show_entries",
            "stream=codec_type,codec_name,channels,closed_captions,bit_rate"
            ":stream_tags"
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

    def picture(self, path: Path) -> Picture | None:
        """The video stream: HDR, interlacing, bitrate. None: could not read."""
        if self._binary is None:
            return None
        select = ["-v", "error", "-select_streams", "V:0"]
        stream = self._first(
            [*select, "-show_streams", "-of", "json", str(path)], "streams"
        )
        if stream is None:
            return None
        picture = picture_from_ffprobe(stream)
        if picture.is_hdr:
            # HDR10 metadata often lives only in the bitstream.
            frame = self._first(
                [*select, "-read_intervals", "%+#1", "-show_frames",
                 "-of", "json", str(path)],
                "frames",
            )
            picture = picture_from_ffprobe(stream, frame)
        if picture.needs_comb_test:
            picture = replace(picture, combed=self._combing(path))
        return picture

    def _first(self, args: list[str], key: str) -> dict | None:
        try:
            proc = subprocess.run(
                [self._binary, *args],
                capture_output=True, text=True, errors="replace",
                timeout=_PROBE_TIMEOUT,
            )
            items = json.loads(proc.stdout or "{}").get(key) or []
        except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError):
            return None
        return items[0] if proc.returncode == 0 and items else None

    def _combing(self, path: Path) -> str:
        """Test decode of three short pieces: 'tff', 'bff' or '' for clean."""
        ffmpeg = shutil.which("ffmpeg")
        info = self.inspect(path)
        if ffmpeg is None or info is None:
            return ""
        length = info.duration or 0.0
        counts = {"TFF": 0, "BFF": 0, "Progressive": 0}
        for share in (0.2, 0.5, 0.8):
            cmd = [
                ffmpeg, "-hide_banner", "-nostdin", "-nostats",
                "-ss", f"{length * share:.2f}", "-i", str(path),
                "-map", "0:V:0", "-frames:v", str(_COMB_FRAMES),
                "-vf", "idet", "-f", "null", "-",
            ]
            try:
                proc = subprocess.run(
                    cmd, capture_output=True, text=True, errors="replace",
                    timeout=_PROBE_TIMEOUT,
                )
            except (OSError, subprocess.TimeoutExpired):
                continue
            lines = [x for x in proc.stderr.splitlines() if "Multi frame" in x]
            if lines:
                for key in counts:
                    match = re.search(rf"{key}:\s*(\d+)", lines[-1])
                    counts[key] += int(match.group(1)) if match else 0
        minor, major = sorted((counts["TFF"], counts["BFF"]))
        if not major or major / sum(counts.values()) < COMBED_SHARE:
            return ""
        # Real interlacing has one field order. An even mix of both means
        # thin horizontal lines in a progressive picture (drawings, titles).
        if minor > major / 4:
            return ""
        return "tff" if major == counts["TFF"] else "bff"

    # ------------------------------------------------------------------

    def has_audio_tracks(self, path: Path, expected: int) -> bool:
        """The result holds at least this many audio tracks."""
        if not self.available:
            return True
        info = self.inspect(path)
        return info is not None and info.audio_count >= expected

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

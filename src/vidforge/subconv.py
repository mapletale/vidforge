"""Preparing text subtitles for burning with custom styling.

Any text subtitles (an embedded SRT/ASS track or an external file)
are converted to ASS by ffmpeg, then their styles are recoloured
(`restyle_ass`). The resulting file is burned by both HandBrake (--ssa-burn)
and ffmpeg (the subtitles filter): both render ASS through libass, so
the result is the same.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from .tracks import ExternalSubtitle, Stream, SubtitleStyle, restyle_ass

_TIMEOUT = 600

#: Embedded tracks that carry no styling of their own.
_PLAIN_CODECS = frozenset({"subrip", "srt", "mov_text", "webvtt", "text"})


def _text_encoding(path: Path) -> str | None:
    """Non-UTF-8 .srt files (e.g. cp1251) cannot be read by ffmpeg without a hint."""
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    try:
        raw.decode("utf-8")
        return None
    except UnicodeDecodeError:
        return "CP1251"


def make_styled_ass(
    item: Stream | ExternalSubtitle,
    video: Path,
    out: Path,
    style: SubtitleStyle,
) -> str | None:
    """Writes the recoloured ASS to out. Returns an error text or None."""
    if isinstance(item, Stream) and item.is_bitmap:
        return "graphic subtitles cannot be recoloured; they will be burned as is"
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        return "no ffmpeg; subtitles will be burned without recolouring"

    command = [ffmpeg, "-nostdin", "-hide_banner", "-v", "error", "-y"]
    if isinstance(item, ExternalSubtitle):
        encoding = _text_encoding(item.path)
        if encoding:
            command += ["-sub_charenc", encoding]
        command += ["-i", str(item.path)]
        plain = item.path.suffix.lower() == ".srt"
    else:
        command += ["-i", str(video), "-map", f"0:s:{item.position}"]
        plain = item.codec in _PLAIN_CODECS
    command += ["-c:s", "ass", str(out)]

    try:
        proc = subprocess.run(
            command, capture_output=True, text=True, timeout=_TIMEOUT
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return f"could not extract subtitles: {error}"
    if proc.returncode != 0 or not out.exists():
        tail = (proc.stderr or "").strip().splitlines()[-1:] or ["?"]
        return f"could not extract subtitles: {tail[0]}"

    try:
        text = out.read_text(encoding="utf-8", errors="replace")
        out.write_text(restyle_ass(text, style, plain), encoding="utf-8")
    except OSError as error:
        return f"could not recolour subtitles: {error}"
    return None

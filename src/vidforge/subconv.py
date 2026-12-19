"""Подготовка текстовых субтитров к прожигу со своим оформлением.

Любые текстовые субтитры (встроенная дорожка SRT/ASS или внешний файл)
через ffmpeg переводятся в ASS, после чего стили перекрашиваются
(`restyle_ass`). Получившийся файл прожигают и HandBrake (--ssa-burn),
и ffmpeg (фильтр subtitles): оба рисуют ASS через libass, так что
результат одинаковый.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from .tracks import ExternalSubtitle, Stream, SubtitleStyle, restyle_ass

_TIMEOUT = 600

#: Встроенные дорожки, у которых нет своего оформления.
_PLAIN_CODECS = frozenset({"subrip", "srt", "mov_text", "webvtt", "text"})


def _text_encoding(path: Path) -> str | None:
    """Русские .srt часто в cp1251: ffmpeg без подсказки их не прочтёт."""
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
    """Пишет перекрашенный ASS в out. Возвращает текст ошибки или None."""
    if isinstance(item, Stream) and item.is_bitmap:
        return "графические субтитры перекрасить нельзя — прожгутся как есть"
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        return "нет ffmpeg — субтитры прожгутся без смены цвета"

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
        return f"не удалось извлечь субтитры: {error}"
    if proc.returncode != 0 or not out.exists():
        tail = (proc.stderr or "").strip().splitlines()[-1:] or ["?"]
        return f"не удалось извлечь субтитры: {tail[0]}"

    try:
        text = out.read_text(encoding="utf-8", errors="replace")
        out.write_text(restyle_ass(text, style, plain), encoding="utf-8")
    except OSError as error:
        return f"не удалось перекрасить субтитры: {error}"
    return None

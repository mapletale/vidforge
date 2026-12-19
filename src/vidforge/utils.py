"""Мелкие утилиты: форматирование, пути, безопасное удаление."""

from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

_UNITS = ("B", "KB", "MB", "GB", "TB", "PB")


def human_size(num_bytes: float) -> str:
    """1536 -> '1.50 KB'."""
    value = float(max(num_bytes, 0))
    index = 0
    while value >= 1024 and index < len(_UNITS) - 1:
        value /= 1024
        index += 1
    return f"{value:.2f} {_UNITS[index]}"


def human_time(seconds: float | None) -> str:
    """3671 -> '01:01:11'. None -> '--:--'."""
    if seconds is None or seconds < 0:
        return "--:--"
    seconds = int(seconds)
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def expand_user_path(raw: str) -> Path:
    """Нормализует путь, введённый человеком.

    Терминал при drag-and-drop добавляет кавычки и экранирует пробелы
    обратным слэшем — снимаем и то, и другое.
    """
    text = raw.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        text = text[1:-1]
    text = re.sub(r"\\(.)", r"\1", text)
    text = text.strip()
    return Path(os.path.expandvars(text)).expanduser()


def unique_path(path: Path) -> Path:
    """Возвращает путь, которого точно не существует: 'a.mp4' -> 'a (2).mp4'."""
    if not path.exists():
        return path
    stem, suffix, parent = path.stem, path.suffix, path.parent
    counter = 2
    while True:
        candidate = parent / f"{stem} ({counter}){suffix}"
        if not candidate.exists():
            return candidate
        counter += 1


def quiet_unlink(path: Path | None) -> None:
    """Удаляет файл, молча игнорируя его отсутствие."""
    if path is None:
        return
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    except OSError:
        pass


def free_space(path: Path) -> int:
    """Свободное место на томе, где лежит path (существующий предок)."""
    probe = path
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    try:
        return shutil.disk_usage(probe).free
    except OSError:
        return 0


def same_filesystem(first: Path, second: Path) -> bool:
    try:
        return first.stat().st_dev == second.stat().st_dev
    except OSError:
        return False


def shorten_middle(text: str, width: int) -> str:
    """Обрезает строку по центру, сохраняя начало и конец имени файла."""
    if width <= 3 or len(text) <= width:
        return text
    head = (width - 1) // 2
    tail = width - 1 - head
    return f"{text[:head]}…{text[-tail:]}"

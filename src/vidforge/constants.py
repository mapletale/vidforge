"""Глобальные константы приложения."""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version

APP_NAME = "vidforge"

try:  # единственный источник версии — pyproject.toml
    APP_VERSION = version(APP_NAME)
except PackageNotFoundError:  # запуск из исходников без установки
    APP_VERSION = "0+dev"

#: Расширения, которые считаем видеофайлами.
VIDEO_EXTENSIONS = frozenset(
    {".mkv", ".mp4", ".avi", ".mov", ".ts", ".m2ts", ".wmv"}
)

#: Префикс временных файлов. Всё, что с ним начинается, — мусор от прерванных
#: запусков: он игнорируется при сканировании и подчищается на старте.
TMP_PREFIX = ".vidforge-tmp-"

#: Допустимое расхождение длительности исходника и результата при проверке.
DURATION_TOLERANCE_SEC = 5.0
DURATION_TOLERANCE_RATIO = 0.02

#: Strict tolerance for replace mode: the original is deleted afterwards.
DURATION_TOLERANCE_STRICT_SEC = 3.0
DURATION_TOLERANCE_STRICT_RATIO = 0.005

#: Сколько последних событий показывать в панели журнала.
EVENT_LOG_SIZE = 12

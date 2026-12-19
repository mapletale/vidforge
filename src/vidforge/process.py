"""Общая работа с дочерними процессами: запуск, остановка, чтение вывода."""

from __future__ import annotations

import contextlib
import re
import shutil
import signal
import subprocess
import threading
from collections.abc import Iterator
from typing import IO

_SPLIT_RE = re.compile(r"[\r\n]")


class Stopped(Exception):
    """Запуск отменён до старта процесса."""


class ManagedProcess:
    """Владеет дочерним процессом и умеет корректно его останавливать.

    Гонка «stop() пришёл ровно в момент запуска» разруливается явно:
    после старта мы ещё раз проверяем флаг и при необходимости
    немедленно гасим только что порождённый процесс.
    """

    def __init__(self) -> None:
        self._process: subprocess.Popen | None = None
        self._lock = threading.Lock()
        self._stopped = False

    @property
    def stopped(self) -> bool:
        with self._lock:
            return self._stopped

    def spawn(self, command: list[str], **kwargs) -> subprocess.Popen:
        with self._lock:
            if self._stopped:
                raise Stopped
        process = subprocess.Popen(command, **kwargs)
        with self._lock:
            self._process = process
            stopped = self._stopped
        if stopped:
            self._terminate(process)
        return process

    def stop(self) -> None:
        with self._lock:
            self._stopped = True
            process = self._process
        self._terminate(process)

    @staticmethod
    def _terminate(process: subprocess.Popen | None) -> None:
        if process is None or process.poll() is not None:
            return
        try:
            process.send_signal(signal.SIGTERM)
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                process.kill()
                process.wait(timeout=10)
        except OSError:
            pass


def iter_chunks(stream: IO[str], size: int = 256) -> Iterator[str]:
    """Читает поток кусками и режет по \\r и \\n.

    Кодировщики рисуют прогресс возвратом каретки, поэтому построчное
    чтение не годится — строка прогресса не заканчивается переводом строки.
    """
    buffer = ""
    while True:
        chunk = stream.read(size)
        if not chunk:
            break
        buffer += chunk
        parts = _SPLIT_RE.split(buffer)
        buffer = parts.pop()
        yield from parts
    if buffer:
        yield buffer


def with_priority(
    command: list[str], nice: int = 0, idle_io: bool = False
) -> list[str]:
    """Оборачивает команду в nice/ionice — для фоновых ночных прогонов.

    Обёртка внешними утилитами надёжнее, чем preexec_fn: в многопоточной
    программе вызывать что-либо между fork и exec небезопасно.
    """
    if nice == 0 and not idle_io:
        return command
    wrapped = list(command)
    if idle_io and shutil.which("ionice"):
        wrapped = ["ionice", "-c", "3", *wrapped]
    if nice and shutil.which("nice"):
        wrapped = ["nice", "-n", str(nice), *wrapped]
    return wrapped

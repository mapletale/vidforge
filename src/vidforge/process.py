"""Child process handling: start, stop, reading output."""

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
    """The run was cancelled before the process started."""


class ManagedProcess:
    """Owns a child process and knows how to stop it properly.

    The race "stop() arrives exactly as the process starts" is handled
    explicitly: after starting we check the flag again and, if needed,
    immediately terminate the freshly spawned process.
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
    """Reads a stream in chunks and splits on \\r and \\n.

    Encoders draw progress with carriage returns, so line-based reading
    does not work: a progress line never ends with a newline.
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
    """Wraps a command in nice/ionice for background night runs.

    Wrapping with external tools is safer than preexec_fn: calling anything
    between fork and exec in a multithreaded program is unsafe.
    """
    if nice == 0 and not idle_io:
        return command
    wrapped = list(command)
    if idle_io and shutil.which("ionice"):
        wrapped = ["ionice", "-c", "3", *wrapped]
    if nice and shutil.which("nice"):
        wrapped = ["nice", "-n", str(nice), *wrapped]
    return wrapped

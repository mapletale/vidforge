"""Запуск HandBrakeCLI и разбор его прогресса.

Сами команды лежат в пресетах. Встроенные HandBrake-пресеты порождаются
скриптом dev/generate_presets.py из рецептов bash-версии.
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path

from .process import ManagedProcess, Stopped, iter_chunks, with_priority

_PROGRESS_RE = re.compile(r"(\d{1,3}\.\d{2})\s*%")
_ETA_RE = re.compile(r"ETA\s+(\d+)h(\d+)m(\d+)s")
_FPS_RE = re.compile(r"avg\s+([\d.]+)\s*fps")

ProgressCallback = Callable[[float, float | None, float | None], None]


class EncoderRun(ManagedProcess):
    """Один или несколько последовательных запусков HandBrakeCLI."""

    def __init__(
        self,
        commands: Sequence[Sequence[str]] | Sequence[str],
        log_path: Path,
        on_progress: ProgressCallback | None = None,
        weights: Sequence[float] | None = None,
        nice: int = 0,
        idle_io: bool = False,
    ) -> None:
        super().__init__()
        # Допускаем и одну команду списком строк, и список команд.
        if commands and isinstance(commands[0], str):
            self.commands: list[list[str]] = [list(commands)]  # type: ignore[arg-type]
        else:
            self.commands = [list(item) for item in commands]  # type: ignore[arg-type]
        self.log_path = log_path
        self.on_progress = on_progress
        raw = list(weights) if weights else [1.0] * len(self.commands)
        total = sum(max(value, 0.0) for value in raw) or 1.0
        self.shares = [max(value, 0.0) / total for value in raw]
        self.nice = nice
        self.idle_io = idle_io

    def run(self) -> int:
        with self.log_path.open("w", encoding="utf-8", errors="replace") as log:
            base = 0.0
            for index, command in enumerate(self.commands):
                wrapped = with_priority(command, self.nice, self.idle_io)
                if len(self.commands) > 1:
                    log.write(f"=== проход {index + 1} ===\n")
                log.write(" ".join(wrapped) + "\n\n")
                log.flush()
                code = self._run_one(wrapped, log, base, self.shares[index])
                if code != 0:
                    log.write(f"\nкод возврата {code}\n")
                    return code
                base += self.shares[index]
        return 0

    def _run_one(self, command: list[str], log, base: float, share: float) -> int:
        try:
            process = self.spawn(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                start_new_session=True,
                text=True,
                errors="replace",
                bufsize=1,
            )
        except Stopped:
            return 130
        except OSError as error:
            log.write(f"\nНе удалось запустить HandBrakeCLI: {error}\n")
            return 127

        assert process.stdout is not None
        try:
            for line in iter_chunks(process.stdout):
                self._handle_line(line, log, base, share)
        finally:
            process.stdout.close()
        return process.wait()

    def _handle_line(self, line: str, log, base: float, share: float) -> None:
        stripped = line.strip()
        if not stripped:
            return
        # Строки прогресса в лог не пишем — иначе он раздувается до мегабайт.
        match = _PROGRESS_RE.search(stripped)
        if match and "Encoding" in stripped:
            if self.on_progress is not None:
                eta = None
                eta_match = _ETA_RE.search(stripped)
                if eta_match:
                    hours, minutes, seconds = (
                        int(value) for value in eta_match.groups()
                    )
                    eta = (hours * 3600 + minutes * 60 + seconds) / max(share, 1e-6)
                fps_match = _FPS_RE.search(stripped)
                fps = float(fps_match.group(1)) if fps_match else None
                inner = float(match.group(1)) / 100
                self.on_progress((base + inner * share) * 100, eta, fps)
            return
        log.write(stripped + "\n")

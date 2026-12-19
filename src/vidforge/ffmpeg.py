"""Движок ffmpeg: многопроходное кодирование по шаблону из пресета."""

from __future__ import annotations

import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path

from .presets.model import Preset, Substitutions, expand
from .process import ManagedProcess, Stopped, iter_chunks, with_priority

ProgressCallback = Callable[[float, float | None, float | None], None]


def _parse_progress(line: str) -> tuple[str, str] | None:
    """ffmpeg -progress выдаёт строки вида ключ=значение."""
    if "=" not in line:
        return None
    key, _, value = line.partition("=")
    return key.strip(), value.strip()


class FfmpegRun(ManagedProcess):
    """Запуск всех проходов пресета для одного файла."""

    def __init__(
        self,
        preset: Preset,
        source: Path,
        destination: Path,
        log_path: Path,
        on_progress: ProgressCallback | None = None,
        duration: float | None = None,
        threads: int = 1,
        nice: int = 0,
        idle_io: bool = False,
        splices: dict[str, list[str]] | None = None,
        burn: str = "",
    ) -> None:
        super().__init__()
        self.preset = preset
        self.source = source
        self.destination = destination
        self.log_path = log_path
        self.on_progress = on_progress
        self.duration = duration if duration and duration > 0 else None
        self.threads = threads
        self.nice = nice
        self.idle_io = idle_io
        self.splices = dict(splices or {})
        self.burn = burn

    # ------------------------------------------------------------------

    def run(self) -> int:
        # Файлы статистики двухпроходного режима живут в своей временной
        # папке: имена у ffmpeg предсказуемые, и параллельные задачи
        # затирали бы друг другу статистику.
        with tempfile.TemporaryDirectory(prefix="vidforge-pass-") as workdir:
            work = Path(workdir)
            values = Substitutions(
                input=self.source,
                output=self.destination,
                passlog=work / "stats",
                workdir=work,
                threads=self.threads,
                splices=self.splices,
                burn=self.burn,
            )
            with self.log_path.open(
                "w", encoding="utf-8", errors="replace"
            ) as log:
                return self._run_passes(values, log)

    def _run_passes(self, values: Substitutions, log) -> int:
        total_weight = self.preset.total_weight
        done_weight = 0.0

        for index, spec in enumerate(self.preset.passes, start=1):
            label = spec.label or f"проход {index}"
            command = with_priority(
                [
                    "ffmpeg",
                    "-hide_banner",
                    "-nostdin",
                    "-nostats",
                    "-progress", "pipe:1",
                    "-y",
                    *expand(spec.args, values),
                ],
                nice=self.nice,
                idle_io=self.idle_io,
            )
            log.write(f"=== {label} ===\n")
            log.write(" ".join(command) + "\n\n")
            log.flush()

            share = max(spec.weight, 0.0) / total_weight
            code = self._run_pass(command, log, done_weight, share)
            if code != 0:
                log.write(f"\n{label}: код возврата {code}\n")
                return code
            done_weight += share

        return 0

    def _run_pass(
        self, command: list[str], log, base: float, share: float
    ) -> int:
        try:
            process = self.spawn(
                command,
                stdout=subprocess.PIPE,
                stderr=log,
                stdin=subprocess.DEVNULL,
                start_new_session=True,
                text=True,
                errors="replace",
                bufsize=1,
            )
        except Stopped:
            return 130
        except OSError as error:
            log.write(f"\nНе удалось запустить ffmpeg: {error}\n")
            return 127

        assert process.stdout is not None
        speed: float | None = None
        try:
            for line in iter_chunks(process.stdout):
                parsed = _parse_progress(line)
                if parsed is None:
                    continue
                key, value = parsed
                if key == "speed":
                    try:
                        speed = float(value.rstrip("x"))
                    except ValueError:
                        speed = None
                elif key == "out_time_us" and self.duration:
                    self._report(base, share, value, speed)
        finally:
            process.stdout.close()

        return process.wait()

    def _report(
        self, base: float, share: float, raw_time: str, speed: float | None
    ) -> None:
        if self.on_progress is None:
            return
        try:
            seconds = int(raw_time) / 1_000_000
        except ValueError:
            return
        assert self.duration is not None
        inner = min(max(seconds / self.duration, 0.0), 1.0)
        percent = (base + inner * share) * 100

        # Скорость роста общего процента: внутри прохода доля растёт как
        # speed/duration, а её вклад в общий прогресс равен share.
        eta = None
        if speed and speed > 0:
            rate = share * speed / self.duration
            if rate > 0:
                eta = (1.0 - (base + inner * share)) / rate
        self.on_progress(percent, eta, None)

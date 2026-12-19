"""Выбор движка под конкретную задачу.

Единая точка, где решается, чем кодировать: встроенным профилем
HandBrake или пресетом из файла (HandBrake либо ffmpeg).
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from .config import EncodeConfig
from .ffmpeg import FfmpegRun
from .handbrake import EncoderRun
from .presets.model import Engine, Substitutions, expand

ProgressCallback = Callable[[float, float | None, float | None], None]


class Runner(Protocol):
    def run(self) -> int: ...
    def stop(self) -> None: ...


def build_runner(
    config: EncodeConfig,
    source: Path,
    destination: Path,
    log_path: Path,
    on_progress: ProgressCallback | None = None,
    duration: float | None = None,
    workdir: Path | None = None,
    splices: dict[str, list[str]] | None = None,
    burn: str = "",
) -> Runner:
    preset = config.preset
    threads = config.threads_per_job

    if preset.engine is Engine.FFMPEG:
        return FfmpegRun(
            preset=preset,
            source=source,
            destination=destination,
            log_path=log_path,
            on_progress=on_progress,
            duration=duration,
            threads=threads,
            nice=config.nice,
            idle_io=config.idle_io,
            splices=splices,
            burn=burn,
        )

    values = Substitutions(
        input=source,
        output=destination,
        passlog=(workdir or destination.parent) / f"{destination.stem}.stats",
        workdir=workdir or destination.parent,
        threads=threads,
        splices=dict(splices or {}),
        burn=burn,
    )
    commands = [
        [Engine.HANDBRAKE.binary, *expand(spec.args, values)]
        for spec in preset.passes
    ]
    return EncoderRun(
        commands,
        log_path,
        on_progress,
        weights=[spec.weight for spec in preset.passes],
        nice=config.nice,
        idle_io=config.idle_io,
    )

"""Обработка одного файла: временный файл → проверка → атомарная замена.

Порядок операций подобран так, чтобы оригинал исчезал только после того,
как результат уже проверен и лежит на своём месте.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from time import monotonic

from .config import EncodeConfig
from .constants import TMP_PREFIX
from .discovery import Task, TaskState
from .engines import Runner, build_runner
from .journal import Journal, RunLog
from .presets.model import Engine
from .probe import Prober
from .subconv import make_styled_ass
from .tracks import (
    ExternalSubtitle,
    Stream,
    SubtitleMode,
    TrackSelection,
    find_external_subtitles,
    render_ffmpeg,
    render_handbrake,
    select_tracks,
)
from .utils import quiet_unlink

#: (task, percent, eta, fps)
ProgressHook = Callable[[Task, float, float | None, float | None], None]


@dataclass(slots=True)
class WorkerContext:
    config: EncodeConfig
    journal: Journal
    run_log: RunLog
    prober: Prober
    cancel_event: threading.Event


def select_for(
    config: EncodeConfig, prober: Prober, source: Path
) -> TrackSelection | None:
    """Выбор дорожек для файла. None — пресет не умеет принимать выбор."""
    if not config.preset.supports_tracks:
        return None
    policy = config.tracks
    externals = find_external_subtitles(source) if policy.external_subtitles else []
    selection = select_tracks(
        policy,
        prober.tracks(source) if prober.available else None,
        externals,
        container=config.preset.container,
    )
    burned = selection.burned
    if policy.style is not None and isinstance(burned, Stream) and burned.is_bitmap:
        selection.notes.append(
            "это графические субтитры: прожгутся как есть, цвет и шрифт "
            "к ним не применить"
        )
    return selection


def apply_style(
    selection: TrackSelection, config: EncodeConfig, source: Path, workdir: Path
) -> None:
    """Подменяет прожигаемые текстовые субтитры перекрашенным ASS."""
    style = config.tracks.style
    burned = selection.burned
    if (
        style is None
        or selection.mode is not SubtitleMode.BURN
        or burned is None
        or (isinstance(burned, Stream) and burned.is_bitmap)
    ):
        return
    styled = workdir / "styled.ass"
    problem = make_styled_ass(burned, source, styled, style)
    if problem:
        selection.notes.append(problem)
        return
    selection.subtitles = []
    selection.external = [
        ExternalSubtitle(styled, burned.language, tail=".styled.ass")
    ]


class Transcoder:
    def __init__(self, context: WorkerContext) -> None:
        self.ctx = context
        self._runs: dict[int, Runner] = {}
        self._lock = threading.Lock()

    # -- управление ------------------------------------------------------

    def cancel_all(self) -> None:
        self.ctx.cancel_event.set()
        with self._lock:
            runs = list(self._runs.values())
        for run in runs:
            run.stop()

    # -- основной сценарий -----------------------------------------------

    def process(self, task: Task, on_progress: ProgressHook | None = None) -> Task:
        if self.ctx.cancel_event.is_set():
            task.state = TaskState.CANCELLED
            task.reason = "отменено пользователем"
            return task

        config = self.ctx.config
        started = monotonic()
        temp_path: Path | None = None

        try:
            task.target.parent.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            return self._fail(task, f"нет доступа к папке назначения: {error}")

        # Временный файл лежит рядом с результатом — значит финальный
        # os.replace() будет атомарным переименованием внутри одной ФС.
        temp_path = task.target.parent / (
            f"{TMP_PREFIX}{uuid.uuid4().hex[:12]}{task.target.suffix}"
        )

        log_path = self.ctx.run_log.encoder_log_path(task.source)

        def progress_proxy(percent: float, eta: float | None, fps: float | None):
            if on_progress is not None:
                on_progress(task, percent, eta, fps)

        # Длительность нужна ffmpeg-движку: он считает процент по времени,
        # а не по кадрам, и без неё прогресс показать нечем.
        duration = None
        if config.preset.engine.value == "ffmpeg" and self.ctx.prober.available:
            info = self.ctx.prober.inspect(task.source)
            duration = info.duration if info else None

        # Ссылки на субтитры и исходник с безопасными именами живут во
        # временной папке только на время кодирования этого файла.
        linkdir = Path(tempfile.mkdtemp(prefix="vidforge-tracks-"))
        try:
            splices: dict[str, list[str]] = {}
            burn = ""
            selection = select_for(config, self.ctx.prober, task.source)
            if selection is not None:
                apply_style(selection, config, task.source, linkdir)
                if config.preset.engine is Engine.FFMPEG:
                    splices, burn = render_ffmpeg(
                        selection, task.source, linkdir, config.preset.container
                    )
                else:
                    splices = render_handbrake(selection, linkdir)
                for line in selection.describe():
                    self.ctx.run_log.write(f"ДОРОЖКИ   {task.source.name}: {line}")

            run = build_runner(
                config,
                task.source,
                temp_path,
                log_path,
                progress_proxy,
                duration=duration,
                workdir=task.target.parent,
                splices=splices,
                burn=burn,
            )
            with self._lock:
                self._runs[id(task)] = run
            try:
                return_code = run.run()
            finally:
                with self._lock:
                    self._runs.pop(id(task), None)
        finally:
            shutil.rmtree(linkdir, ignore_errors=True)

        if self.ctx.cancel_event.is_set():
            quiet_unlink(temp_path)
            task.state = TaskState.CANCELLED
            task.reason = "прервано"
            self.ctx.run_log.write(f"ОТМЕНА    {task.source}")
            return task

        if return_code != 0:
            quiet_unlink(temp_path)
            return self._fail(
                task,
                f"{config.preset.engine.binary} вернул код {return_code}, "
                f"лог: {log_path.name}",
            )

        ok, problem = self.ctx.prober.verify_transcode(
            task.source, temp_path, strict=config.replace
        )
        if not ok:
            quiet_unlink(temp_path)
            return self._fail(task, f"проверка не пройдена: {problem}")

        try:
            output_size = temp_path.stat().st_size
        except OSError:
            quiet_unlink(temp_path)
            return self._fail(task, "результат исчез после кодирования")

        try:
            self._commit(task, temp_path)
        except OSError as error:
            quiet_unlink(temp_path)
            return self._fail(task, f"не удалось сохранить результат: {error}")

        task.state = TaskState.SUCCESS
        task.elapsed = monotonic() - started
        task.output_size = output_size
        self.ctx.journal.record(task.target, config.profile_id, task.size)
        self.ctx.run_log.write(
            f"УСПЕХ     {task.source} -> {task.target.name} "
            f"({task.size} -> {output_size} байт, {task.elapsed:.0f}с)"
        )
        return task

    # -- вспомогательное --------------------------------------------------

    def _commit(self, task: Task, temp_path: Path) -> None:
        """Ставит результат на место и только потом убирает оригинал.

        os.replace атомарен в пределах файловой системы: либо на месте
        старый файл, либо новый — промежуточного состояния не бывает.
        """
        config = self.ctx.config
        source = task.source
        target = task.target

        if not config.replace:
            os.replace(temp_path, target)
            return

        if source.resolve() == target.resolve():
            # Исходник уже .mp4 — просто подменяем его содержимое.
            os.replace(temp_path, target)
            return

        os.replace(temp_path, target)
        # Результат на месте и проверен — только теперь удаляем оригинал.
        try:
            source.unlink()
        except OSError as error:
            self.ctx.run_log.write(
                f"ВНИМАНИЕ  оригинал не удалён: {source} ({error})"
            )

    def _fail(self, task: Task, reason: str) -> Task:
        task.state = TaskState.FAILED
        task.reason = reason
        self.ctx.run_log.write(f"ОШИБКА    {task.source} — {reason}")
        return task

"""Processing one file: temporary file -> verification -> atomic replace.

The order of operations is chosen so that the original disappears only
after the result has been verified and is in its final place.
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
    """Track selection for a file. None means the preset cannot take a selection."""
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
            "these are graphic subtitles: they will be burned as is, colour and "
            "font cannot be applied"
        )
    return selection


def apply_style(
    selection: TrackSelection, config: EncodeConfig, source: Path, workdir: Path
) -> None:
    """Replaces the burned text subtitles with a recoloured ASS."""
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

    # -- control ---------------------------------------------------------

    def cancel_all(self) -> None:
        self.ctx.cancel_event.set()
        with self._lock:
            runs = list(self._runs.values())
        for run in runs:
            run.stop()

    # -- main flow -------------------------------------------------------

    def process(self, task: Task, on_progress: ProgressHook | None = None) -> Task:
        if self.ctx.cancel_event.is_set():
            task.state = TaskState.CANCELLED
            task.reason = "cancelled by user"
            return task

        config = self.ctx.config
        started = monotonic()
        temp_path: Path | None = None

        try:
            task.target.parent.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            return self._fail(task, f"no access to the output folder: {error}")

        # The temporary file sits next to the result, so the final
        # os.replace() is an atomic rename within one filesystem.
        temp_path = task.target.parent / (
            f"{TMP_PREFIX}{uuid.uuid4().hex[:12]}{task.target.suffix}"
        )

        log_path = self.ctx.run_log.encoder_log_path(task.source)

        def progress_proxy(percent: float, eta: float | None, fps: float | None):
            if on_progress is not None:
                on_progress(task, percent, eta, fps)

        # The ffmpeg engine needs the duration: it computes the percentage
        # from time, not frames, and without it there is no progress.
        duration = None
        if config.preset.engine.value == "ffmpeg" and self.ctx.prober.available:
            info = self.ctx.prober.inspect(task.source)
            duration = info.duration if info else None

        # Links to subtitles and the source with safe names live in a
        # temporary folder only while this file is being encoded.
        linkdir = Path(tempfile.mkdtemp(prefix="vidforge-tracks-"))
        try:
            splices: dict[str, list[str]] = {}
            burn = ""
            selection = select_for(config, self.ctx.prober, task.source)
            if selection is not None:
                apply_style(selection, config, task.source, linkdir)
                if config.preset.engine is Engine.FFMPEG:
                    splices, burn = render_ffmpeg(
                        selection,
                        task.source,
                        linkdir,
                        config.preset.container,
                        copy_audio=config.preset.copies_audio,
                        extra_inputs=config.preset.takes_inputs,
                    )
                else:
                    splices = render_handbrake(selection, linkdir)
                for line in selection.describe():
                    self.ctx.run_log.write(f"TRACKS    {task.source.name}: {line}")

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
            task.reason = "interrupted"
            self.ctx.run_log.write(f"CANCELLED {task.source}")
            return task

        if return_code != 0:
            quiet_unlink(temp_path)
            return self._fail(
                task,
                f"{config.preset.engine.binary} exited with code {return_code}, "
                f"log: {log_path.name}",
            )

        ok, problem = self.ctx.prober.verify_transcode(
            task.source, temp_path, strict=config.replace
        )
        if not ok:
            quiet_unlink(temp_path)
            return self._fail(task, f"verification failed: {problem}")

        try:
            output_size = temp_path.stat().st_size
        except OSError:
            quiet_unlink(temp_path)
            return self._fail(task, "the result disappeared after encoding")

        try:
            self._commit(task, temp_path)
        except OSError as error:
            quiet_unlink(temp_path)
            return self._fail(task, f"could not save the result: {error}")

        task.state = TaskState.SUCCESS
        task.elapsed = monotonic() - started
        task.output_size = output_size
        self.ctx.journal.record(task.target, config.profile_id, task.size)
        self.ctx.run_log.write(
            f"SUCCESS   {task.source} -> {task.target.name} "
            f"({task.size} -> {output_size} bytes, {task.elapsed:.0f}s)"
        )
        return task

    # -- helpers ---------------------------------------------------------

    def _commit(self, task: Task, temp_path: Path) -> None:
        """Puts the result in place and only then removes the original.

        os.replace is atomic within a filesystem: either the old file
        or the new one is in place, there is no intermediate state.
        """
        config = self.ctx.config
        source = task.source
        target = task.target

        if not config.replace:
            os.replace(temp_path, target)
            return

        if source.resolve() == target.resolve():
            # The source is already .mp4: just replace its contents.
            os.replace(temp_path, target)
            return

        os.replace(temp_path, target)
        # The result is in place and verified: only now delete the original.
        try:
            source.unlink()
        except OSError as error:
            self.ctx.run_log.write(
                f"WARNING   original not deleted: {source} ({error})"
            )

    def _fail(self, task: Task, reason: str) -> Task:
        task.state = TaskState.FAILED
        task.reason = reason
        self.ctx.run_log.write(f"ERROR     {task.source} - {reason}")
        return task

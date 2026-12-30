"""Processing one file: temporary file -> verification -> atomic replace.

The order of operations is chosen so that the original disappears only
after the result has been verified and is in its final place.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from time import monotonic

from .config import EncodeConfig
from .discovery import Task, TaskState, temp_name
from .engines import Runner, build_runner
from .journal import Journal, RunLog
from .picture import Picture, ffmpeg_fix, handbrake_fix
from .presets.model import Engine
from .probe import Prober
from .sizing import SizePlan, plan_size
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
from .utils import human_size, quiet_unlink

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


class CannotEncode(Exception):
    """The preset cannot handle this file; the original is left alone."""


@dataclass(slots=True)
class EncodePlan:
    """Everything the preset template needs to know about one file."""

    selection: TrackSelection | None
    splices: dict[str, list[str]] = field(default_factory=dict)
    burn: str = ""
    inline: dict[str, str] = field(default_factory=dict)
    picture: Picture | None = None
    size: SizePlan | None = None
    #: Lines for the run log and for --dry-run.
    lines: list[str] = field(default_factory=list)


def plan_encode(
    config: EncodeConfig,
    prober: Prober,
    source: Path,
    linkdir: Path,
    selection: TrackSelection | None,
) -> EncodePlan:
    """Turns the track selection and the source picture into arguments."""
    preset = config.preset
    plan = EncodePlan(selection)
    plan.picture = prober.picture(source)

    if preset.size is not None:
        info = prober.inspect(source)
        if selection is None or info is None or not info.duration:
            raise CannotEncode(
                "the duration is unknown, so the bitrate for the target size "
                "cannot be computed"
            )
        plan.size = plan_size(
            preset.size,
            info.duration,
            source.stat().st_size,
            plan.picture,
            selection,
        )
        plan.inline["video_kbps"] = str(plan.size.video_kbps)

    if preset.engine is Engine.FFMPEG:
        fix = ffmpeg_fix(plan.picture, preset.hdr)
        if selection is not None:
            plan.splices, plan.burn = render_ffmpeg(
                selection,
                source,
                linkdir,
                preset.container,
                copy_audio=preset.copies_audio,
                extra_inputs=preset.takes_inputs,
            )
    else:
        fix = handbrake_fix(plan.picture, preset.hdr)
        if selection is not None:
            plan.splices = render_handbrake(selection, linkdir)
            if plan.size is not None:
                plan.splices["{audio}"] += plan.size.audio_args
    plan.splices["{filters}"] = fix.filters
    plan.inline |= {
        "deinterlace": fix.deinterlace,
        "tonemap": fix.tonemap,
        "hdr_metadata": fix.hdr10,
    }

    if selection is not None:
        plan.lines += selection.describe()
    if preset.adapts_picture:
        plan.lines += fix.notes
    elif plan.picture is not None and plan.picture.wrong_colours:
        plan.lines += [note for note in fix.notes if note.startswith("!")]
    if plan.size is not None:
        plan.lines.append(
            f"size: about {human_size(plan.size.expected_bytes)} "
            f"(video {plan.size.video_kbps} kbit/s)"
        )
        plan.lines += plan.size.notes
    return plan


def reason_to_keep(
    config: EncodeConfig, plan: EncodePlan, source_size: int
) -> str:
    """Replace mode: why encoding this file would only do harm, or ''."""
    if not config.replace:
        return ""
    if plan.selection is not None and plan.selection.lost_subtitles:
        return (
            f"original kept: {plan.selection.lost_subtitles} bitmap subtitle "
            "track(s) do not fit into MP4 and would be lost for good; use an MKV "
            "preset, or --subs burn / --subs none"
        )
    if (
        plan.size is not None
        and not config.allow_larger
        and source_size <= plan.size.target_bytes
    ):
        return (
            f"original kept: {human_size(source_size)} is already within the "
            f"target size of {human_size(plan.size.target_bytes)}"
        )
    return ""


def lost_tracks(
    config: EncodeConfig, prober: Prober, source: Path, result: Path | None = None
) -> str:
    """Replace mode with tracks fixed in the preset: what would be gone, or ''.

    Without a result yet, judges by the command itself: no need to encode a
    whole movie to find out.
    """
    if not config.replace or config.preset.supports_tracks:
        return ""
    before = prober.tracks(source)
    if before is None:
        return ""
    if result is None:
        kept = config.preset.fixed_tracks
    else:
        after = prober.tracks(result)
        kept = (len(after.audio), len(after.subtitles)) if after else None
    if kept is None:
        return ""
    lost = [
        f"{had - has} {kind} track(s)"
        for kind, had, has in (
            ("audio", len(before.audio), kept[0]),
            ("subtitle", len(before.subtitles), kept[1]),
        )
        if had > has
    ]
    if not lost:
        return ""
    return (
        f"original kept: this preset drops {' and '.join(lost)}, which would be "
        "lost for good; save to a separate folder instead"
    )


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


def _identity(path: Path) -> tuple[int, int] | None:
    """Size and modification time: do they still describe the same file?"""
    try:
        stat = path.stat()
    except OSError:
        return None
    return stat.st_size, stat.st_mtime_ns


def _flush_to_disk(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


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

        before = _identity(task.source)

        # The temporary file sits next to the result, so the final
        # os.replace() is an atomic rename within one filesystem.
        temp_path = task.target.parent / temp_name(task.target.suffix)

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
            selection = select_for(config, self.ctx.prober, task.source)
            if selection is not None:
                apply_style(selection, config, task.source, linkdir)
            try:
                plan = plan_encode(
                    config, self.ctx.prober, task.source, linkdir, selection
                )
            except CannotEncode as error:
                return self._fail(task, str(error))
            for line in plan.lines:
                self.ctx.run_log.write(f"PLAN      {task.source.name}: {line}")
            if (
                config.replace
                and plan.picture is not None
                and plan.picture.wrong_colours
            ):
                return self._fail(
                    task,
                    "Dolby Vision profile 5 cannot be converted with the right "
                    "colours, original kept",
                )
            keep = reason_to_keep(config, plan, task.size) or lost_tracks(
                config, self.ctx.prober, task.source
            )
            if keep:
                # Not remembered: the check is instant, and the answer changes
                # with the track flags.
                return self._keep_original(task, keep, remember=False)

            run = build_runner(
                config,
                task.source,
                temp_path,
                log_path,
                progress_proxy,
                duration=duration,
                workdir=task.target.parent,
                splices=plan.splices,
                burn=plan.burn,
                inline=plan.inline,
            )
            task.encoded = True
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

        if selection is not None and selection.audio:
            # Replacing needs every chosen track; otherwise at least one, a
            # silent movie is never what was asked for.
            expected = len(selection.audio) if config.replace else 1
            if not self.ctx.prober.has_audio_tracks(temp_path, expected):
                quiet_unlink(temp_path)
                return self._fail(
                    task, "verification failed: audio tracks are missing in the result"
                )

        try:
            output_size = temp_path.stat().st_size
        except OSError:
            quiet_unlink(temp_path)
            return self._fail(task, "the result disappeared after encoding")

        if config.replace:
            if _identity(task.source) != before:
                quiet_unlink(temp_path)
                return self._fail(
                    task, "the original changed while it was being encoded, kept"
                )
            lost = lost_tracks(config, self.ctx.prober, task.source, temp_path)
            if lost:
                quiet_unlink(temp_path)
                return self._keep_original(task, lost)
            if output_size >= task.size and not config.allow_larger:
                quiet_unlink(temp_path)
                return self._keep_original(
                    task,
                    f"original kept: the result is not smaller "
                    f"({human_size(task.size)} -> {human_size(output_size)})",
                )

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

        # The original is about to go: the result must be on the disk itself,
        # not only in the write cache, in case the power fails.
        _flush_to_disk(temp_path)

        if source.resolve() == target.resolve():
            # The source is already .mp4: just replace its contents.
            os.replace(temp_path, target)
            return

        if target.exists():
            # It was not there when the plan was built: not ours to overwrite.
            raise FileExistsError(f"{target.name} appeared during encoding")
        os.replace(temp_path, target)
        # The result is in place and verified: only now delete the original.
        try:
            source.unlink()
        except OSError as error:
            self.ctx.run_log.write(
                f"WARNING   original not deleted: {source} ({error})"
            )

    def _keep_original(
        self, task: Task, reason: str, remember: bool = True
    ) -> Task:
        """Not an error: there is simply nothing to gain from this file."""
        if remember:
            self.ctx.journal.record_kept(task.source, self.ctx.config.profile_id)
        task.state = TaskState.SKIPPED
        task.reason = reason
        self.ctx.run_log.write(f"KEPT      {task.source} - {reason}")
        return task

    def _fail(self, task: Task, reason: str) -> Task:
        task.state = TaskState.FAILED
        task.reason = reason
        self.ctx.run_log.write(f"ERROR     {task.source} - {reason}")
        return task

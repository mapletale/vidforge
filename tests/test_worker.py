"""Tests for the most dangerous part: replacing the original with the result."""

from __future__ import annotations

import threading
from dataclasses import replace
from pathlib import Path
from unittest import mock

import pytest

from vidforge.config import EncodeConfig, SaveMode
from vidforge.discovery import Task, TaskState, build_plan
from vidforge.journal import Journal, RunLog
from vidforge.limits import WorkLimit
from vidforge.picture import Picture
from vidforge.presets.registry import BUILTIN_DIR, load_registry
from vidforge.probe import MediaInfo
from vidforge.runner import Runner
from vidforge.tracks import SourceTracks, Stream, SubtitleMode
from vidforge.worker import Transcoder, WorkerContext

#: Larger than the fake result: a replacement has to save space.
ORIGINAL = b"original-data" * 10


class OkProber:
    available = True

    def is_playable(self, path: Path) -> bool:
        return True

    def tracks(self, path: Path):
        return None

    def picture(self, path: Path):
        return None

    def has_audio_tracks(self, path: Path, expected: int) -> bool:
        return True

    def verify_transcode(
        self, source: Path, result: Path, strict: bool = False
    ) -> tuple[bool, str]:
        return True, ""


class BadProber(OkProber):
    def verify_transcode(
        self, source: Path, result: Path, strict: bool = False
    ) -> tuple[bool, str]:
        return False, "duration mismatch"


PRESET = load_registry([BUILTIN_DIR]).get("firehd8-film-h264")


def make_context(tmp_path: Path, save_mode: SaveMode, prober) -> WorkerContext:
    config = EncodeConfig(
        input_dir=tmp_path,
        preset=PRESET,
        save_mode=save_mode,
        jobs=1,
        threads_per_job=1,
    )
    return WorkerContext(
        config=config,
        journal=Journal(tmp_path / "journal.jsonl"),
        run_log=RunLog(tmp_path / "runs"),
        prober=prober,
        cancel_event=threading.Event(),
    )


def fake_encoder(success: bool = True, payload: bytes = b"encoded"):
    """Replaces the encoder: simply writes a file at the destination path."""

    class FakeRun:
        def __init__(self, destination, log_path, on_progress=None):
            self.destination = destination
            self.log_path = log_path
            self.on_progress = on_progress

        def run(self) -> int:
            self.log_path.write_text("fake", encoding="utf-8")
            if not success:
                return 3
            self.destination.write_bytes(payload)
            if self.on_progress:
                self.on_progress(100.0, 0, 30.0)
            return 0

        def stop(self) -> None:
            pass

    def factory(config, source, destination, log_path, on_progress=None, **kwargs):
        return FakeRun(destination, log_path, on_progress)

    return factory


def run_task(context: WorkerContext, source: Path, encoder) -> Task:
    task = Task(
        source=source,
        target=source.parent / context.config.target_name(source),
        size=source.stat().st_size,
    )
    with mock.patch("vidforge.worker.build_runner", encoder):
        return Transcoder(context).process(task)


def test_replace_removes_original_only_after_success(tmp_path: Path) -> None:
    source = tmp_path / "movie.mkv"
    source.write_bytes(ORIGINAL)
    context = make_context(tmp_path, SaveMode.REPLACE, OkProber())

    task = run_task(context, source, fake_encoder())

    assert task.state is TaskState.SUCCESS
    assert not source.exists()
    assert (tmp_path / "movie.mp4").read_bytes() == b"encoded"
    assert not list(tmp_path.glob(".vidforge-tmp-*"))


def test_failed_encode_keeps_original_and_cleans_temp(tmp_path: Path) -> None:
    source = tmp_path / "movie.mkv"
    source.write_bytes(ORIGINAL)
    context = make_context(tmp_path, SaveMode.REPLACE, OkProber())

    task = run_task(context, source, fake_encoder(success=False))

    assert task.state is TaskState.FAILED
    assert "code 3" in task.reason
    assert source.read_bytes() == ORIGINAL
    assert not (tmp_path / "movie.mp4").exists()
    assert not list(tmp_path.glob(".vidforge-tmp-*"))


def test_failed_verification_keeps_original(tmp_path: Path) -> None:
    source = tmp_path / "movie.mkv"
    source.write_bytes(ORIGINAL)
    context = make_context(tmp_path, SaveMode.REPLACE, BadProber())

    task = run_task(context, source, fake_encoder())

    assert task.state is TaskState.FAILED
    assert "duration" in task.reason
    assert source.read_bytes() == ORIGINAL
    assert not (tmp_path / "movie.mp4").exists()


def test_inplace_mp4_is_overwritten(tmp_path: Path) -> None:
    source = tmp_path / "movie.mp4"
    source.write_bytes(ORIGINAL)
    context = make_context(tmp_path, SaveMode.REPLACE, OkProber())

    task = run_task(context, source, fake_encoder())

    assert task.state is TaskState.SUCCESS
    assert source.read_bytes() == b"encoded"


def test_separate_mode_never_touches_source(tmp_path: Path) -> None:
    source = tmp_path / "movie.mkv"
    source.write_bytes(ORIGINAL)
    context = make_context(tmp_path, SaveMode.SEPARATE, OkProber())

    task = run_task(context, source, fake_encoder())

    assert task.state is TaskState.SUCCESS
    assert source.read_bytes() == ORIGINAL
    assert task.target.name == "movie_FireHD8_Film_H264.mp4"


def test_success_is_written_to_journal(tmp_path: Path) -> None:
    source = tmp_path / "movie.mkv"
    source.write_bytes(ORIGINAL)
    context = make_context(tmp_path, SaveMode.REPLACE, OkProber())

    task = run_task(context, source, fake_encoder())

    assert context.journal.was_produced(
        task.target, context.config.profile_id
    )


def test_cancel_before_start_does_nothing(tmp_path: Path) -> None:
    source = tmp_path / "movie.mkv"
    source.write_bytes(ORIGINAL)
    context = make_context(tmp_path, SaveMode.REPLACE, OkProber())
    context.cancel_event.set()

    task = run_task(context, source, fake_encoder())

    assert task.state is TaskState.CANCELLED
    assert source.exists()


def test_no_logs_are_written_next_to_media(tmp_path: Path) -> None:
    source = tmp_path / "movie.mkv"
    source.write_bytes(ORIGINAL)
    context = make_context(tmp_path, SaveMode.REPLACE, OkProber())

    run_task(context, source, fake_encoder(success=False))

    assert not list(tmp_path.glob("*.error.log"))
    assert not list(tmp_path.glob("*.donemark"))


# --------------------------------------------- never delete without need


def test_larger_result_does_not_replace_the_original(tmp_path: Path) -> None:
    source = tmp_path / "movie.mkv"
    source.write_bytes(ORIGINAL)
    context = make_context(tmp_path, SaveMode.REPLACE, OkProber())

    task = run_task(context, source, fake_encoder(payload=ORIGINAL + b"more"))

    assert task.state is TaskState.SKIPPED and "not smaller" in task.reason
    assert source.read_bytes() == ORIGINAL
    assert not (tmp_path / "movie.mp4").exists()
    assert not list(tmp_path.glob(".vidforge-tmp-*"))

    # The next night does not waste hours on the same file again...
    reloaded = Journal(tmp_path / "journal.jsonl")
    plan = build_plan(context.config, reloaded, OkProber())
    assert [t.state for t in plan.tasks] == [TaskState.SKIPPED]
    # ...but the file is not taken for a finished result of ours.
    assert not reloaded.was_produced(source)


def test_allow_larger_replaces_anyway(tmp_path: Path) -> None:
    source = tmp_path / "movie.mkv"
    source.write_bytes(ORIGINAL)
    context = make_context(tmp_path, SaveMode.REPLACE, OkProber())
    context.config = replace(context.config, allow_larger=True)

    task = run_task(context, source, fake_encoder(payload=ORIGINAL + b"more"))

    assert task.state is TaskState.SUCCESS and not source.exists()


def test_larger_result_is_fine_in_a_separate_folder(tmp_path: Path) -> None:
    source = tmp_path / "movie.mkv"
    source.write_bytes(ORIGINAL)
    context = make_context(tmp_path, SaveMode.SEPARATE, OkProber())

    task = run_task(context, source, fake_encoder(payload=ORIGINAL + b"more"))

    assert task.state is TaskState.SUCCESS and source.exists()


class TwoAudioProber(OkProber):
    """Two audio tracks in the source, one in the result."""

    def tracks(self, path: Path):
        return SourceTracks(audio=(
            Stream(0, "audio", "ac3", "rus", channels=6),
            Stream(1, "audio", "ac3", "eng", channels=6),
        ))

    def has_audio_tracks(self, path: Path, expected: int) -> bool:
        return expected <= 1


def test_lost_audio_track_keeps_the_original(tmp_path: Path) -> None:
    source = tmp_path / "movie.mkv"
    source.write_bytes(ORIGINAL)
    context = make_context(tmp_path, SaveMode.REPLACE, TwoAudioProber())

    task = run_task(context, source, fake_encoder())

    assert task.state is TaskState.FAILED and "audio" in task.reason
    assert source.read_bytes() == ORIGINAL


def test_original_changed_during_encoding_is_kept(tmp_path: Path) -> None:
    """For example, the file was still being downloaded."""
    source = tmp_path / "movie.mkv"
    source.write_bytes(ORIGINAL)
    context = make_context(tmp_path, SaveMode.REPLACE, OkProber())
    encoder = fake_encoder()

    def growing(*args, **kwargs):
        source.write_bytes(ORIGINAL * 2)
        return encoder(*args, **kwargs)

    task = run_task(context, source, growing)

    assert task.state is TaskState.FAILED and "changed" in task.reason
    assert source.read_bytes() == ORIGINAL * 2


def test_file_that_appeared_during_encoding_is_not_overwritten(
    tmp_path: Path,
) -> None:
    source = tmp_path / "movie.mkv"
    source.write_bytes(ORIGINAL)
    context = make_context(tmp_path, SaveMode.REPLACE, OkProber())
    encoder = fake_encoder()

    def appearing(*args, **kwargs):
        (tmp_path / "movie.mp4").write_bytes(b"someone else's")
        return encoder(*args, **kwargs)

    task = run_task(context, source, appearing)

    assert task.state is TaskState.FAILED
    assert (tmp_path / "movie.mp4").read_bytes() == b"someone else's"
    assert source.read_bytes() == ORIGINAL


class DolbyVision5Prober(OkProber):
    def picture(self, path: Path):
        return Picture(codec="hevc", height=2160, dolby_vision_profile=5)


def test_dolby_vision_5_never_replaces_the_original(tmp_path: Path) -> None:
    source = tmp_path / "movie.mkv"
    source.write_bytes(ORIGINAL)
    context = make_context(tmp_path, SaveMode.REPLACE, DolbyVision5Prober())

    task = run_task(context, source, fake_encoder())

    assert task.state is TaskState.FAILED and "Dolby Vision" in task.reason
    assert source.exists()


class MovieProber(OkProber):
    def tracks(self, path: Path):
        return SourceTracks(audio=(Stream(0, "audio", "ac3", channels=6),))

    def inspect(self, path: Path):
        return MediaInfo(duration=7200.0, has_video=True, audio_count=1)


def test_small_movie_is_not_reencoded_in_place(tmp_path: Path) -> None:
    """Already within the target size: encoding would only lose quality."""
    source = tmp_path / "movie.avi"
    source.write_bytes(ORIGINAL)
    context = make_context(tmp_path, SaveMode.REPLACE, MovieProber())
    preset = load_registry([BUILTIN_DIR]).get("movie-1080p-4gb")
    context.config = replace(context.config, preset=preset)

    def must_not_run(*args, **kwargs):
        raise AssertionError("the encoder was started")

    task = run_task(context, source, must_not_run)

    assert task.state is TaskState.SKIPPED and "target size" in task.reason
    assert source.read_bytes() == ORIGINAL


class PgsProber(MovieProber):
    def tracks(self, path: Path):
        return SourceTracks(
            audio=(Stream(0, "audio", "ac3", channels=6),),
            subtitles=(Stream(0, "subtitle", "hdmv_pgs_subtitle", "rus"),),
        )


@pytest.mark.parametrize(
    "mode,kept",
    [(SubtitleMode.SOFT, True), (SubtitleMode.NONE, False),
     (SubtitleMode.BURN, False)],
)
def test_bitmap_subtitles_are_not_lost_silently(
    tmp_path: Path, mode: SubtitleMode, kept: bool
) -> None:
    """MP4 cannot hold PGS: dropping them must be the user's own choice."""
    source = tmp_path / "movie.mkv"
    source.write_bytes(ORIGINAL)
    context = make_context(tmp_path, SaveMode.REPLACE, PgsProber())
    context.config = replace(
        context.config, track_policy=replace(PRESET.tracks, subtitles=mode)
    )

    task = run_task(context, source, fake_encoder())

    assert source.exists() is kept
    assert task.state is (TaskState.SKIPPED if kept else TaskState.SUCCESS)


def test_files_left_alone_do_not_use_up_the_night_limit(tmp_path: Path) -> None:
    """Three small movies must not block a big one behind them forever."""
    for name in ("a.avi", "b.avi", "c.avi"):
        (tmp_path / name).write_bytes(ORIGINAL)
    big = tmp_path / "z.mkv"
    with big.open("wb") as handle:
        handle.truncate(5 * 1024**3)  # sparse: takes no disk space
    context = make_context(tmp_path, SaveMode.REPLACE, MovieProber())
    config = replace(
        context.config,
        preset=load_registry([BUILTIN_DIR]).get("movie-1080p-4gb"),
        limit=WorkLimit(files=1),
    )
    plan = build_plan(config, context.journal, context.prober)
    runner = Runner(
        config, plan, mock.MagicMock(), context.journal, context.run_log,
        context.prober,
    )
    with mock.patch("vidforge.worker.build_runner", fake_encoder()):
        runner.run()

    states = {task.source.name: task.state for task in plan.tasks}
    assert states["z.mkv"] is TaskState.SUCCESS
    assert states["a.avi"] is TaskState.SKIPPED


@pytest.mark.parametrize("encoded_first", [False, True])
def test_fixed_preset_never_replaces_a_file_with_more_tracks(
    tmp_path: Path, encoded_first: bool
) -> None:
    """A preset with fixed tracks says nothing about the dubs it leaves out."""

    class TwoDubs(OkProber):
        def inspect(self, path: Path):
            return None

        def tracks(self, path: Path):
            count = 2 if path.suffix == ".avi" else 1
            return SourceTracks(
                audio=[
                    Stream(position=i, kind="audio", codec="aac")
                    for i in range(count)
                ],
                subtitles=[],
            )

    preset = load_registry([BUILTIN_DIR]).get("twitch-push")
    if encoded_first:  # "-map 0:a" depends on the file: only the result tells
        args = tuple("0:a" if a == "0:a:0" else a for a in preset.passes[0].args)
        preset = replace(preset, passes=(replace(preset.passes[0], args=args),))
        assert preset.fixed_tracks is None
    context = make_context(tmp_path, SaveMode.REPLACE, TwoDubs())
    context.config = replace(context.config, preset=preset)
    source = tmp_path / "movie.avi"
    source.write_bytes(ORIGINAL)
    task = Task(source=source, target=tmp_path / "movie.mkv", size=len(ORIGINAL))

    def fake_runner(config, src, destination, log_path, progress, **kwargs):
        return fake_encoder()(config, src, destination, log_path)

    with mock.patch("vidforge.worker.build_runner", side_effect=fake_runner) as run:
        Transcoder(context).process(task)
    assert task.state is TaskState.SKIPPED and "1 audio track" in task.reason
    assert run.called is encoded_first
    assert source.read_bytes() == ORIGINAL
    assert not (tmp_path / "movie.mkv").exists()

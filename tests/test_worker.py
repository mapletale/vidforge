"""Tests for the most dangerous part: replacing the original with the result."""

from __future__ import annotations

import threading
from pathlib import Path
from unittest import mock

from vidforge.config import EncodeConfig, SaveMode
from vidforge.discovery import Task, TaskState
from vidforge.journal import Journal, RunLog
from vidforge.presets.registry import BUILTIN_DIR, load_registry
from vidforge.worker import Transcoder, WorkerContext


class OkProber:
    available = True

    def is_playable(self, path: Path) -> bool:
        return True

    def tracks(self, path: Path):
        return None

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
    source.write_bytes(b"original-data")
    context = make_context(tmp_path, SaveMode.REPLACE, OkProber())

    task = run_task(context, source, fake_encoder())

    assert task.state is TaskState.SUCCESS
    assert not source.exists()
    assert (tmp_path / "movie.mp4").read_bytes() == b"encoded"
    assert not list(tmp_path.glob(".vidforge-tmp-*"))


def test_failed_encode_keeps_original_and_cleans_temp(tmp_path: Path) -> None:
    source = tmp_path / "movie.mkv"
    source.write_bytes(b"original-data")
    context = make_context(tmp_path, SaveMode.REPLACE, OkProber())

    task = run_task(context, source, fake_encoder(success=False))

    assert task.state is TaskState.FAILED
    assert "code 3" in task.reason
    assert source.read_bytes() == b"original-data"
    assert not (tmp_path / "movie.mp4").exists()
    assert not list(tmp_path.glob(".vidforge-tmp-*"))


def test_failed_verification_keeps_original(tmp_path: Path) -> None:
    source = tmp_path / "movie.mkv"
    source.write_bytes(b"original-data")
    context = make_context(tmp_path, SaveMode.REPLACE, BadProber())

    task = run_task(context, source, fake_encoder())

    assert task.state is TaskState.FAILED
    assert "duration" in task.reason
    assert source.read_bytes() == b"original-data"
    assert not (tmp_path / "movie.mp4").exists()


def test_inplace_mp4_is_overwritten(tmp_path: Path) -> None:
    source = tmp_path / "movie.mp4"
    source.write_bytes(b"original-data")
    context = make_context(tmp_path, SaveMode.REPLACE, OkProber())

    task = run_task(context, source, fake_encoder())

    assert task.state is TaskState.SUCCESS
    assert source.read_bytes() == b"encoded"


def test_separate_mode_never_touches_source(tmp_path: Path) -> None:
    source = tmp_path / "movie.mkv"
    source.write_bytes(b"original-data")
    context = make_context(tmp_path, SaveMode.SEPARATE, OkProber())

    task = run_task(context, source, fake_encoder())

    assert task.state is TaskState.SUCCESS
    assert source.read_bytes() == b"original-data"
    assert task.target.name == "movie_FireHD8_Film_H264.mp4"


def test_success_is_written_to_journal(tmp_path: Path) -> None:
    source = tmp_path / "movie.mkv"
    source.write_bytes(b"original-data")
    context = make_context(tmp_path, SaveMode.REPLACE, OkProber())

    task = run_task(context, source, fake_encoder())

    assert context.journal.was_produced(
        task.target, context.config.profile_id
    )


def test_cancel_before_start_does_nothing(tmp_path: Path) -> None:
    source = tmp_path / "movie.mkv"
    source.write_bytes(b"original-data")
    context = make_context(tmp_path, SaveMode.REPLACE, OkProber())
    context.cancel_event.set()

    task = run_task(context, source, fake_encoder())

    assert task.state is TaskState.CANCELLED
    assert source.exists()


def test_no_logs_are_written_next_to_media(tmp_path: Path) -> None:
    source = tmp_path / "movie.mkv"
    source.write_bytes(b"original-data")
    context = make_context(tmp_path, SaveMode.REPLACE, OkProber())

    run_task(context, source, fake_encoder(success=False))

    assert not list(tmp_path.glob("*.error.log"))
    assert not list(tmp_path.glob("*.donemark"))

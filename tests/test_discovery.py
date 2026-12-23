"""Planning tests: this is exactly where the bash version lost files."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from vidforge.config import EncodeConfig, SaveMode
from vidforge.constants import TMP_PREFIX
from vidforge.discovery import TaskState, build_plan, find_stale_temp_files
from vidforge.presets.registry import BUILTIN_DIR, load_registry


class FakeJournal:
    def __init__(self, produced: set[str] | None = None) -> None:
        self.produced = produced or set()

    def was_produced(self, path: Path, profile_id: str | None = None) -> bool:
        return str(path) in self.produced

    def was_kept(self, path: Path, profile_id: str) -> bool:
        return False


class FakeProber:
    def __init__(self, playable: bool = True) -> None:
        self.playable = playable

    def is_playable(self, path: Path) -> bool:
        return self.playable


PRESET = load_registry([BUILTIN_DIR]).get("firehd8-film-h264")


def make_config(root: Path, save_mode: SaveMode) -> EncodeConfig:
    return EncodeConfig(
        input_dir=root,
        preset=PRESET,
        save_mode=save_mode,
        jobs=1,
        threads_per_job=1,
    )


def touch(path: Path, size: int = 1024) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\0" * size)
    return path


def test_nested_structure_is_preserved(tmp_path: Path) -> None:
    touch(tmp_path / "season 1" / "e01.mkv")
    config = make_config(tmp_path, SaveMode.SEPARATE)
    plan = build_plan(config, FakeJournal(), FakeProber())

    assert len(plan.tasks) == 1
    task = plan.tasks[0]
    assert task.target.parent.name == "season 1"
    assert task.target.parent.parent == config.output_dir


def test_same_stem_different_container_is_a_conflict(tmp_path: Path) -> None:
    """movie.mkv and movie.mp4 target the same name in replace mode."""
    touch(tmp_path / "movie.mkv")
    touch(tmp_path / "movie.mp4")
    config = make_config(tmp_path, SaveMode.REPLACE)
    plan = build_plan(config, FakeJournal(), FakeProber())

    states = {t.source.name: t.state for t in plan.tasks}
    assert states["movie.mkv"] is TaskState.CONFLICT
    assert states["movie.mp4"] is TaskState.PENDING


def test_temp_leftovers_are_not_taken_as_sources(tmp_path: Path) -> None:
    touch(tmp_path / f"{TMP_PREFIX}deadbeef.mp4")
    touch(tmp_path / "real.mkv")
    config = make_config(tmp_path, SaveMode.REPLACE)
    plan = build_plan(config, FakeJournal(), FakeProber())

    assert [t.source.name for t in plan.tasks] == ["real.mkv"]
    assert len(plan.stale_temp_files) == 1


def test_temp_file_of_a_running_process_is_not_a_leftover(tmp_path: Path) -> None:
    """Another run may be working on a nested folder right now."""
    alive = subprocess.Popen(["sleep", "30"])
    try:
        touch(tmp_path / f"{TMP_PREFIX}{alive.pid}-abc.mp4")
        assert find_stale_temp_files({tmp_path}) == []
    finally:
        alive.kill()
        alive.wait()
    assert len(find_stale_temp_files({tmp_path})) == 1


def test_output_dir_is_not_rescanned(tmp_path: Path) -> None:
    source = tmp_path / "src"
    touch(source / "a.mkv")
    config = make_config(source, SaveMode.SEPARATE)
    touch(config.output_dir / "a_FireHD8_Film_H264.mp4")

    plan = build_plan(config, FakeJournal(), FakeProber())
    assert [t.source.name for t in plan.tasks] == ["a.mkv"]
    assert plan.tasks[0].state is TaskState.SKIPPED


def test_broken_result_is_reencoded(tmp_path: Path) -> None:
    source = tmp_path / "src"
    touch(source / "a.mkv")
    config = make_config(source, SaveMode.SEPARATE)
    touch(config.output_dir / "a_FireHD8_Film_H264.mp4", size=0)

    plan = build_plan(config, FakeJournal(), FakeProber(playable=False))
    assert plan.tasks[0].state is TaskState.PENDING


def test_previously_produced_file_is_skipped(tmp_path: Path) -> None:
    produced = touch(tmp_path / "movie.mp4")
    config = make_config(tmp_path, SaveMode.REPLACE)
    journal = FakeJournal({str(produced.resolve())})

    plan = build_plan(config, journal, FakeProber())
    assert plan.tasks[0].state is TaskState.SKIPPED


@pytest.mark.parametrize("mode", [SaveMode.SEPARATE, SaveMode.REPLACE])
def test_pending_size_counts_only_work(tmp_path: Path, mode: SaveMode) -> None:
    touch(tmp_path / "a.mkv", size=100)
    produced = touch(tmp_path / "b.mp4", size=200)
    config = make_config(tmp_path, mode)
    journal = FakeJournal({str(produced.resolve())})

    plan = build_plan(config, journal, FakeProber())
    assert plan.total_input_size == 300
    assert plan.pending_input_size == 100

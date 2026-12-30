"""Finding source files and building the processing plan.

This is also where the situations that made the bash version lose data
are caught: two sources colliding on one output name, and picking up
our own temporary files from a previous run.
"""

from __future__ import annotations

import os
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

from .config import EncodeConfig
from .constants import TMP_PREFIX, VIDEO_EXTENSIONS
from .utils import quiet_unlink


class TaskState(str, Enum):
    PENDING = "pending"
    SKIPPED = "skipped"
    CONFLICT = "conflict"
    SUCCESS = "success"
    FAILED = "failed"
    CANCELLED = "cancelled"
    #: Not started: the per-run work limit was reached.
    DEFERRED = "deferred"


@dataclass(slots=True)
class Task:
    source: Path
    target: Path
    size: int
    state: TaskState = TaskState.PENDING
    reason: str = ""
    elapsed: float = 0.0
    output_size: int = 0
    #: The encoder was started for this file.
    encoded: bool = False

    @property
    def display_name(self) -> str:
        return self.source.name

    @property
    def saved_bytes(self) -> int:
        if self.state is not TaskState.SUCCESS or not self.output_size:
            return 0
        return self.size - self.output_size


@dataclass(slots=True)
class Plan:
    tasks: list[Task] = field(default_factory=list)
    stale_temp_files: list[Path] = field(default_factory=list)

    @property
    def pending(self) -> list[Task]:
        return [t for t in self.tasks if t.state is TaskState.PENDING]

    @property
    def total_input_size(self) -> int:
        return sum(t.size for t in self.tasks)

    @property
    def pending_input_size(self) -> int:
        return sum(t.size for t in self.pending)


def _is_candidate(path: Path) -> bool:
    if not path.is_file() or path.is_symlink():
        return False
    if path.name.startswith(TMP_PREFIX):
        return False
    if path.name.startswith("._"):  # macOS junk
        return False
    return path.suffix.lower() in VIDEO_EXTENSIONS


def find_videos(root: Path, exclude_dirs: set[Path] | None = None) -> list[Path]:
    """Recursive walk that does not descend into excluded directories."""
    exclude = {p.resolve() for p in (exclude_dirs or set())}
    found: list[Path] = []
    stack = [root]
    seen: set[Path] = set()
    while stack:
        current = stack.pop()
        try:
            resolved = current.resolve()
        except OSError:
            continue
        if resolved in seen or resolved in exclude:
            continue
        seen.add(resolved)
        try:
            entries = sorted(current.iterdir())
        except OSError:
            continue
        for entry in entries:
            if entry.is_dir() and not entry.is_symlink():
                stack.append(entry)
            elif _is_candidate(entry):
                found.append(entry)
    return sorted(found)


def temp_name(suffix: str) -> str:
    """Temporary file name; the process id tells live files from leftovers."""
    return f"{TMP_PREFIX}{os.getpid()}-{uuid.uuid4().hex[:12]}{suffix}"


def _is_in_use(path: Path) -> bool:
    """The file belongs to a run that is still working (nested folders)."""
    pid, dash, _ = path.name[len(TMP_PREFIX):].partition("-")
    if not dash or not pid.isdigit() or int(pid) == os.getpid():
        return False
    try:
        os.kill(int(pid), 0)
    except PermissionError:
        return True
    except (OSError, OverflowError):
        return False
    return True


def find_stale_temp_files(roots: set[Path]) -> list[Path]:
    """Unfinished files from interrupted runs, not from ones still working."""
    stale: list[Path] = []
    for root in roots:
        if not root.exists():
            continue
        try:
            stale.extend(
                p for p in root.rglob(f"{TMP_PREFIX}*")
                if p.is_file() and not _is_in_use(p)
            )
        except OSError:
            continue
    return sorted(set(stale))


def build_plan(config: EncodeConfig, journal, prober) -> Plan:
    """Builds the plan: what to encode, what to skip, where there is a conflict."""
    output_root = config.output_dir
    exclude = set() if config.replace else {output_root}
    sources = find_videos(config.input_dir, exclude_dirs=exclude)

    plan = Plan()
    plan.stale_temp_files = find_stale_temp_files({config.input_dir, output_root})

    by_target: dict[Path, list[Task]] = defaultdict(list)

    for source in sources:
        try:
            size = source.stat().st_size
        except OSError:
            continue

        relative = source.parent.relative_to(config.input_dir)
        target_dir = output_root / relative
        target = target_dir / config.target_name(source)

        task = Task(source=source, target=target, size=size)

        # 1. A file we produced ourselves last time: leave it alone.
        if journal.was_produced(source):
            task.state = TaskState.SKIPPED
            task.reason = "already re-encoded earlier"
            plan.tasks.append(task)
            continue

        if (
            config.replace
            and not config.allow_larger
            and journal.was_kept(source, config.profile_id)
        ):
            task.state = TaskState.SKIPPED
            task.reason = "original kept earlier: re-encoding does not make it smaller"
            plan.tasks.append(task)
            continue

        # 2. The output is already there and readable: skip.
        if target.exists() and target != source:
            if journal.was_produced(target, config.profile_id):
                task.state = TaskState.SKIPPED
                task.reason = "output already exists"
            elif config.replace:
                # Someone else's file with the same name: never overwrite silently.
                task.state = TaskState.CONFLICT
                task.reason = f"already exists: {target.name}"
            elif prober.is_playable(target):
                task.state = TaskState.SKIPPED
                task.reason = "output already exists"
            else:
                task.reason = "broken output will be overwritten"
            plan.tasks.append(task)
            by_target[target].append(task)
            continue

        plan.tasks.append(task)
        by_target[target].append(task)

    # 3. Two different sources target the same name: only the first is processed.
    for tasks in by_target.values():
        active = [t for t in tasks if t.state is TaskState.PENDING]
        if len(active) > 1:
            for extra in active[1:]:
                extra.state = TaskState.CONFLICT
                extra.reason = (
                    f"name conflict with {active[0].source.name}"
                )

    return plan


def cleanup_stale(paths: list[Path]) -> int:
    for path in paths:
        quiet_unlink(path)
    return len(paths)

"""Поиск исходников и построение плана обработки.

Здесь же ловятся ситуации, из-за которых bash-версия теряла данные:
столкновение двух исходников в одном выходном имени и подхват
собственных временных файлов от прошлого запуска.
"""

from __future__ import annotations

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
    #: Не начат: сработало ограничение объёма работы за запуск.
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
    if path.name.startswith("._"):  # мусор от macOS
        return False
    return path.suffix.lower() in VIDEO_EXTENSIONS


def find_videos(root: Path, exclude_dirs: set[Path] | None = None) -> list[Path]:
    """Рекурсивный обход без захода в исключённые каталоги."""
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


def find_stale_temp_files(roots: set[Path]) -> list[Path]:
    """Недописанные файлы от прерванных запусков."""
    stale: list[Path] = []
    for root in roots:
        if not root.exists():
            continue
        try:
            stale.extend(
                p for p in root.rglob(f"{TMP_PREFIX}*") if p.is_file()
            )
        except OSError:
            continue
    return sorted(set(stale))


def build_plan(config: EncodeConfig, journal, prober) -> Plan:
    """Строит план: что кодировать, что пропустить, где конфликт."""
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

        # 1. Файл, который мы сами сделали в прошлый раз, — не трогаем.
        if journal.was_produced(source):
            task.state = TaskState.SKIPPED
            task.reason = "уже перекодирован ранее"
            plan.tasks.append(task)
            continue

        # 2. Готовый результат на месте и он читается — пропускаем.
        if target.exists() and target != source:
            if journal.was_produced(target, config.profile_id):
                task.state = TaskState.SKIPPED
                task.reason = "результат уже есть"
            elif config.replace:
                # Чужой файл с тем же именем: молча перезаписывать нельзя.
                task.state = TaskState.CONFLICT
                task.reason = f"уже существует {target.name}"
            elif prober.is_playable(target):
                task.state = TaskState.SKIPPED
                task.reason = "результат уже есть"
            else:
                task.reason = "битый результат будет перезаписан"
            plan.tasks.append(task)
            by_target[target].append(task)
            continue

        plan.tasks.append(task)
        by_target[target].append(task)

    # 3. Два разных исходника метят в одно имя — обрабатываем только первый.
    for tasks in by_target.values():
        active = [t for t in tasks if t.state is TaskState.PENDING]
        if len(active) > 1:
            for extra in active[1:]:
                extra.state = TaskState.CONFLICT
                extra.reason = (
                    f"конфликт имени с {active[0].source.name}"
                )

    return plan


def cleanup_stale(paths: list[Path]) -> int:
    for path in paths:
        quiet_unlink(path)
    return len(paths)

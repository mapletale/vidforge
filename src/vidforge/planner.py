"""Расчёт параллелизма: сколько задач и сколько потоков на задачу."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

_MEMINFO = Path("/proc/meminfo")
_DEFAULT_MEMORY_MB = 8000


def cpu_count() -> int:
    # sched_getaffinity уважает cgroup/taskset, os.cpu_count() — нет.
    try:
        return max(1, len(os.sched_getaffinity(0)))
    except (AttributeError, OSError):
        return max(1, os.cpu_count() or 4)


def total_memory_mb() -> int:
    try:
        for line in _MEMINFO.read_text(encoding="utf-8").splitlines():
            if line.startswith("MemTotal:"):
                return int(line.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        pass
    try:  # macOS / BSD
        return int(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**20)
    except (ValueError, OSError, AttributeError):
        return _DEFAULT_MEMORY_MB


@dataclass(frozen=True, slots=True)
class ParallelPlan:
    jobs: int
    threads_per_job: int
    cores: int
    memory_mb: int
    limited_by: str = ""

    @property
    def description(self) -> str:
        return (
            f"{self.jobs} × {self.threads_per_job} потоков "
            f"(доступно {self.cores} ядер, {self.memory_mb} МБ ОЗУ; "
            f"ограничено: {self.limited_by})"
        )


def plan_parallelism(
    memory_per_job_mb: int = 1500,
    files_count: int = 0,
    jobs_override: int | None = None,
    cpu_per_job: int = 4,
) -> ParallelPlan:
    """Логика та же, что в bash-версии, плюс ограничение числом файлов.

    Аппетит к памяти объявляет пресет: 320p жрёт куда меньше, чем 1080p.
    """
    cores = cpu_count()
    memory_mb = total_memory_mb()

    jobs_by_memory = max(1, memory_mb // max(memory_per_job_mb, 1))
    # Делим не на константу, а на то, сколько ядер задача реально займёт.
    jobs_by_cpu = max(1, cores // max(cpu_per_job, 1))
    jobs = min(jobs_by_memory, jobs_by_cpu)
    if jobs_override:
        jobs = jobs_override
    if files_count:
        jobs = min(jobs, files_count)
    jobs = max(1, jobs)

    threads = max(1, cores // jobs)
    if jobs_override:
        reason = "задано вручную"
    elif files_count and jobs == files_count:
        reason = "числом файлов"
    elif jobs_by_memory < jobs_by_cpu:
        reason = "объёмом памяти"
    else:
        reason = "числом ядер"
    return ParallelPlan(jobs, threads, cores, memory_mb, reason)

"""Parallelism planning: how many jobs and how many threads per job."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

_MEMINFO = Path("/proc/meminfo")
_DEFAULT_MEMORY_MB = 8000


def cpu_count() -> int:
    # sched_getaffinity respects cgroup/taskset, os.cpu_count() does not.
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
            f"{self.jobs} × {self.threads_per_job} threads "
            f"({self.cores} cores, {self.memory_mb} MB RAM available; "
            f"limited by: {self.limited_by})"
        )


def plan_parallelism(
    memory_per_job_mb: int = 1500,
    files_count: int = 0,
    jobs_override: int | None = None,
    cpu_per_job: int = 4,
) -> ParallelPlan:
    """Same logic as the bash version, plus a cap by the number of files.

    The preset declares its memory appetite: 320p needs far less than 1080p.
    """
    cores = cpu_count()
    memory_mb = total_memory_mb()

    jobs_by_memory = max(1, memory_mb // max(memory_per_job_mb, 1))
    # Divide not by a constant but by how many cores a job really uses.
    jobs_by_cpu = max(1, cores // max(cpu_per_job, 1))
    jobs = min(jobs_by_memory, jobs_by_cpu)
    if jobs_override:
        jobs = jobs_override
    if files_count:
        jobs = min(jobs, files_count)
    jobs = max(1, jobs)

    threads = max(1, cores // jobs)
    if jobs_override:
        reason = "set manually"
    elif files_count and jobs == files_count:
        reason = "number of files"
    elif jobs_by_memory < jobs_by_cpu:
        reason = "memory"
    else:
        reason = "number of cores"
    return ParallelPlan(jobs, threads, cores, memory_mb, reason)

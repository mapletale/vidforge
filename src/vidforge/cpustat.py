"""CPU load measurement from /proc/stat.

Used for two things: a live figure in the dashboard and, after the run,
advice on whether to raise the number of parallel jobs.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path

_STAT = Path("/proc/stat")


def _read_totals() -> tuple[int, int] | None:
    """Returns (total ticks, idle ticks), or None if /proc is unavailable."""
    try:
        with _STAT.open("r", encoding="ascii") as handle:
            line = handle.readline()
    except OSError:
        return None
    if not line.startswith("cpu "):
        return None
    try:
        values = [int(part) for part in line.split()[1:]]
    except ValueError:
        return None
    if len(values) < 5:
        return None
    # user nice system idle iowait irq softirq steal ...
    idle = values[3] + values[4]
    return sum(values), idle


@dataclass(slots=True)
class Utilisation:
    current: float
    average: float
    samples: int

    @property
    def known(self) -> bool:
        return self.samples > 0


class CpuMeter:
    """Rolling measurement: share of non-idle time between calls."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._previous = _read_totals()
        self._current = 0.0
        self._sum = 0.0
        self._samples = 0

    @property
    def available(self) -> bool:
        return self._previous is not None

    def sample(self) -> float:
        """Computes load since the previous call. Returns percent."""
        totals = _read_totals()
        with self._lock:
            previous = self._previous
            if totals is None or previous is None:
                return self._current
            total_delta = totals[0] - previous[0]
            idle_delta = totals[1] - previous[1]
            self._previous = totals
            if total_delta <= 0:
                return self._current
            busy = 100.0 * (total_delta - idle_delta) / total_delta
            self._current = max(0.0, min(100.0, busy))
            # The first sample counts from system boot, not from our
            # work, so it does not go into the average.
            self._sum += self._current
            self._samples += 1
            return self._current

    def snapshot(self) -> Utilisation:
        with self._lock:
            average = self._sum / self._samples if self._samples else 0.0
            return Utilisation(self._current, average, self._samples)


def suggest_jobs(
    average_percent: float,
    current_jobs: int,
    cores: int,
    memory_cap: int,
    target_percent: float = 88.0,
) -> int | None:
    """How many jobs to run to reach the target load.

    None means no advice is needed: either the load is fine already, or
    memory or the core count is the limit.
    """
    if average_percent <= 1.0 or current_jobs < 1:
        return None
    if average_percent >= target_percent - 8:
        return None

    scaled = int(round(current_jobs * target_percent / average_percent))
    proposed = min(scaled, cores, memory_cap)
    if proposed <= current_jobs:
        return None
    return proposed

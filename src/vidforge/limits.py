"""Limiting the amount of work per run ("night mode").

Principle: a limit never interrupts a file already started. It only
forbids picking up new ones. Whatever was not finished stays untouched,
and on the next run the journal skips finished files and continues where
it stopped.
"""

from __future__ import annotations

import re
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, time, timedelta

_HOUR_UNITS = frozenset({"h", "hr", "hrs", "hour", "hours"})
_MINUTE_UNITS = frozenset({"m", "min", "mins", "minute", "minutes"})
_HHMM_RE = re.compile(r"^\s*(\d{1,2})[:.](\d{2})\s*$")


def parse_duration(text: str) -> timedelta:
    """'6h30m', '6h', '90m', '2:30', '2h30', '1.5h' -> timedelta.

    A number without a unit means hours when it stands alone ('6') and
    minutes when it follows hours ('2h30').
    """
    raw = text.strip().lower()
    if not raw:
        raise ValueError("empty value")

    clock = _HHMM_RE.match(raw)
    if clock:
        return timedelta(hours=int(clock.group(1)), minutes=int(clock.group(2)))

    tokens = re.findall(r"(\d+(?:[.,]\d+)?)\s*([a-z]*)", raw)
    leftover = re.sub(r"(\d+(?:[.,]\d+)?)\s*([a-z]*)", "", raw).strip()
    if not tokens or leftover:
        raise ValueError("could not parse the duration")

    total = timedelta()
    previous = ""
    for value, unit in tokens:
        number = float(value.replace(",", "."))
        if unit in _HOUR_UNITS:
            total += timedelta(hours=number)
            previous = "h"
        elif unit in _MINUTE_UNITS:
            total += timedelta(minutes=number)
            previous = "m"
        elif unit == "":
            if len(tokens) == 1:
                total += timedelta(hours=number)
            elif previous == "h":
                total += timedelta(minutes=number)
            else:
                raise ValueError(f"unclear what {value} means without a unit")
            previous = "m"
        else:
            raise ValueError(f"unknown time unit: {unit!r}")
    if total <= timedelta():
        raise ValueError("could not parse the duration")
    return total


def parse_clock(text: str) -> time:
    """'07:00' -> time(7, 0)."""
    match = _HHMM_RE.match(text)
    if not match:
        raise ValueError("expected a time in HH:MM format")
    hour, minute = int(match.group(1)), int(match.group(2))
    if hour > 23 or minute > 59:
        raise ValueError("no such time of day")
    return time(hour, minute)


def resolve_deadline(now: datetime, clock: time) -> datetime:
    """The next occurrence of the given time of day.

    A run started at 23:00 with a stop at 07:00 must target the next
    morning, not this morning, which has already passed.
    """
    today = now.replace(
        hour=clock.hour, minute=clock.minute, second=0, microsecond=0
    )
    if today <= now:
        return today + timedelta(days=1)
    return today


@dataclass(frozen=True, slots=True)
class WorkLimit:
    """How much work a single run is allowed to take."""

    files: int | None = None
    #: Wave = as many files as there are parallel jobs.
    batches: int | None = None
    #: Do not start new files after this time of day.
    until: time | None = None
    #: Do not start new files later than this long after the start.
    duration: timedelta | None = None

    @property
    def unlimited(self) -> bool:
        return not any((self.files, self.batches, self.until, self.duration))

    def file_cap(self, jobs: int) -> int | None:
        caps = [value for value in (self.files,) if value]
        if self.batches:
            caps.append(self.batches * max(jobs, 1))
        return min(caps) if caps else None

    def describe(self, jobs: int) -> str:
        if self.unlimited:
            return "no limits"
        parts: list[str] = []
        cap = self.file_cap(jobs)
        if cap is not None:
            if self.batches and not self.files:
                parts.append(f"{self.batches} waves of {jobs}, up to {cap} files")
            else:
                parts.append(f"up to {cap} files")
        if self.until:
            parts.append(f"no new files after {self.until:%H:%M}")
        if self.duration:
            hours, remainder = divmod(int(self.duration.total_seconds()), 3600)
            minutes = remainder // 60
            parts.append(f"at most {hours}h {minutes:02d}m")
        return "; ".join(parts)


class LimitGate:
    """Gate: decides whether the next file may start."""

    def __init__(
        self,
        limit: WorkLimit,
        jobs: int,
        clock: Callable[[], datetime] = datetime.now,
    ) -> None:
        self.limit = limit
        self.jobs = jobs
        self._clock = clock
        self._lock = threading.Lock()
        self._started = 0
        self._cap = limit.file_cap(jobs)

        started_at = clock()
        deadlines: list[datetime] = []
        if limit.until:
            deadlines.append(resolve_deadline(started_at, limit.until))
        if limit.duration:
            deadlines.append(started_at + limit.duration)
        self._deadline = min(deadlines) if deadlines else None

    @property
    def deadline(self) -> datetime | None:
        return self._deadline

    @property
    def started(self) -> int:
        with self._lock:
            return self._started

    def take(self) -> tuple[bool, str]:
        """Reserves a slot for one file. False means no more work is allowed."""
        with self._lock:
            if self._cap is not None and self._started >= self._cap:
                return False, f"run limit: {self._cap} files"
            if self._deadline is not None and self._clock() >= self._deadline:
                return False, f"time is up ({self._deadline:%H:%M})"
            self._started += 1
            return True, ""

    def give_back(self) -> None:
        """The file needed no encoding, so it does not count towards the limit."""
        with self._lock:
            self._started = max(0, self._started - 1)

    def status(self) -> str:
        if self.limit.unlimited:
            return ""
        parts: list[str] = []
        with self._lock:
            started = self._started
        if self._cap is not None:
            parts.append(f"{started}/{self._cap} files taken")
        if self._deadline is not None:
            left = self._deadline - self._clock()
            seconds = max(0, int(left.total_seconds()))
            parts.append(f"until stop {seconds // 3600:02d}:{seconds % 3600 // 60:02d}")
        return " · ".join(parts)

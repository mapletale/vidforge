"""Ограничение объёма работы за один запуск («ночной режим»).

Принцип: ограничение никогда не прерывает уже начатый файл. Оно лишь
запрещает браться за новые. Всё, что не успели, останется нетронутым,
а журнал при следующем запуске сам пропустит готовое и продолжит с места
остановки.
"""

from __future__ import annotations

import re
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, time, timedelta

_HOUR_UNITS = frozenset({"h", "ч", "hr", "hour", "hours", "час", "часа", "часов"})
_MINUTE_UNITS = frozenset({"m", "м", "min", "мин", "минут", "минуты", "минута"})
_HHMM_RE = re.compile(r"^\s*(\d{1,2})[:.](\d{2})\s*$")


def parse_duration(text: str) -> timedelta:
    """'6h30m', '6ч', '90m', '2:30', '2h30', '1.5h' -> timedelta.

    Число без единицы — часы, если оно одно ('6'), и минуты, если идёт
    после часов ('2h30').
    """
    raw = text.strip().lower()
    if not raw:
        raise ValueError("пустое значение")

    clock = _HHMM_RE.match(raw)
    if clock:
        return timedelta(hours=int(clock.group(1)), minutes=int(clock.group(2)))

    tokens = re.findall(r"(\d+(?:[.,]\d+)?)\s*([a-zа-я]*)", raw)
    leftover = re.sub(r"(\d+(?:[.,]\d+)?)\s*([a-zа-я]*)", "", raw).strip()
    if not tokens or leftover:
        raise ValueError("не удалось разобрать длительность")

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
                raise ValueError(f"непонятно, что значит {value} без единицы")
            previous = "m"
        else:
            raise ValueError(f"непонятная единица времени: {unit!r}")
    if total <= timedelta():
        raise ValueError("не удалось разобрать длительность")
    return total


def parse_clock(text: str) -> time:
    """'07:00' -> time(7, 0)."""
    match = _HHMM_RE.match(text)
    if not match:
        raise ValueError("ожидается время в формате ЧЧ:ММ")
    hour, minute = int(match.group(1)), int(match.group(2))
    if hour > 23 or minute > 59:
        raise ValueError("такого времени не бывает")
    return time(hour, minute)


def resolve_deadline(now: datetime, clock: time) -> datetime:
    """Ближайшее наступление указанного времени суток.

    Запуск в 23:00 с остановкой в 07:00 должен целиться в утро следующего
    дня, а не в уже прошедшее сегодняшнее.
    """
    today = now.replace(
        hour=clock.hour, minute=clock.minute, second=0, microsecond=0
    )
    if today <= now:
        return today + timedelta(days=1)
    return today


@dataclass(frozen=True, slots=True)
class WorkLimit:
    """Сколько работы разрешено взять за один запуск."""

    files: int | None = None
    #: Волна = столько файлов, сколько задач идёт параллельно.
    batches: int | None = None
    #: Не начинать новые файлы после этого времени суток.
    until: time | None = None
    #: Не начинать новые файлы позже, чем через столько после старта.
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
            return "без ограничений"
        parts: list[str] = []
        cap = self.file_cap(jobs)
        if cap is not None:
            if self.batches and not self.files:
                parts.append(f"{self.batches} волны по {jobs} — до {cap} файлов")
            else:
                parts.append(f"до {cap} файлов")
        if self.until:
            parts.append(f"не начинать после {self.until:%H:%M}")
        if self.duration:
            hours, remainder = divmod(int(self.duration.total_seconds()), 3600)
            minutes = remainder // 60
            parts.append(f"не дольше {hours}ч {minutes:02d}м")
        return "; ".join(parts)


class LimitGate:
    """Пропускной пункт: решает, можно ли начинать очередной файл."""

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
        """Резервирует слот под один файл. False — работать больше нельзя."""
        with self._lock:
            if self._cap is not None and self._started >= self._cap:
                return False, f"лимит запуска: {self._cap} файлов"
            if self._deadline is not None and self._clock() >= self._deadline:
                return False, f"время вышло ({self._deadline:%H:%M})"
            self._started += 1
            return True, ""

    def status(self) -> str:
        if self.limit.unlimited:
            return ""
        parts: list[str] = []
        with self._lock:
            started = self._started
        if self._cap is not None:
            parts.append(f"{started}/{self._cap} файлов взято")
        if self._deadline is not None:
            left = self._deadline - self._clock()
            seconds = max(0, int(left.total_seconds()))
            parts.append(f"до стопа {seconds // 3600:02d}:{seconds % 3600 // 60:02d}")
        return " · ".join(parts)

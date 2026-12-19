"""Простой построчный вывод — для cron, systemd и перенаправления в файл.

Живая панель требует терминала: под systemd она превратится в кашу из
управляющих последовательностей. Этот класс повторяет интерфейс Dashboard,
но печатает по одной строке на событие.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import datetime

from ..config import EncodeConfig
from ..cpustat import CpuMeter
from ..discovery import Plan, Task, TaskState
from ..utils import human_size, human_time

_MARK = {
    TaskState.SUCCESS: "OK  ",
    TaskState.FAILED: "FAIL",
    TaskState.SKIPPED: "SKIP",
    TaskState.CONFLICT: "WARN",
    TaskState.CANCELLED: "STOP",
    TaskState.DEFERRED: "HOLD",
}


class PlainReporter:
    """Тот же набор методов, что у Dashboard, но без псевдографики."""

    def __init__(self, console, config: EncodeConfig, plan: Plan) -> None:
        self.console = console
        self.config = config
        self.plan = plan
        self._lock = threading.Lock()
        self._total = len(plan.pending)
        self._done = 0
        self.cpu = CpuMeter()
        self.limit_status: Callable[[], str] | None = None

    def _say(self, text: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        # markup=False: разметка rich в логах systemd только мешает.
        self.console.print(f"{stamp} {text}", markup=False, highlight=False)

    # -- интерфейс, ожидаемый оркестратором ------------------------------

    def begin(self) -> None:
        self._say(
            f"старт: {self._total} файлов, "
            f"{human_size(self.plan.pending_input_size)}, "
            f"профиль {self.config.profile_name}, "
            f"{self.config.jobs}×{self.config.threads_per_job} потоков"
        )

    def finish(self) -> None:
        self._say("очередь исчерпана")

    def on_start(self, task: Task) -> None:
        with self._lock:
            self._say(f"---- начат   {task.source.name} ({human_size(task.size)})")

    def on_progress(self, task, percent, eta, fps) -> None:
        # В неинтерактивном режиме проценты не печатаем: они превратили бы
        # лог в тысячи строк. Итог по файлу пишется в on_finish.
        return

    def on_finish(self, task: Task) -> None:
        self.cpu.sample()
        with self._lock:
            self._done += 1
            mark = _MARK.get(task.state, "....")
            if task.state is TaskState.SUCCESS:
                saved = 100 * (1 - task.output_size / max(task.size, 1))
                detail = (
                    f"{human_size(task.size)} -> {human_size(task.output_size)} "
                    f"(-{saved:.0f}%), {human_time(task.elapsed)}"
                )
            else:
                detail = task.reason
            self._say(
                f"{mark} [{self._done}/{self._total}] {task.source.name} — {detail}"
            )

    def note(self, markup: str) -> None:
        # Убираем разметку rich вида [warn]...[/warn].
        import re

        with self._lock:
            self._say(re.sub(r"\[/?[a-z.]+\]", "", markup))

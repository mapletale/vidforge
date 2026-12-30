"""Plain line-by-line output for cron, systemd and redirection to a file.

The live dashboard needs a terminal: under systemd it turns into a mess of
escape sequences. This class mirrors the Dashboard interface
but prints one line per event.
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
    """Same methods as Dashboard, without box drawing."""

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
        # markup=False: rich markup only gets in the way in systemd logs.
        self.console.print(f"{stamp} {text}", markup=False, highlight=False)

    # -- interface expected by the orchestrator ---------------------------

    def begin(self) -> None:
        self._say(
            f"start: {self._total} files, "
            f"{human_size(self.plan.pending_input_size)}, "
            f"preset {self.config.profile_name}, "
            f"{self.config.jobs}x{self.config.threads_per_job} threads"
        )

    def finish(self) -> None:
        self._say("queue exhausted")

    def on_start(self, task: Task) -> None:
        with self._lock:
            self._say(f"---- started {task.source.name} ({human_size(task.size)})")

    def on_progress(self, task, percent, eta, fps) -> None:
        # Percentages are not printed in non-interactive mode: they would turn
        # the log into thousands of lines. The per-file result goes to on_finish.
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
                    f"({-saved:+.0f}%), {human_time(task.elapsed)}"
                )
            else:
                detail = task.reason
            self._say(
                f"{mark} [{self._done}/{self._total}] {task.source.name} — {detail}"
            )

    def note(self, markup: str) -> None:
        # Strip rich markup such as [warn]...[/warn].
        import re

        with self._lock:
            self._say(re.sub(r"\[/?[a-z.]+\]", "", markup))

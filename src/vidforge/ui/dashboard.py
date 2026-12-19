"""Live progress dashboard: overall progress, active tasks, event feed."""

from __future__ import annotations

import threading
from collections import deque
from collections.abc import Callable
from time import monotonic

from rich.console import Console, Group
from rich.live import Live
from rich.panel import Panel
from rich.progress import (
    BarColumn,
    Progress,
    SpinnerColumn,
    TaskProgressColumn,
    TextColumn,
    TimeElapsedColumn,
)
from rich.table import Table
from rich.text import Text

from ..config import EncodeConfig
from ..constants import EVENT_LOG_SIZE
from ..cpustat import CpuMeter
from ..discovery import Plan, Task, TaskState
from ..utils import human_size, human_time, shorten_middle
from .theme import ICON

_STATE_ICON = {
    TaskState.SUCCESS: ICON["success"],
    TaskState.FAILED: ICON["failed"],
    TaskState.SKIPPED: ICON["skipped"],
    TaskState.CONFLICT: ICON["conflict"],
    TaskState.CANCELLED: ICON["cancelled"],
    TaskState.DEFERRED: ICON["deferred"],
}


class Dashboard:
    """Renders the progress of the work. All methods are thread-safe."""

    def __init__(self, console: Console, config: EncodeConfig, plan: Plan) -> None:
        self.console = console
        self.config = config
        self.plan = plan
        self._lock = threading.Lock()
        self._events: deque[Text] = deque(maxlen=EVENT_LOG_SIZE)
        self._started = monotonic()

        self._total_bytes = max(1, plan.pending_input_size)
        self._done_bytes = 0
        self._counts = {state: 0 for state in TaskState}
        self._saved_in = 0
        self._saved_out = 0
        self.cpu = CpuMeter()
        self._live: Live | None = None
        self._stop_refresh = threading.Event()
        self._refresher: threading.Thread | None = None
        #: Filled in by the orchestrator when a run limit is set.
        self.limit_status: Callable[[], str] | None = None

        self.overall = Progress(
            TextColumn("[key]Overall progress[/key]"),
            BarColumn(
                bar_width=None,
                complete_style="bar.done",
                finished_style="bar.done",
                pulse_style="accent",
            ),
            TaskProgressColumn(),
            TextColumn("[muted]{task.fields[detail]}[/muted]"),
            TimeElapsedColumn(),
            console=console,
            expand=True,
        )
        self._overall_id = self.overall.add_task(
            "overall", total=self._total_bytes, detail=""
        )

        self.jobs = Progress(
            SpinnerColumn(style="accent"),
            TextColumn("[value]{task.fields[name]}[/value]"),
            BarColumn(
                bar_width=28,
                complete_style="bar.done",
                finished_style="bar.done",
            ),
            TaskProgressColumn(),
            TextColumn("[muted]{task.fields[stats]}[/muted]"),
            console=console,
            expand=True,
        )
        self._job_ids: dict[int, int] = {}

    # -- rendering ---------------------------------------------------------

    def _header(self) -> Panel:
        preset = self.config.preset
        marks = preset.engine.value
        if preset.multipass:
            marks += f", {len(preset.passes)} passes"
        line = Text.from_markup(
            f"[key]{preset.name}[/key] · [muted]{marks}[/muted] · "
            f"[key]{self.config.jobs}[/key]×"
            f"[key]{self.config.threads_per_job}[/key] threads · "
            + (
                "[err]replacing originals[/err]"
                if self.config.replace
                else "[ok]originals kept[/ok]"
            )
        )
        return Panel(line, border_style="panel.border", padding=(0, 2))

    def _stats(self) -> Table:
        table = Table.grid(padding=(0, 3))
        table.add_column(style="key", justify="right")
        table.add_column(style="value")
        table.add_column(style="key", justify="right")
        table.add_column(style="value")

        done = self._counts[TaskState.SUCCESS]
        failed = self._counts[TaskState.FAILED]
        skipped = self._counts[TaskState.SKIPPED]
        elapsed = monotonic() - self._started
        eta = None
        if self._done_bytes > 0:
            rate = self._done_bytes / max(elapsed, 1e-6)
            eta = (self._total_bytes - self._done_bytes) / max(rate, 1e-6)

        ratio = ""
        if self._saved_in and self._saved_out:
            ratio = f"  (−{(1 - self._saved_out / self._saved_in) * 100:.1f}%)"

        cpu = self.cpu.snapshot()
        if cpu.known:
            style = (
                "ok" if cpu.current >= 75
                else "warn" if cpu.current >= 45
                else "err"
            )
            cpu_text = (
                f"[{style}]{cpu.current:.0f}%[/{style}] "
                f"[muted](average {cpu.average:.0f}%)[/muted]"
            )
        else:
            cpu_text = "[muted]no data[/muted]"

        table.add_row("Done", f"[ok]{done}[/ok]", "Elapsed", human_time(elapsed))
        table.add_row("CPU load", cpu_text, "", "")
        table.add_row(
            "Failed",
            f"[err]{failed}[/err]" if failed else "0",
            "Remaining",
            f"~{human_time(eta)}",
        )
        table.add_row(
            "Skipped",
            f"[muted]{skipped}[/muted]",
            "Saved",
            f"{human_size(self._saved_in - self._saved_out)}{ratio}",
        )
        if self.limit_status is not None:
            status = self.limit_status()
            if status:
                deferred = self._counts[TaskState.DEFERRED]
                table.add_row(
                    "Limit",
                    f"[warn]{status}[/warn]",
                    "Deferred",
                    f"[muted]{deferred}[/muted]" if deferred else "0",
                )
        return table

    def _events_panel(self) -> Panel:
        body = Group(*self._events) if self._events else Text(
            "waiting...", style="muted"
        )
        return Panel(
            body,
            title="[key]Events[/key]",
            border_style="panel.border",
            padding=(0, 2),
        )

    def render(self) -> Group:
        return Group(
            self._header(),
            self.overall,
            Panel(
                self.jobs,
                title="[key]In progress[/key]",
                border_style="panel.border",
                padding=(0, 1),
            ),
            self._stats(),
            self._events_panel(),
        )

    def begin(self) -> None:
        """Turns on live redrawing."""
        self._live = Live(
            self.render(),
            console=self.console,
            refresh_per_second=8,
            transient=False,
        )
        self._live.start()
        self._stop_refresh.clear()

        def loop() -> None:
            ticks = 0
            while not self._stop_refresh.wait(0.25):
                ticks += 1
                if ticks % 8 == 0:  # every two seconds
                    self.cpu.sample()
                if self._live is not None:
                    self._live.update(self.render())

        self._refresher = threading.Thread(target=loop, daemon=True)
        self._refresher.start()

    def finish(self) -> None:
        self._stop_refresh.set()
        if self._refresher is not None:
            self._refresher.join(timeout=1)
            self._refresher = None
        if self._live is not None:
            self._live.update(self.render())
            self._live.stop()
            self._live = None

    # -- events ------------------------------------------------------------

    def _push(self, markup: str) -> None:
        self._events.append(Text.from_markup(markup))

    def on_start(self, task: Task) -> None:
        with self._lock:
            job_id = self.jobs.add_task(
                "job",
                total=100,
                name=shorten_middle(task.display_name, 46),
                stats=human_size(task.size),
            )
            self._job_ids[id(task)] = job_id

    def on_progress(
        self, task: Task, percent: float, eta: float | None, fps: float | None
    ) -> None:
        with self._lock:
            job_id = self._job_ids.get(id(task))
            if job_id is None:
                return
            stats = []
            if fps:
                stats.append(f"{fps:.1f} fps")
            if eta:
                stats.append(f"ETA {human_time(eta)}")
            self.jobs.update(
                job_id,
                completed=min(percent, 100.0),
                stats=" · ".join(stats) or human_size(task.size),
            )

    def on_finish(self, task: Task) -> None:
        with self._lock:
            job_id = self._job_ids.pop(id(task), None)
            if job_id is not None:
                self.jobs.remove_task(job_id)

            self._counts[task.state] += 1
            self._done_bytes = min(
                self._done_bytes + task.size, self._total_bytes
            )
            if task.state is TaskState.SUCCESS:
                self._saved_in += task.size
                self._saved_out += task.output_size

            self.overall.update(
                self._overall_id,
                completed=self._done_bytes,
                detail=(
                    f"{human_size(self._done_bytes)} / "
                    f"{human_size(self._total_bytes)}"
                ),
            )

            icon = _STATE_ICON.get(task.state, ICON["pending"])
            name = shorten_middle(task.display_name, 52)
            if task.state is TaskState.SUCCESS:
                delta = 100 * (1 - task.output_size / max(task.size, 1))
                suffix = (
                    f"[muted]{human_size(task.size)} → "
                    f"{human_size(task.output_size)} "
                    f"(−{delta:.0f}%), {human_time(task.elapsed)}[/muted]"
                )
            else:
                suffix = f"[muted]{task.reason}[/muted]"
            self._push(f"{icon} {name}  {suffix}")

    def note(self, markup: str) -> None:
        with self._lock:
            self._push(markup)

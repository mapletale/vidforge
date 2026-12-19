"""Final report after the work is done."""

from __future__ import annotations

from rich.console import Console, Group
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from ..discovery import Plan, TaskState
from ..journal import RunLog
from ..utils import human_size, human_time
from .theme import ICON

_TITLES = {
    TaskState.SUCCESS: ("Succeeded", "ok"),
    TaskState.FAILED: ("Failed", "err"),
    TaskState.SKIPPED: ("Skipped", "muted"),
    TaskState.CONFLICT: ("Conflicts", "warn"),
    TaskState.CANCELLED: ("Cancelled", "muted"),
    TaskState.DEFERRED: ("Deferred by limit", "warn"),
}


def render_report(
    console: Console,
    plan: Plan,
    elapsed: float,
    run_log: RunLog,
    utilisation=None,
    advice: str = "",
) -> None:
    counts: dict[TaskState, int] = {}
    for task in plan.tasks:
        counts[task.state] = counts.get(task.state, 0) + 1

    total_in = sum(t.size for t in plan.tasks if t.state is TaskState.SUCCESS)
    total_out = sum(
        t.output_size for t in plan.tasks if t.state is TaskState.SUCCESS
    )

    table = Table.grid(padding=(0, 3))
    table.add_column(style="key", justify="right")
    table.add_column(style="value")

    for state, (title, style) in _TITLES.items():
        value = counts.get(state, 0)
        if value:
            table.add_row(title, f"[{style}]{value}[/{style}]")

    table.add_row("Elapsed", human_time(elapsed))
    if total_in:
        saved = (1 - total_out / total_in) * 100
        table.add_row("Before", human_size(total_in))
        table.add_row("After", human_size(total_out))
        table.add_row(
            "Saved",
            f"[ok]{human_size(total_in - total_out)} ({saved:.1f}%)[/ok]",
        )
    else:
        table.add_row("Saved", "[muted]no new files processed[/muted]")

    if utilisation is not None and utilisation.known:
        style = "ok" if utilisation.average >= 75 else "warn"
        table.add_row(
            "CPU load",
            f"[{style}]average {utilisation.average:.0f}%[/{style}]",
        )
    table.add_row("Run logs", str(run_log.dir))

    blocks: list = [table]

    if advice:
        blocks.append(Text())
        blocks.append(Text.from_markup(advice))

    deferred = [t for t in plan.tasks if t.state is TaskState.DEFERRED]
    if deferred:
        left = sum(t.size for t in deferred)
        blocks.append(Text())
        blocks.append(
            Text.from_markup(
                f"[warn]Left for next time: {len(deferred)} files "
                f"({human_size(left)}).[/warn]\n"
                "[muted]Run again with the same settings: finished files will be "
                "skipped and the work continues where it stopped.[/muted]"
            )
        )

    failures = [t for t in plan.tasks if t.state is TaskState.FAILED]
    if failures:
        fail_table = Table(
            title="[err]Failed files[/err]",
            border_style="err",
            show_lines=False,
            expand=True,
        )
        fail_table.add_column("File", style="value", overflow="fold")
        fail_table.add_column("Reason", style="muted", overflow="fold")
        for task in failures[:15]:
            fail_table.add_row(task.source.name, task.reason)
        if len(failures) > 15:
            fail_table.caption = f"...and {len(failures) - 15} more, details in the log"
        blocks.append(Text())
        blocks.append(fail_table)

    icon = ICON["success"] if not failures else ICON["conflict"]
    console.print(
        Panel(
            Group(*blocks),
            title=f"{icon} [brand]Work finished[/brand]",
            border_style="panel.border",
            padding=(1, 2),
        )
    )

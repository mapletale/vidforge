"""Итоговый отчёт после завершения работы."""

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
    TaskState.SUCCESS: ("Успешно", "ok"),
    TaskState.FAILED: ("Ошибок", "err"),
    TaskState.SKIPPED: ("Пропущено", "muted"),
    TaskState.CONFLICT: ("Конфликтов", "warn"),
    TaskState.CANCELLED: ("Отменено", "muted"),
    TaskState.DEFERRED: ("Отложено лимитом", "warn"),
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

    table.add_row("Время работы", human_time(elapsed))
    if total_in:
        saved = (1 - total_out / total_in) * 100
        table.add_row("Было", human_size(total_in))
        table.add_row("Стало", human_size(total_out))
        table.add_row(
            "Экономия",
            f"[ok]{human_size(total_in - total_out)} ({saved:.1f}%)[/ok]",
        )
    else:
        table.add_row("Экономия", "[muted]новых файлов не обработано[/muted]")

    if utilisation is not None and utilisation.known:
        style = "ok" if utilisation.average >= 75 else "warn"
        table.add_row(
            "Загрузка ЦП",
            f"[{style}]в среднем {utilisation.average:.0f}%[/{style}]",
        )
    table.add_row("Логи запуска", str(run_log.dir))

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
                f"[warn]Осталось на следующий раз: {len(deferred)} файлов "
                f"({human_size(left)}).[/warn]\n"
                "[muted]Запустите с теми же настройками — готовое будет "
                "пропущено, работа продолжится с места остановки.[/muted]"
            )
        )

    failures = [t for t in plan.tasks if t.state is TaskState.FAILED]
    if failures:
        fail_table = Table(
            title="[err]Файлы с ошибками[/err]",
            border_style="err",
            show_lines=False,
            expand=True,
        )
        fail_table.add_column("Файл", style="value", overflow="fold")
        fail_table.add_column("Причина", style="muted", overflow="fold")
        for task in failures[:15]:
            fail_table.add_row(task.source.name, task.reason)
        if len(failures) > 15:
            fail_table.caption = f"…и ещё {len(failures) - 15}, подробности в логе"
        blocks.append(Text())
        blocks.append(fail_table)

    icon = ICON["success"] if not failures else ICON["conflict"]
    console.print(
        Panel(
            Group(*blocks),
            title=f"{icon} [brand]Работа завершена[/brand]",
            border_style="panel.border",
            padding=(1, 2),
        )
    )

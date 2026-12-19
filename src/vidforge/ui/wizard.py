"""Интерактивный мастер: собирает EncodeConfig в диалоге с пользователем."""

from __future__ import annotations

import re
from pathlib import Path

import questionary
from questionary import Choice
from rich.align import Align
from rich.console import Console, Group
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from ..config import EncodeConfig, SaveMode
from ..constants import APP_VERSION
from ..limits import WorkLimit, parse_clock, parse_duration
from ..nightmode import LIMIT_OPTIONS, compose_limit, option_by_key
from ..planner import plan_parallelism
from ..presets.model import Preset
from ..presets.registry import Registry
from ..tracks import SubtitleMode, TrackPolicy, parse_languages
from ..utils import expand_user_path, human_size
from .theme import BANNER
from .trackwizard import ask_style, ask_tracks_from_files

QUESTION_STYLE = questionary.Style(
    [
        ("qmark", "fg:#7dcfff bold"),
        ("question", "bold"),
        ("answer", "fg:#9ece6a bold"),
        ("pointer", "fg:#bb9af7 bold"),
        ("highlighted", "fg:#bb9af7 bold"),
        ("selected", "fg:#9ece6a"),
        ("separator", "fg:#565f89"),
        ("instruction", "fg:#565f89"),
    ]
)


class Cancelled(Exception):
    """Пользователь прервал мастер."""


def _ask(question):
    answer = question.ask()
    if answer is None:
        raise Cancelled
    return answer


def show_banner(console: Console) -> None:
    header = Text(BANNER, style="brand")
    subtitle = Text(
        f"пакетное перекодирование видео · v{APP_VERSION}",
        style="muted",
    )
    console.print(
        Panel(
            Group(Align.center(header), Align.center(subtitle)),
            border_style="panel.border",
            padding=(0, 2),
        )
    )


def ask_input_dir(console: Console) -> Path:
    while True:
        raw = _ask(
            questionary.path(
                "Папка с видео (можно перетащить в терминал):",
                only_directories=True,
                style=QUESTION_STYLE,
            )
        )
        path = expand_user_path(raw)
        if path.is_dir():
            return path.resolve()
        console.print(f"[err]Папка не найдена:[/err] {path}")


def ask_profile(registry: Registry) -> Preset:
    """Плоский список готовых профилей — без вложенных переключателей."""
    if not registry.presets:
        raise Cancelled

    choices = []
    for preset in registry.presets:
        marks = [preset.engine.value]
        if preset.multipass:
            marks.append(f"{len(preset.passes)} прохода")
        if not preset.builtin:
            marks.append("свой")
        choices.append(
            Choice(f"{preset.name}   [{', '.join(marks)}]", preset)
        )

    return _ask(
        questionary.select(
            "Профиль кодирования:",
            choices=choices,
            style=QUESTION_STYLE,
            use_shortcuts=False,
        )
    )

def ask_tracks(preset: Preset) -> TrackPolicy:
    """Языки звука и субтитров и режим субтитров. Умолчания — из пресета."""
    base = preset.tracks
    if not preset.supports_tracks:
        return base

    mode = _ask(
        questionary.select(
            "Субтитры:",
            choices=[Choice(item.title, item) for item in SubtitleMode],
            default=base.subtitles,
            style=QUESTION_STYLE,
        )
    )

    def valid_languages(text: str) -> bool | str:
        return True if re.fullmatch(r"[\w\s,;*]*", text) else "Например: rus, eng"

    audio = _ask(
        questionary.text(
            "Языки звука по порядку (пусто — все дорожки):",
            default=", ".join(base.audio_languages),
            instruction="например: rus, eng",
            validate=valid_languages,
            style=QUESTION_STYLE,
        )
    )
    subtitle_languages = base.subtitle_languages
    if mode in (SubtitleMode.SOFT, SubtitleMode.BURN):
        subtitle_languages = parse_languages(
            _ask(
                questionary.text(
                    "Языки субтитров по порядку (пусто — любые):",
                    default=", ".join(base.subtitle_languages),
                    instruction="например: rus",
                    validate=valid_languages,
                    style=QUESTION_STYLE,
                )
            )
        )
    style = (
        ask_style(_ask, QUESTION_STYLE) if mode is SubtitleMode.BURN else None
    )
    return TrackPolicy(
        style=style,
        audio_languages=parse_languages(audio),
        subtitle_languages=subtitle_languages,
        subtitles=mode,
        drop_commentary=base.drop_commentary,
        external_subtitles=base.external_subtitles,
        audio_limit=base.audio_limit,
    )


def ask_limit(console: Console) -> WorkLimit:
    """Ночной режим: сколько работы взять за один запуск."""
    console.print(
        Panel(
            Text.from_markup(
                "Ограничение ставит на паузу только [warn]начало новых[/warn] "
                "файлов.\nУже идущее кодирование всегда доводится до конца, "
                "поэтому\nоборванных файлов не бывает. Недоделанное останется "
                "на\nследующий запуск — журнал сам продолжит с места остановки."
            ),
            title="[key]Объём работы за один запуск[/key]",
            border_style="panel.border",
            padding=(1, 2),
        )
    )

    chosen = _ask(
        questionary.select(
            "Сколько работы берём?",
            choices=[
                Choice(option.label, option.key) for option in LIMIT_OPTIONS
            ],
            style=QUESTION_STYLE,
        )
    )
    option = option_by_key(chosen)
    if not option.manual:
        return option.limit

    return ask_limit_manual(console)


def ask_limit_manual(console: Console) -> WorkLimit:
    """Ручная настройка: любое сочетание ограничений."""
    while True:
        kinds = _ask(
            questionary.checkbox(
                "Чем ограничиваем? Пробел — отметить, Enter — подтвердить:",
                choices=[
                    Choice("Числом волн (волна = все параллельные задачи)", "batches"),
                    Choice("Числом файлов", "files"),
                    Choice("Временем суток — не начинать после ЧЧ:ММ", "until"),
                    Choice("Длительностью — работать не дольше N часов", "duration"),
                ],
                style=QUESTION_STYLE,
            )
        )
        if kinds:
            break
        console.print(
            "[warn]Ничего не отмечено.[/warn] [muted]Отмечать нужно "
            "пробелом, Enter только подтверждает.[/muted]"
        )
        if not questionary.confirm(
            "Попробовать ещё раз?", default=True, style=QUESTION_STYLE
        ).ask():
            return WorkLimit()

    def positive(text: str) -> bool | str:
        text = text.strip()
        if text.isdigit() and int(text) > 0:
            return True
        return "нужно целое число больше нуля"

    def valid_clock(text: str) -> bool | str:
        try:
            parse_clock(text)
            return True
        except ValueError as error:
            return str(error)

    def valid_duration(text: str) -> bool | str:
        try:
            parse_duration(text)
            return True
        except ValueError as error:
            return str(error)

    batches = files = until = duration = None

    if "batches" in kinds:
        batches = int(
            _ask(
                questionary.text(
                    "Сколько волн:", default="2",
                    validate=positive, style=QUESTION_STYLE,
                )
            )
        )
    if "files" in kinds:
        files = int(
            _ask(
                questionary.text(
                    "Сколько файлов:", default="10",
                    validate=positive, style=QUESTION_STYLE,
                )
            )
        )
    if "until" in kinds:
        until = parse_clock(
            _ask(
                questionary.text(
                    "Не начинать новые файлы после (ЧЧ:ММ):", default="07:00",
                    validate=valid_clock, style=QUESTION_STYLE,
                )
            )
        )
    if "duration" in kinds:
        duration = parse_duration(
            _ask(
                questionary.text(
                    "Работать не дольше (например 6h30m):", default="6h",
                    validate=valid_duration, style=QUESTION_STYLE,
                )
            )
        )

    limit = compose_limit(
        kinds, batches=batches, files=files, until=until, duration=duration
    )
    if limit.unlimited:
        console.print("[muted]Ограничений не задано — обработаем всё.[/muted]")
    return limit


def ask_save_mode(console: Console) -> SaveMode:
    mode = _ask(
        questionary.select(
            "Куда сохранять результат:",
            choices=[
                Choice(
                    "В отдельную папку рядом — оригиналы не трогаем (безопасно)",
                    SaveMode.SEPARATE,
                ),
                Choice(
                    "На месте, с удалением оригиналов",
                    SaveMode.REPLACE,
                ),
            ],
            style=QUESTION_STYLE,
        )
    )
    if mode is not SaveMode.REPLACE:
        return mode

    console.print(
        Panel(
            Text.from_markup(
                "Оригинал удаляется [warn]только[/warn] после того, как результат\n"
                "успешно закодирован, проверен ffprobe и перемещён на своё место.\n"
                "Файлы с ошибкой кодирования остаются нетронутыми.\n\n"
                "[err]Отменить удаление уже обработанных файлов будет нельзя.[/err]\n"
                "Рекомендуется иметь резервную копию."
            ),
            title="[warn]Режим с заменой оригиналов[/warn]",
            border_style="warn",
            padding=(1, 2),
        )
    )
    confirmed = _ask(
        questionary.confirm(
            "Всё верно, удалять оригиналы?",
            default=False,
            style=QUESTION_STYLE,
        )
    )
    if not confirmed:
        return SaveMode.SEPARATE
    return mode


def build_config(console: Console, registry: Registry) -> EncodeConfig:
    input_dir = ask_input_dir(console)
    preset = ask_profile(registry)
    tracks = preset.tracks
    if preset.supports_tracks:
        tracks = ask_tracks_from_files(
            console, preset, input_dir, _ask, QUESTION_STYLE
        ) or ask_tracks(preset)
    save_mode = ask_save_mode(console)
    limit = ask_limit(console)

    parallel = plan_parallelism(
        memory_per_job_mb=preset.memory_per_job_mb,
        cpu_per_job=preset.cpu_per_job,
    )
    return EncodeConfig(
        input_dir=input_dir,
        preset=preset,
        save_mode=save_mode,
        jobs=parallel.jobs,
        threads_per_job=parallel.threads_per_job,
        limit=limit,
        track_policy=tracks,
    )


def summary_panel(config: EncodeConfig, plan, free_bytes: int) -> Panel:
    table = Table.grid(padding=(0, 2))
    table.add_column(style="key", justify="right")
    table.add_column(style="value")

    preset = config.preset
    pending = plan.pending
    skipped = [t for t in plan.tasks if t.state.value == "skipped"]
    conflicts = [t for t in plan.tasks if t.state.value == "conflict"]

    mode_style = "err" if config.replace else "ok"
    table.add_row("Режим", f"[{mode_style}]{config.save_mode.title}[/{mode_style}]")
    table.add_row("Профиль", f"[value]{preset.name}[/value]")
    table.add_row(
        "Движок",
        preset.engine.value
        + (f" · {len(preset.passes)} прохода" if preset.multipass else ""),
    )
    if preset.description:
        table.add_row("", f"[muted]{preset.description}[/muted]")
    if preset.supports_tracks:
        table.add_row("Дорожки", config.tracks.describe())
    else:
        table.add_row("Дорожки", "[muted]заданы в самом пресете[/muted]")
    table.add_row(
        "Параллелизм",
        f"{config.jobs} задач × {config.threads_per_job} потоков "
        f"[muted](изменить: --jobs N)[/muted]",
    )
    if not config.limit.unlimited:
        table.add_row(
            "Лимит запуска", f"[warn]{config.limit.describe(config.jobs)}[/warn]"
        )
    table.add_row("", "")
    table.add_row("Источник", str(config.input_dir))
    table.add_row("Результат", str(config.output_dir))
    table.add_row(
        "К обработке",
        f"{len(pending)} файлов · {human_size(plan.pending_input_size)}",
    )
    if skipped:
        table.add_row("Пропустим", f"[muted]{len(skipped)} уже готовы[/muted]")
    if conflicts:
        table.add_row("Конфликты", f"[warn]{len(conflicts)} пропущены[/warn]")
    if plan.stale_temp_files:
        table.add_row(
            "Мусор",
            f"[muted]{len(plan.stale_temp_files)} недописанных файлов "
            f"будет удалено[/muted]",
        )
    table.add_row("Свободно на диске", human_size(free_bytes))

    return Panel(
        table,
        title="[brand]Параметры запуска[/brand]",
        border_style="panel.border",
        padding=(1, 2),
    )

def confirm_start() -> bool:
    return bool(
        questionary.confirm(
            "Начать конвертацию?", default=True, style=QUESTION_STYLE
        ).ask()
    )


def show_conflicts(console: Console, plan) -> None:
    conflicts = [t for t in plan.tasks if t.state.value == "conflict"]
    if not conflicts:
        return
    table = Table(
        title="[warn]Пропущены во избежание потери данных[/warn]",
        border_style="warn",
        show_lines=False,
    )
    table.add_column("Файл", style="value", overflow="fold")
    table.add_column("Причина", style="muted", overflow="fold")
    for task in conflicts[:20]:
        table.add_row(task.source.name, task.reason)
    if len(conflicts) > 20:
        table.caption = f"…и ещё {len(conflicts) - 20}"
    console.print(table)

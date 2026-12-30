"""Interactive wizard: builds an EncodeConfig in a dialogue with the user."""

from __future__ import annotations

import re
from pathlib import Path

import questionary
from questionary import Choice, Separator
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
from .presetmenu import manage_presets
from .prompts import QUESTION_STYLE
from .prompts import ask as _ask
from .theme import BANNER
from .trackwizard import (
    all_tracks_policy,
    ask_all_tracks,
    ask_style,
    ask_tracks_from_files,
)


def show_banner(console: Console) -> None:
    header = Text(BANNER, style="brand")
    subtitle = Text(
        f"batch video re-encoding · v{APP_VERSION}",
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
                "Folder with videos (you can drag it into the terminal):",
                only_directories=True,
                style=QUESTION_STYLE,
            )
        )
        path = expand_user_path(raw)
        if path.is_dir():
            return path.resolve()
        console.print(f"[err]Folder not found:[/err] {path}")


#: The menu line that is not a preset.
MANAGE = "manage"


def ask_profile(console: Console, registry: Registry) -> Preset:
    """One list of presets, in sections by purpose, with a door to managing them."""
    while True:
        chosen = _ask(
            questionary.select(
                "Encoding preset:",
                choices=profile_choices(registry),
                style=QUESTION_STYLE,
                use_shortcuts=False,
            )
        )
        if chosen != MANAGE:
            return chosen
        registry = manage_presets(console, leave="Back to choosing a preset")


def profile_choices(registry: Registry) -> list:
    choices: list = []
    for title, presets in registry.grouped():
        choices.append(Separator(f"\n  {title}"))
        width = max(len(preset.name) for preset in presets)
        for preset in presets:
            label = f"{preset.name:<{width}}  {preset.purpose}".rstrip()
            choices.append(Choice(label, preset))

    choices.append(Separator("\n  Not here?"))
    choices.append(Choice("Add, copy, edit or delete presets...", MANAGE))
    return choices


def ask_tracks(preset: Preset) -> TrackPolicy:
    """Audio and subtitle languages and subtitle mode. Defaults come from the preset."""
    base = preset.tracks
    if not preset.supports_tracks:
        return base

    mode = _ask(
        questionary.select(
            "Subtitles:",
            choices=[Choice(item.title, item) for item in SubtitleMode],
            default=base.subtitles,
            style=QUESTION_STYLE,
        )
    )

    def valid_languages(text: str) -> bool | str:
        return True if re.fullmatch(r"[\w\s,;*]*", text) else "For example: rus, eng"

    audio = _ask(
        questionary.text(
            "Audio languages in order (empty = all tracks):",
            default=", ".join(base.audio_languages),
            instruction="for example: rus, eng",
            validate=valid_languages,
            style=QUESTION_STYLE,
        )
    )
    subtitle_languages = base.subtitle_languages
    if mode in (SubtitleMode.SOFT, SubtitleMode.BURN):
        subtitle_languages = parse_languages(
            _ask(
                questionary.text(
                    "Subtitle languages in order (empty = any):",
                    default=", ".join(base.subtitle_languages),
                    instruction="for example: rus",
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
    """Night mode: how much work to take in one run."""
    console.print(
        Panel(
            Text.from_markup(
                "A limit only pauses [warn]the start of new[/warn] "
                "files.\nAn encode already in progress always runs to the end, "
                "so\nthere are never half-written files. Whatever is left stays "
                "for the\nnext run, and the journal continues where it stopped."
            ),
            title="[key]Amount of work per run[/key]",
            border_style="panel.border",
            padding=(1, 2),
        )
    )

    chosen = _ask(
        questionary.select(
            "How much work to take?",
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
    """Manual setup: any combination of limits."""
    while True:
        kinds = _ask(
            questionary.checkbox(
                "Limit by what? Space = tick, Enter = confirm:",
                choices=[
                    Choice("Number of waves (wave = all parallel jobs)", "batches"),
                    Choice("Number of files", "files"),
                    Choice("Time of day: no new files after HH:MM", "until"),
                    Choice("Duration: work no longer than N hours", "duration"),
                ],
                style=QUESTION_STYLE,
            )
        )
        if kinds:
            break
        console.print(
            "[warn]Nothing ticked.[/warn] [muted]Tick items with "
            "Space; Enter only confirms.[/muted]"
        )
        if not questionary.confirm(
            "Try again?", default=True, style=QUESTION_STYLE
        ).ask():
            return WorkLimit()

    def positive(text: str) -> bool | str:
        text = text.strip()
        if text.isdigit() and int(text) > 0:
            return True
        return "a whole number greater than zero is required"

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
                    "How many waves:", default="2",
                    validate=positive, style=QUESTION_STYLE,
                )
            )
        )
    if "files" in kinds:
        files = int(
            _ask(
                questionary.text(
                    "How many files:", default="10",
                    validate=positive, style=QUESTION_STYLE,
                )
            )
        )
    if "until" in kinds:
        until = parse_clock(
            _ask(
                questionary.text(
                    "No new files after (HH:MM):", default="07:00",
                    validate=valid_clock, style=QUESTION_STYLE,
                )
            )
        )
    if "duration" in kinds:
        duration = parse_duration(
            _ask(
                questionary.text(
                    "Work no longer than (e.g. 6h30m):", default="6h",
                    validate=valid_duration, style=QUESTION_STYLE,
                )
            )
        )

    limit = compose_limit(
        kinds, batches=batches, files=files, until=until, duration=duration
    )
    if limit.unlimited:
        console.print("[muted]No limits set: everything will be processed.[/muted]")
    return limit


def ask_save_mode(console: Console) -> SaveMode:
    mode = _ask(
        questionary.select(
            "Where to save the result:",
            choices=[
                Choice(
                    "To a separate folder next to it, originals untouched (safe)",
                    SaveMode.SEPARATE,
                ),
                Choice(
                    "In place, deleting the originals",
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
                "The original is deleted [warn]only[/warn] after the result\n"
                "has been encoded, verified with ffprobe and moved into place.\n"
                "Files that fail to encode or would not get smaller are\n"
                "left untouched.\n\n"
                "[err]Deletion of already processed files cannot be undone.[/err]\n"
                "Having a backup is recommended."
            ),
            title="[warn]Replacing originals[/warn]",
            border_style="warn",
            padding=(1, 2),
        )
    )
    confirmed = _ask(
        questionary.confirm(
            "Is everything right? Delete the originals?",
            default=False,
            style=QUESTION_STYLE,
        )
    )
    if not confirmed:
        return SaveMode.SEPARATE
    return mode


def build_config(console: Console, registry: Registry) -> EncodeConfig:
    input_dir = ask_input_dir(console)
    preset = ask_profile(console, registry)
    tracks = preset.tracks
    if preset.supports_tracks:
        if ask_all_tracks(preset, _ask, QUESTION_STYLE):
            tracks = all_tracks_policy(preset.tracks)
        else:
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
    table.add_row("Mode", f"[{mode_style}]{config.save_mode.title}[/{mode_style}]")
    table.add_row("Preset", f"[value]{preset.name}[/value]")
    table.add_row(
        "Engine",
        preset.engine.value
        + (f" · {len(preset.passes)} passes" if preset.multipass else ""),
    )
    if preset.description:
        table.add_row("", f"[muted]{preset.description}[/muted]")
    if preset.size is not None:
        table.add_row("File size", preset.size.describe())
    if preset.supports_tracks:
        table.add_row("Tracks", config.tracks.describe())
    else:
        table.add_row("Tracks", "[muted]fixed in the preset itself[/muted]")
    table.add_row(
        "Parallelism",
        f"{config.jobs} jobs × {config.threads_per_job} threads "
        f"[muted](change: --jobs N)[/muted]",
    )
    if not config.limit.unlimited:
        table.add_row(
            "Run limit", f"[warn]{config.limit.describe(config.jobs)}[/warn]"
        )
    table.add_row("", "")
    table.add_row("Source", str(config.input_dir))
    table.add_row("Output", str(config.output_dir))
    table.add_row(
        "To process",
        f"{len(pending)} files · {human_size(plan.pending_input_size)}",
    )
    if skipped:
        table.add_row("Skipped", f"[muted]{len(skipped)} already done[/muted]")
    if conflicts:
        table.add_row("Conflicts", f"[warn]{len(conflicts)} skipped[/warn]")
    if plan.stale_temp_files:
        table.add_row(
            "Leftovers",
            f"[muted]{len(plan.stale_temp_files)} unfinished files "
            f"will be deleted[/muted]",
        )
    table.add_row("Free disk space", human_size(free_bytes))

    return Panel(
        table,
        title="[brand]Run settings[/brand]",
        border_style="panel.border",
        padding=(1, 2),
    )

def confirm_start() -> bool:
    return bool(
        questionary.confirm(
            "Start encoding?", default=True, style=QUESTION_STYLE
        ).ask()
    )


def show_conflicts(console: Console, plan) -> None:
    conflicts = [t for t in plan.tasks if t.state.value == "conflict"]
    if not conflicts:
        return
    table = Table(
        title="[warn]Skipped to avoid data loss[/warn]",
        border_style="warn",
        show_lines=False,
    )
    table.add_column("File", style="value", overflow="fold")
    table.add_column("Reason", style="muted", overflow="fold")
    for task in conflicts[:20]:
        table.add_row(task.source.name, task.reason)
    if len(conflicts) > 20:
        table.caption = f"...and {len(conflicts) - 20} more"
    console.print(table)

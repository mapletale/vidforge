"""Managing presets: the menu in the wizard and `vidforge presets`."""

from __future__ import annotations

import shlex

import questionary
from questionary import Choice, Separator
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from ..presets.check import check_preset
from ..presets.importer import (
    CONTAINERS,
    ImportedCommand,
    ImportFailed,
    parse_command,
)
from ..presets.model import Preset
from ..presets.registry import Registry, load_registry, user_presets_dir
from ..presets.store import (
    StoreError,
    add_command,
    copy_preset,
    delete_file,
    edit_preset,
    name_problem,
    own_file,
)
from .prompts import QUESTION_STYLE, Cancelled, ask


def show_list(console: Console, registry: Registry) -> None:
    for title, presets in registry.grouped():
        table = Table(
            title=title, title_justify="left", border_style="panel.border"
        )
        table.add_column("id", style="key", no_wrap=True)
        table.add_column("name", style="value")
        table.add_column("what it is for")
        for preset in presets:
            purpose = escape(preset.purpose)
            if not preset.builtin:
                source = escape(str(preset.source))
                purpose = f"{purpose} [muted]({source})[/muted]".strip()
            table.add_row(preset.id, escape(preset.name), purpose)
        console.print(table)
    show_errors(console, registry)
    console.print(
        "[muted]Add, copy, edit or delete presets: vidforge presets[/muted]"
    )


def show_errors(console: Console, registry: Registry) -> None:
    for error in registry.errors:
        console.print(f"[err]Broken preset:[/err] {escape(str(error))}")


def show_preset(console: Console, preset: Preset) -> None:
    """The commands a preset runs, ready to be read or copied."""
    console.print(f"[value]{escape(preset.name)}[/value]  [muted]{preset.id}[/muted]")
    if preset.description:
        console.print(f"[muted]{escape(preset.description)}[/muted]")
    console.print(f"[muted]File: {escape(str(preset.source))}[/muted]")
    for spec in preset.passes:
        command = shlex.join([preset.engine.binary, *spec.args])
        console.print(command, markup=False, highlight=False, soft_wrap=True)


def report_saved(console: Console, preset: Preset, test: bool = True) -> bool:
    """Says where the preset is and tries it out. False: the test failed."""
    console.print(
        f"[ok]Saved:[/ok] {escape(preset.name)} [muted]({preset.id}, "
        f"{escape(str(preset.source))})[/muted]"
    )
    if not test:
        return True
    console.print("[muted]Test encode of two seconds...[/muted]")
    result = check_preset(preset)
    if result.ok:
        console.print("[ok]The preset works.[/ok]")
        return True
    if result.ok is None:
        console.print(f"[warn]Not tested:[/warn] {escape(result.detail)}")
        return True
    console.print(
        f"[err]The test encode failed.[/err] {escape(result.detail)}\n"
        f"[muted]The preset is saved. Fix it: vidforge presets edit "
        f"{preset.id}[/muted]"
    )
    return False


def show_notes(console: Console, command: ImportedCommand) -> None:
    for note in command.notes:
        console.print(f"[warn]![/warn] {escape(note)}")


# ------------------------------------------------------------ questions


def _ask_command(console: Console) -> ImportedCommand:
    console.print(
        "[muted]Paste a whole ffmpeg or HandBrakeCLI command, or only its "
        "options. File names are replaced automatically.[/muted]"
    )
    while True:
        text = ask(questionary.text("Command:", style=QUESTION_STYLE))
        try:
            return parse_command(text)
        except ImportFailed as error:
            console.print(f"[err]{escape(str(error))}[/err]")


def _ask_name(registry: Registry, question: str, default: str = "") -> str:
    return ask(
        questionary.text(
            question,
            default=default,
            validate=lambda text: name_problem(registry, text) or True,
            style=QUESTION_STYLE,
        )
    ).strip()


def _ask_preset(registry: Registry, question: str) -> Preset:
    choices: list = []
    for title, presets in registry.grouped():
        choices.append(Separator(f"\n  {title}"))
        choices += [Choice(preset.name, preset) for preset in presets]
    return ask(
        questionary.select(question, choices=choices, style=QUESTION_STYLE)
    )


def _confirm(question: str, default: bool = True) -> bool:
    return ask(questionary.confirm(question, default=default, style=QUESTION_STYLE))


def _edit(console: Console, registry: Registry, preset_id: str) -> None:
    def retry(problem: str) -> bool:
        console.print(f"[err]{escape(problem)}[/err]")
        return _confirm("Go back to the editor?")

    preset = edit_preset(registry, preset_id, retry)
    if preset is None:
        console.print("[muted]Nothing changed.[/muted]")
    else:
        report_saved(console, preset)


# -------------------------------------------------------------- actions


def add_dialogue(console: Console, registry: Registry) -> None:
    command = _ask_command(console)
    show_notes(console, command)
    name = _ask_name(registry, "Preset name:")
    purpose = ask(
        questionary.text("What it is for (may be empty):", style=QUESTION_STYLE)
    )
    if not command.container_known:
        command.container = ask(
            questionary.select(
                "File format:",
                choices=list(CONTAINERS),
                default=command.container,
                style=QUESTION_STYLE,
            )
        )
    report_saved(console, add_command(registry, name, command, purpose=purpose))


def copy_dialogue(console: Console, registry: Registry) -> None:
    original = _ask_preset(registry, "Copy which preset?")
    name = _ask_name(registry, "Name of the copy:", f"{original.name} (my)")
    copy = copy_preset(registry, original, name)
    console.print(f"[ok]Saved:[/ok] {escape(str(copy.source))}")
    if _confirm("Open it in the editor now?"):
        _edit(console, load_registry(), copy.id)


def edit_dialogue(console: Console, registry: Registry) -> None:
    choices: list = [
        Choice(f"{preset.name}{'' if preset.builtin else '  (yours)'}", preset.id)
        for preset in registry.presets
        if not preset.hidden
    ]
    choices += _broken_choices(registry)
    chosen = ask(
        questionary.select("Edit which preset?", choices=choices, style=QUESTION_STYLE)
    )
    if own_file(registry, chosen) is None:
        console.print(
            "[muted]This preset is built in. Your version will be used instead "
            "of it; delete yours to get the original back.[/muted]"
        )
    _edit(console, registry, chosen)


def delete_dialogue(console: Console, registry: Registry) -> None:
    choices = [
        Choice(preset.name, preset.id)
        for preset in registry.presets
        if not preset.builtin
    ] + _broken_choices(registry)
    if not choices:
        console.print(
            "[muted]You have no presets of your own; built-in ones cannot be "
            "deleted.[/muted]"
        )
        return
    chosen = ask(
        questionary.select(
            "Delete which preset?", choices=choices, style=QUESTION_STYLE
        )
    )
    path = own_file(registry, chosen)
    if path is not None and _confirm(f"Delete {path}?", default=False):
        delete_file(path)
        console.print("[ok]Deleted.[/ok]")


def show_dialogue(console: Console, registry: Registry) -> None:
    show_preset(console, _ask_preset(registry, "Show which preset?"))


def _broken_choices(registry: Registry) -> list:
    return [
        Choice(f"{error.source.name}  (broken)", error.source.stem)
        for error in registry.errors
        if own_file(registry, getattr(error.source, "stem", "")) == error.source
    ]


_ACTIONS = (
    ("Add from an ffmpeg or HandBrake command", add_dialogue),
    ("Copy a preset and change the copy", copy_dialogue),
    ("Edit", edit_dialogue),
    ("Delete", delete_dialogue),
    ("Show the command of a preset", show_dialogue),
)


def manage_presets(console: Console, leave: str = "Back") -> Registry:
    """The menu. Returns the registry with every change taken into account."""
    console.print(f"[muted]Your presets are in {user_presets_dir()}[/muted]")
    while True:
        registry = load_registry()
        show_errors(console, registry)
        try:
            action = ask(
                questionary.select(
                    "Manage presets:",
                    choices=[
                        *(Choice(title, handler) for title, handler in _ACTIONS),
                        Choice(leave, "leave"),
                    ],
                    style=QUESTION_STYLE,
                )
            )
        except Cancelled:
            return registry
        if action == "leave":
            return registry
        try:
            action(console, registry)
        except StoreError as error:
            console.print(f"[err]{escape(str(error))}[/err]")
        except (Cancelled, KeyboardInterrupt):  # back to the menu
            console.print("[muted]Cancelled.[/muted]")

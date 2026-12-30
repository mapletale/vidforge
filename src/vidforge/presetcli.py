"""`vidforge presets ...`: managing presets from the command line."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .constants import APP_NAME


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=f"{APP_NAME} presets",
        description="Manage encoding presets. Without a command, a menu opens.",
    )
    commands = parser.add_subparsers(dest="action", metavar="COMMAND")

    commands.add_parser("list", help="list every preset")

    add = commands.add_parser(
        "add",
        help="add a preset from an ffmpeg / HandBrakeCLI command or a .toml file",
        description="Example: vidforge presets add \"My preset\" "
        "--command 'ffmpeg -i in.mkv -c:v libx264 -crf 20 out.mp4'",
    )
    add.add_argument("name", nargs="?", help="name shown in the menu")
    what = add.add_mutually_exclusive_group(required=True)
    what.add_argument(
        "--command",
        metavar="TEXT",
        help="the command in single quotes, or - to read it from standard input",
    )
    what.add_argument("--file", metavar="PATH", help="a ready .toml preset")
    add.add_argument("--id", default="", help="id for -p (default: from the name)")
    add.add_argument("--purpose", default="", help="one line on what it is for")
    add.add_argument("--suffix", default="", help="added to file and folder names")
    add.add_argument("--container", help="mkv, mp4, ... (default: from the command)")
    add.add_argument("--no-test", action="store_true", help="skip the test encode")

    show = commands.add_parser("show", help="print the command of a preset")
    show.add_argument("id")

    copy = commands.add_parser("copy", help="copy a preset under a new name")
    copy.add_argument("id")
    copy.add_argument("name", help="name of the copy")
    copy.add_argument("--id", dest="new_id", default="", help="id of the copy")

    edit = commands.add_parser("edit", help="open a preset in $EDITOR")
    edit.add_argument("id")

    test = commands.add_parser("test", help="encode two generated seconds")
    test.add_argument("id")

    remove = commands.add_parser("delete", help="delete a preset of your own")
    remove.add_argument("id")
    remove.add_argument("-y", "--yes", action="store_true", help="do not ask")
    return parser


def main(argv: list[str]) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    from rich.console import Console
    from rich.markup import escape

    from .presets.importer import ImportFailed
    from .presets.registry import load_registry
    from .presets.store import StoreError
    from .ui.presetmenu import manage_presets, show_list
    from .ui.theme import VIDFORGE_THEME

    console = Console(theme=VIDFORGE_THEME, highlight=False)
    interactive = sys.stdin.isatty() and sys.stdout.isatty()

    if args.action is None and interactive:
        manage_presets(console, leave="Exit")
        return 0
    registry = load_registry()
    if args.action in (None, "list"):
        show_list(console, registry)
        return 0
    try:
        return _run(args, console, registry, interactive)
    except (ImportFailed, StoreError) as error:
        console.print(f"[err]{escape(str(error))}[/err]")
        return 1
    except KeyboardInterrupt:
        console.print("[muted]Cancelled.[/muted]")
        return 130


def _run(args, console, registry, interactive: bool) -> int:
    from rich.markup import escape

    from .presets.importer import parse_command
    from .presets.store import (
        StoreError,
        add_command,
        add_file,
        copy_preset,
        delete_file,
        edit_preset,
        own_file,
    )
    from .ui.presetmenu import report_saved, show_notes, show_preset
    from .utils import expand_user_path

    def confirm(question: str) -> bool:
        if not interactive:
            return False
        return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")

    if args.action == "add":
        if args.file:
            if args.name or args.id or args.purpose or args.suffix or args.container:
                raise StoreError("with --file the name and the rest are in the file")
            preset = add_file(registry, expand_user_path(args.file))
        else:
            if not args.name:
                raise StoreError("a name is required: vidforge presets add NAME ...")
            text = sys.stdin.read() if args.command == "-" else args.command
            command = parse_command(text)
            if args.container:
                command.container = args.container.lstrip(".").lower()
            show_notes(console, command)
            preset = add_command(
                registry, args.name, command,
                preset_id=args.id, purpose=args.purpose, suffix=args.suffix,
            )
        return 0 if report_saved(console, preset, test=not args.no_test) else 1

    preset = registry.get(args.id)
    own = own_file(registry, args.id)
    if preset is None and (own is None or args.action not in ("edit", "delete")):
        raise StoreError(f"no preset with id {args.id!r}, see: vidforge presets list")

    if args.action == "show":
        show_preset(console, preset)
    elif args.action == "copy":
        copy = copy_preset(registry, preset, args.name, preset_id=args.new_id)
        console.print(f"[ok]Saved:[/ok] {copy.id} [muted]({copy.source})[/muted]")
        console.print(f"[muted]Change it: vidforge presets edit {copy.id}[/muted]")
    elif args.action == "test":
        return _test(console, preset)
    elif args.action == "edit":
        def retry(problem: str) -> bool:
            console.print(f"[err]{escape(problem)}[/err]")
            return confirm("Go back to the editor?")

        edited = edit_preset(registry, args.id, retry)
        if edited is None:
            console.print("[muted]Nothing changed.[/muted]")
        else:
            return 0 if report_saved(console, edited) else 1
    elif args.action == "delete":
        return _delete(args, console, own, confirm, delete_file)
    return 0


def _test(console, preset) -> int:
    from rich.markup import escape

    from .presets.check import check_preset

    result = check_preset(preset)
    if result.ok:
        console.print("[ok]The preset works.[/ok]")
        return 0
    title = "Not tested:" if result.ok is None else "The test encode failed:"
    console.print(f"[err]{title}[/err] {escape(result.detail)}")
    return 1


def _delete(args, console, own: Path | None, confirm, delete_file) -> int:
    from .presets.store import StoreError

    if own is None:
        raise StoreError(f"{args.id} is built in and cannot be deleted")
    if not args.yes and not confirm(f"Delete {own}?"):
        console.print("[muted]Not deleted.[/muted] Without a terminal, use --yes.")
        return 1
    delete_file(own)
    console.print(f"[ok]Deleted:[/ok] {own}")
    return 0

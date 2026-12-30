"""Creating, copying, editing and deleting the user's own presets.

Everything is checked before it is written, and written through a temporary
file, so a preset that worked is never replaced by a broken one.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path

from .importer import CONTAINERS, ImportedCommand
from .model import Preset, PresetError
from .registry import Registry, ensure_user_dir, load_file, user_presets_dir

#: The user's own presets go to the top of the menu.
USER_ORDER = 1


class StoreError(Exception):
    """The change was refused; nothing has been written."""


def slugify(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "preset"


def _quote(text: str) -> str:
    # JSON escapes are a subset of the TOML ones, except for DEL.
    return json.dumps(text, ensure_ascii=False).replace("\x7f", "\\u007F")


def _format_args(args: list[str]) -> str:
    """One option with its value per line, so that the file is easy to edit."""
    lines: list[list[str]] = []
    for arg in args:
        is_option = arg.startswith("-") and not re.match(r"^-[\d.]", arg)
        if is_option or arg == "{output}" or not lines or len(lines[-1]) > 1:
            lines.append([arg])
        else:
            lines[-1].append(arg)
    return "\n".join(
        "  " + " ".join(f"{_quote(arg)}," for arg in line) for line in lines
    )


def render_toml(
    preset_id: str,
    name: str,
    suffix: str,
    command: ImportedCommand,
    purpose: str = "",
) -> str:
    return f"""\
# Every field is described in docs/PRESETS.md

id = {_quote(preset_id)}
name = {_quote(name)}
purpose = {_quote(purpose)}

engine = {_quote(command.engine.value)}
suffix = {_quote(suffix)}
container = {_quote(command.container)}
order = {USER_ORDER}

[[pass]]
label = "encoding"
args = [
{_format_args(command.args)}
]
"""


# ------------------------------------------------------------------ names


def _free_id(registry: Registry, name: str, explicit: str = "") -> str:
    if explicit:
        wanted = explicit.strip().lower()
        if registry.get(wanted) is not None:
            raise StoreError(f"id {wanted!r} is already taken")
        return wanted
    wanted = candidate = slugify(name)
    number = 2
    folder = user_presets_dir()
    while registry.get(candidate) or (folder / f"{candidate}.toml").exists():
        candidate = f"{wanted}-{number}"
        number += 1
    return candidate


def name_problem(registry: Registry, name: str) -> str:
    """Why this name cannot be used, or ''."""
    if not name.strip():
        return "a name is required"
    if any(p.name.lower() == name.strip().lower() for p in registry.presets):
        return f"there is already a preset named {name.strip()!r}"
    return ""


def _free_suffix(registry: Registry, preset_id: str) -> str:
    """Presets sharing a suffix would write to the same folder."""
    taken = {(p.suffix or p.id).upper() for p in registry.presets}
    wanted = candidate = preset_id.upper()
    number = 2
    while candidate in taken:
        candidate = f"{wanted}-{number}"
        number += 1
    return candidate


# ---------------------------------------------------------------- writing


def _parse_text(text: str, where: Path) -> Preset:
    """Parses preset text with exactly the code that loads the files."""
    with tempfile.TemporaryDirectory(prefix="vidforge-preset-") as folder:
        draft = Path(folder) / where.name
        draft.write_text(text, encoding="utf-8")
        try:
            return load_file(draft)
        except PresetError as error:
            raise StoreError(error.message) from None


def _write(path: Path, text: str) -> None:
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=".preset-")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def _save_new(preset_id: str, text: str) -> Preset:
    path = ensure_user_dir() / f"{preset_id}.toml"
    _parse_text(text, path)
    if path.exists():
        raise StoreError(f"{path} already exists")
    _write(path, text)
    return load_file(path)


def add_command(
    registry: Registry,
    name: str,
    command: ImportedCommand,
    *,
    preset_id: str = "",
    purpose: str = "",
    suffix: str = "",
) -> Preset:
    problem = name_problem(registry, name)
    if problem:
        raise StoreError(problem)
    if command.container not in CONTAINERS:
        raise StoreError(f"unknown container {command.container!r}")
    new_id = _free_id(registry, name, preset_id)
    text = render_toml(
        new_id,
        name.strip(),
        suffix.strip() or _free_suffix(registry, new_id),
        command,
        purpose.strip(),
    )
    return _save_new(new_id, text)


def add_file(registry: Registry, source: Path) -> Preset:
    """Takes a ready .toml, for example one from another computer."""
    try:
        text = source.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise StoreError(f"could not read {source}: {error}") from None
    preset = _parse_text(text, source)
    if registry.get(preset.id) is not None:
        raise StoreError(f"id {preset.id!r} is already taken, change it in the file")
    return _save_new(preset.id, text)


def copy_preset(
    registry: Registry, original: Preset, name: str, *, preset_id: str = ""
) -> Preset:
    problem = name_problem(registry, name)
    if problem:
        raise StoreError(problem)
    if original.source is None:
        raise StoreError(f"{original.id} has no file to copy")
    new_id = _free_id(registry, name, preset_id)
    changes = {
        "id": _quote(new_id),
        "name": _quote(name.strip()),
        "suffix": _quote(_free_suffix(registry, new_id)),
        "order": str(USER_ORDER),
        # The copy goes to "Your presets" and is always visible.
        "group": None,
        "hidden": None,
    }
    source = original.source.read_text(encoding="utf-8")
    copy = _save_new(new_id, _with_fields(source, changes))
    if copy.passes != original.passes:  # pragma: no cover - a safety net
        delete_preset(copy)
        raise StoreError("the copy came out different from the original")
    return copy


def _with_fields(text: str, changes: dict[str, str | None]) -> str:
    """Changes one-line top-level fields, leaving comments and the rest alone."""
    lines = text.splitlines()
    while lines and lines[0].startswith("#"):  # "generated, do not edit" and such
        lines.pop(0)
    table = next(
        (i for i, line in enumerate(lines) if line.startswith("[")), len(lines)
    )
    left = dict(changes)
    head: list[str] = []
    for line in lines[:table]:
        match = re.match(r"([a-z_]+)\s*=", line)
        if match and match.group(1) in left:
            value = left.pop(match.group(1))
            if value is not None:
                head.append(f"{match.group(1)} = {value}")
            continue
        head.append(line)
    missing = [f"{key} = {value}" for key, value in left.items() if value is not None]
    return "\n".join([*missing, *head, *lines[table:]]).strip("\n") + "\n"


# --------------------------------------------------------------- existing


def own_file(registry: Registry, preset_id: str) -> Path | None:
    """The user's file with this id, a broken one (by file name) included."""
    preset = registry.get(preset_id)
    if preset is not None:
        return None if preset.builtin else preset.source
    for error in registry.errors:
        if isinstance(error.source, Path) and error.source.stem == preset_id:
            return error.source
    return None


def delete_file(path: Path) -> None:
    if path.parent.resolve() != user_presets_dir().resolve():
        raise StoreError(f"{path} is outside your presets folder, delete it there")
    try:
        path.unlink()
    except OSError as error:
        raise StoreError(f"could not delete {path}: {error}") from None


def delete_preset(preset: Preset) -> None:
    if preset.builtin or preset.source is None:
        raise StoreError(f"{preset.id} is built in and cannot be deleted")
    delete_file(preset.source)


def find_editor() -> list[str]:
    for variable in ("VISUAL", "EDITOR"):
        command = shlex.split(os.environ.get(variable, ""))
        if command and shutil.which(command[0]):
            return command
    for name in ("nano", "vim", "vi"):
        if shutil.which(name):
            return [name]
    raise StoreError("no text editor found: set the EDITOR variable")


def edit_preset(
    registry: Registry,
    preset_id: str,
    retry: Callable[[str], bool],
) -> Preset | None:
    """Opens a preset in the editor. None means nothing was changed.

    A built-in preset is not touched: the edited version is saved among the
    user's presets and takes its place. retry(problem) is asked whether to go
    back to the editor when the text does not make a valid preset.
    """
    preset = registry.get(preset_id)
    own = own_file(registry, preset_id)
    source = own or (preset.source if preset else None)
    if source is None:
        raise StoreError(f"no preset with id {preset_id!r}")
    editor = find_editor()
    before = source.read_text(encoding="utf-8", errors="replace")

    with tempfile.TemporaryDirectory(prefix="vidforge-edit-") as folder:
        draft = Path(folder) / source.name
        draft.write_text(before, encoding="utf-8")
        while True:
            try:
                subprocess.run([*editor, str(draft)], check=True)
                text = draft.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError, subprocess.CalledProcessError) as e:
                raise StoreError(f"the editor failed: {e}") from None
            if text == before:
                return None
            try:
                edited = _parse_text(text, source)
                if edited.id != preset_id and registry.get(edited.id) is not None:
                    raise StoreError(f"id {edited.id!r} is already taken")
                break
            except StoreError as error:
                if not retry(str(error)):
                    raise StoreError(
                        f"{error}; the preset was left as it was"
                    ) from None
    if own is None:
        target = ensure_user_dir() / f"{edited.id}.toml"
        if target.exists():
            raise StoreError(f"{target} already exists")
    else:
        target = own
    _write(target, text)
    return load_file(target)

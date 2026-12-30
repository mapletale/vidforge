"""Turns a ready ffmpeg or HandBrakeCLI command line into preset arguments.

Codec options are kept exactly as typed. Only what belongs to the program is
replaced: the source, the result and the switches it adds itself.
"""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path

from .model import Engine

#: Containers a preset can write, and the ffmpeg -f / HandBrake --format names.
CONTAINERS = ("mkv", "mp4", "mov", "m4v", "ts", "flv", "webm", "avi")
_FORMATS = {
    "matroska": "mkv", "mp4": "mp4", "mov": "mov", "mpegts": "ts", "flv": "flv",
    "webm": "webm", "avi": "avi", "av_mkv": "mkv", "av_mp4": "mp4",
    "av_webm": "webm", "mkv": "mkv",
}
DEFAULT_CONTAINER = "mkv"

#: ffmpeg options without a value: the next word is not theirs.
_FFMPEG_FLAGS = frozenset({
    "-vn", "-an", "-sn", "-dn", "-shortest", "-copyts", "-start_at_zero", "-re",
    "-accurate_seek", "-noaccurate_seek", "-autorotate", "-noautorotate",
    "-bitexact", "-ignore_unknown", "-copy_unknown", "-xerror", "-y", "-n",
    "-hide_banner", "-nostdin", "-stdin", "-stats", "-nostats", "-report",
    "-benchmark", "-psnr", "-vstats",
})
#: Added by the program itself, or harmful in a batch run.
_FFMPEG_DROP = frozenset({
    "-y", "-n", "-hide_banner", "-nostdin", "-stdin", "-stats", "-nostats",
    "-report", "-vstats",
})
_FFMPEG_DROP_WITH_VALUE = frozenset({"-progress", "-loglevel", "-v"})
_CUTS = frozenset({"-ss", "-sseof", "-t", "-to", "-frames:v", "-vframes", "-fs"})
_SHELL_RE = re.compile(r"^(&&|\|\|?|;|&|do|done|\d?>>?.*|<.*)$")


class ImportFailed(ValueError):
    """The text is not a command that can become a preset."""


@dataclass(slots=True)
class ImportedCommand:
    engine: Engine
    args: list[str]
    container: str = DEFAULT_CONTAINER
    #: The command itself said which container to write.
    container_known: bool = False
    #: What was changed or needs attention, in plain words.
    notes: list[str] = field(default_factory=list)


def parse_command(text: str) -> ImportedCommand:
    tokens = _split(text)
    engine, tokens = _detect_engine(tokens)
    if engine is Engine.FFMPEG:
        return _import_ffmpeg(tokens)
    return _import_handbrake(tokens)


def _split(text: str) -> list[str]:
    # A command copied from a web page: line continuations, typographic quotes.
    text = re.sub(r"\\\r?\n", " ", text)
    text = text.translate(str.maketrans("“”„‘’", "\"\"\"''"))
    try:
        tokens = shlex.split(text)
    except ValueError as error:
        raise ImportFailed(f"could not read the command: {error}") from None
    if not tokens:
        raise ImportFailed("the command is empty")
    if any(_SHELL_RE.match(token) for token in tokens):
        raise ImportFailed(
            "one ffmpeg or HandBrakeCLI command is expected, without loops, "
            "pipes, && or redirections"
        )
    return tokens


def _detect_engine(tokens: list[str]) -> tuple[Engine, list[str]]:
    for index, token in enumerate(tokens):  # "nice -n 19 ffmpeg ..." is fine too
        name = Path(token).name.lower().removesuffix(".exe")
        if name in ("ffmpeg", "handbrakecli"):
            engine = Engine.FFMPEG if name == "ffmpeg" else Engine.HANDBRAKE
            rest = tokens[index + 1:]
            if not rest:
                raise ImportFailed("the command has no options")
            return engine, rest
        if token == "-i":
            break
    if not tokens[0].startswith("-"):
        raise ImportFailed(
            f"expected ffmpeg, HandBrakeCLI or their options, got {tokens[0]!r}"
        )
    # Bare options: only HandBrake has double dashes and -o.
    if any(token.startswith("--") or token == "-o" for token in tokens):
        return Engine.HANDBRAKE, tokens
    return Engine.FFMPEG, tokens


def _container_of(output: str) -> str:
    if "://" in output:
        return ""
    return Path(output).suffix.lstrip(".").lower()


def _check_container(name: str) -> str:
    if name not in CONTAINERS:
        raise ImportFailed(
            f"cannot write .{name} files; available: {', '.join(CONTAINERS)}"
        )
    return name


def _import_ffmpeg(tokens: list[str]) -> ImportedCommand:
    result = ImportedCommand(Engine.FFMPEG, [])
    args = result.args
    outputs: list[str] = []
    source: str | None = None
    # Output -f: the container of the preset replaces it.
    pending_format: tuple[int, str] | None = None

    index = 0
    while index < len(tokens):
        token = tokens[index]
        index += 1
        if not token.startswith("-") or token == "-":
            outputs.append(token)
            continue
        if token in _FFMPEG_FLAGS:
            if token == "-re":
                result.notes.append(
                    "-re dropped: it would slow encoding down to playback speed"
                )
            elif token not in _FFMPEG_DROP:
                args.append(token)
            continue
        if index >= len(tokens):
            raise ImportFailed(f"option {token} has no value")
        value = tokens[index]
        index += 1
        if token in _FFMPEG_DROP_WITH_VALUE:
            continue
        if token.split(":")[0] in ("-pass", "-passlogfile"):
            raise ImportFailed(
                "a two-pass command needs two [[pass]] sections, see "
                "docs/PRESETS.md#multiple-passes"
            )
        if token in _CUTS:
            result.notes.append(
                f"{token} {value} cuts the video: the result will not match the "
                "source duration and will be rejected"
            )
        if token == "-i":
            generated = pending_format is not None and pending_format[1] == "lavfi"
            pending_format = None
            if source is None and not generated:
                source, value = value, "{input}"
            elif value == source:
                value = "{input}"
            elif not generated:
                result.notes.append(f"extra input is used for every file: {value}")
        elif token == "-f":
            pending_format = (len(args), value)
        args += [token, value]

    # An unknown option without a value has swallowed the output name.
    if not outputs and args and _container_of(args[-1]) in CONTAINERS and (
        len(args) < 2 or args[-2] != "-i"
    ):
        outputs.append(args.pop())
    if len(outputs) > 1:
        raise ImportFailed(
            f"one output file is expected, got {len(outputs)}: "
            f"{', '.join(outputs)}; quote values that contain spaces"
        )
    if source is None:
        args[:0] = ["-i", "{input}"]
        if pending_format is not None:
            pending_format = (pending_format[0] + 2, pending_format[1])

    output = outputs[0] if outputs else ""
    extension = "" if output in ("-", "{output}") else _container_of(output)
    if pending_format is not None:
        position, name = pending_format
        extension = extension or _FORMATS.get(name, name)
        if name in _FORMATS:
            del args[position:position + 2]
    if "://" in output:
        result.notes.append("the stream address is dropped: the result is a file")
    if extension:
        result.container = _check_container(extension)
        result.container_known = True
    args.append("{output}")
    return result


def _import_handbrake(tokens: list[str]) -> ImportedCommand:
    result = ImportedCommand(Engine.HANDBRAKE, [])
    output = file_format = ""
    index = 0
    while index < len(tokens):
        name, equals, value = tokens[index].partition("=")
        index += 1
        if name in ("-i", "--input", "-o", "--output", "-f", "--format"):
            if not equals:
                if index >= len(tokens):
                    raise ImportFailed(f"option {name} has no value")
                value = tokens[index]
                index += 1
            if name in ("-o", "--output"):
                output = value
            elif name in ("-f", "--format"):
                file_format = value
            continue
        if name not in ("--json", "--start-at", "--stop-at"):
            result.args.append(tokens[index - 1])
            continue
        if name == "--json":
            continue
        raise ImportFailed(f"{name} cuts the video, a preset encodes whole files")

    extension = "" if output == "{output}" else _container_of(output)
    extension = extension or _FORMATS.get(file_format, file_format)
    if extension:
        result.container = _check_container(extension)
        result.container_known = True
    result.args = ["-i", "{input}", "-o", "{output}", *result.args]
    return result

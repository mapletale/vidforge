"""Encoding preset model.

A preset describes a command, not a set of checkboxes: different engines
(HandBrake, ffmpeg) and different numbers of passes do not reduce to a common
set of parameters, so the file holds an argument template.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

from ..picture import HdrPolicy
from ..sizing import SizeTarget
from ..tracks import SPLICE_PLACEHOLDERS, TRACK_PLACEHOLDERS, TrackPolicy

#: Placeholders allowed in preset arguments.
#: {audio}, {subtitles}, {inputs} and {maps} stand as a separate argument and
#: expand into several; {burn} is appended to the -vf chain. {inputs} adds
#: external subtitle files as extra ffmpeg inputs, so it goes right after
#: "-i {input}", before any output option.
#: {filters}, {deinterlace}, {tonemap} and {hdr_metadata} are empty for an ordinary
#: SDR progressive source, see picture.py. {video_kbps} needs a [size] table.
PLACEHOLDERS = frozenset(
    {"input", "output", "passlog", "workdir", "threads", "null",
     "audio", "subtitles", "inputs", "maps", "burn",
     "filters", "deinterlace", "tonemap", "hdr_metadata", "video_kbps"}
)

_PLACEHOLDER_RE = re.compile(r"\{([a-z_]+)\}")
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")


class Engine(str, Enum):
    HANDBRAKE = "handbrake"
    FFMPEG = "ffmpeg"

    @property
    def binary(self) -> str:
        return {
            Engine.HANDBRAKE: "HandBrakeCLI",
            Engine.FFMPEG: "ffmpeg",
        }[self]


class PresetError(Exception):
    """The preset could not be parsed."""

    def __init__(self, source: Path | str, message: str) -> None:
        super().__init__(f"{source}: {message}")
        self.source = source
        self.message = message


@dataclass(frozen=True, slots=True)
class PassSpec:
    """One encoding pass."""

    args: tuple[str, ...]
    label: str = ""
    #: The pass only collects statistics and writes nothing to the output.
    analysis: bool = False
    #: Relative cost of the pass, for an honest overall percentage.
    weight: float = 1.0


@dataclass(frozen=True, slots=True)
class Preset:
    id: str
    name: str
    engine: Engine
    passes: tuple[PassSpec, ...]
    description: str = ""
    #: Appended to the file name when originals are kept.
    suffix: str = ""
    container: str = "mp4"
    memory_per_job_mb: int = 1500
    #: How many cores one job can actually use. Small resolutions
    #: parallelise poorly: a 320x180 frame has only three CTU rows,
    #: so scale the number of jobs, not the threads inside a job.
    cpu_per_job: int = 4
    #: Menu section and one short line on what the preset is for.
    group: str = ""
    purpose: str = ""
    #: Available by id, but not offered in the wizard.
    hidden: bool = False
    #: What to do with an HDR source.
    hdr: HdrPolicy = HdrPolicy.SDR
    #: The file size is known in advance; the bitrate is computed per file.
    size: SizeTarget | None = None
    #: Menu order: lower comes first.
    order: int = 100
    source: Path | None = None
    builtin: bool = False
    #: Which tracks to take by default; flags and the wizard override this.
    tracks: TrackPolicy = field(default_factory=TrackPolicy)

    @property
    def supports_tracks(self) -> bool:
        """The template can take a track selection."""
        return any(
            arg in TRACK_PLACEHOLDERS
            for spec in self.passes
            for arg in spec.args
        )

    @property
    def copies_audio(self) -> bool:
        """An ffmpeg template that copies audio as is (-c:a copy)."""
        return any(
            first in ("-c:a", "-acodec") and second == "copy"
            for spec in self.passes
            for first, second in zip(spec.args, spec.args[1:], strict=False)
        )

    @property
    def fixed_tracks(self) -> tuple[int, int] | None:
        """At most how many audio and subtitle tracks a fixed command takes.

        None: it depends on the file, or on options not understood here.
        """
        if self.supports_tracks or self.engine is not Engine.FFMPEG:
            return None
        args = self.passes[-1].args
        maps = [
            value
            for option, value in zip(args, args[1:], strict=False)
            if option == "-map"
        ]
        if not maps:  # ffmpeg takes one track of each kind by itself
            return 1, 1
        if not all(re.fullmatch(r"\d+:[a-zA-Z]:\d+\??", value) for value in maps):
            return None
        kinds = [value.split(":")[1] for value in maps]
        return kinds.count("a"), kinds.count("s")

    @property
    def takes_inputs(self) -> bool:
        """The template has {inputs}: external subtitles can become tracks."""
        return any("{inputs}" in spec.args for spec in self.passes)

    @property
    def adapts_picture(self) -> bool:
        """The template can deinterlace and convert HDR when needed."""
        return any(
            name in arg
            for spec in self.passes
            for arg in spec.args
            for name in ("{filters}", "{deinterlace}", "{tonemap}")
        )

    @property
    def multipass(self) -> bool:
        return len(self.passes) > 1

    @property
    def title(self) -> str:
        marks = [self.engine.value]
        if self.multipass:
            marks.append(f"{len(self.passes)} passes")
        return f"{self.name}  [{', '.join(marks)}]"

    @property
    def total_weight(self) -> float:
        return sum(max(p.weight, 0.0) for p in self.passes) or 1.0

    def output_name(self, stem: str, with_suffix: bool) -> str:
        extension = self.container.lstrip(".")
        if with_suffix and self.suffix:
            return f"{stem}_{self.suffix}.{extension}"
        return f"{stem}.{extension}"


@dataclass(slots=True)
class Substitutions:
    """Placeholder values for one file."""

    input: Path
    output: Path
    passlog: Path
    workdir: Path
    threads: int
    null: str = field(default_factory=lambda: os.devnull)
    #: Expansions for {audio}, {subtitles}, {maps}: the key is the whole placeholder.
    splices: dict[str, list[str]] = field(default_factory=dict)
    #: Tail of the filter chain for {burn}, e.g. ",subtitles=...".
    burn: str = ""
    #: Values for {deinterlace}, {tonemap}, {hdr_metadata} and {video_kbps}.
    inline: dict[str, str] = field(default_factory=dict)

    def as_map(self) -> dict[str, str]:
        return {
            "input": str(self.input),
            "output": str(self.output),
            "passlog": str(self.passlog),
            "workdir": str(self.workdir),
            "threads": str(self.threads),
            "null": self.null,
            "burn": self.burn,
            "deinterlace": "",
            "tonemap": "",
            "hdr_metadata": "",
            **self.inline,
        }


def expand(args: tuple[str, ...], values: Substitutions) -> list[str]:
    """Substitutes values into the arguments.

    No shell: arguments are passed to the process as a list, so spaces,
    quotes and non-ASCII characters in paths need no escaping.
    """
    mapping = values.as_map()
    expanded: list[str] = []
    for arg in args:
        if arg in SPLICE_PLACEHOLDERS:
            # A standalone placeholder argument: a list takes its place
            # (possibly empty, in which case the argument simply disappears).
            expanded.extend(values.splices.get(arg, []))
            continue
        # A single pass over the string: a path that contains "{output}"
        # is not substituted a second time.
        expanded.append(
            _PLACEHOLDER_RE.sub(
                lambda m: mapping.get(m.group(1), m.group(0)), arg
            )
        )
    return expanded


def validate_args(args: tuple[str, ...], where: str) -> None:
    for arg in args:
        for splice in SPLICE_PLACEHOLDERS:
            if splice in arg and arg != splice:
                raise PresetError(
                    where, f"{splice} must be a separate argument"
                )
        for name in _PLACEHOLDER_RE.findall(arg):
            if name not in PLACEHOLDERS:
                allowed = ", ".join(sorted(PLACEHOLDERS))
                raise PresetError(
                    where, f"unknown placeholder {{{name}}}; available: {allowed}"
                )


def validate_preset(preset: Preset) -> None:
    where = preset.source or preset.id
    if not _ID_RE.match(preset.id):
        raise PresetError(
            where, "id may contain only lowercase latin letters, digits and .-_"
        )
    if not preset.passes:
        raise PresetError(where, "no passes defined")

    for index, spec in enumerate(preset.passes, start=1):
        validate_args(spec.args, f"{where} (pass {index})")
        if not spec.args:
            raise PresetError(where, f"pass {index}: empty argument list")
        has_output = any("{output}" in arg for arg in spec.args)
        if spec.analysis and has_output:
            raise PresetError(
                where,
                f"pass {index} is marked as analysis but writes to {{output}}",
            )
        if not spec.analysis and not has_output:
            raise PresetError(
                where,
                f"pass {index} is not analysis but has no {{output}}: "
                "nowhere to write the result",
            )

    uses_bitrate = any(
        "{video_kbps}" in arg for spec in preset.passes for arg in spec.args
    )
    if uses_bitrate != (preset.size is not None):
        raise PresetError(where, "{video_kbps} and a [size] table go together")
    if (
        preset.size is not None
        and preset.engine is Engine.FFMPEG
        and not preset.size.audio_kbps
    ):
        raise PresetError(where, "size: ffmpeg presets need audio_kbps")
    if preset.size is not None and not preset.supports_tracks:
        raise PresetError(where, "a [size] table needs {audio} or {maps}")

    if preset.passes[-1].analysis:
        raise PresetError(where, "the last pass cannot be analysis")
    if not any("{input}" in arg for spec in preset.passes for arg in spec.args):
        raise PresetError(where, "{input} is not used anywhere")

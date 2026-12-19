"""Модель пресета кодирования.

Пресет — это описание команды, а не набор галочек: разные движки
(HandBrake, ffmpeg) и разное число проходов не сводятся к общему
набору параметров, поэтому в файле лежит шаблон аргументов.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

from ..tracks import SPLICE_PLACEHOLDERS, TrackPolicy

#: Подстановки, разрешённые в аргументах пресета.
#: {audio}, {subtitles} и {maps} стоят отдельным аргументом и
#: разворачиваются в несколько; {burn} дописывается в цепочку -vf.
PLACEHOLDERS = frozenset(
    {"input", "output", "passlog", "workdir", "threads", "null",
     "audio", "subtitles", "maps", "burn"}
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
    """Пресет не удалось разобрать."""

    def __init__(self, source: Path | str, message: str) -> None:
        super().__init__(f"{source}: {message}")
        self.source = source
        self.message = message


@dataclass(frozen=True, slots=True)
class PassSpec:
    """Один проход кодирования."""

    args: tuple[str, ...]
    label: str = ""
    #: Проход только собирает статистику и ничего не пишет в результат.
    analysis: bool = False
    #: Относительная стоимость прохода — для честного общего процента.
    weight: float = 1.0


@dataclass(frozen=True, slots=True)
class Preset:
    id: str
    name: str
    engine: Engine
    passes: tuple[PassSpec, ...]
    description: str = ""
    #: Добавляется к имени файла в режиме без замены.
    suffix: str = ""
    container: str = "mp4"
    memory_per_job_mb: int = 1500
    #: Сколько ядер одна задача реально способна занять. Мелкое разрешение
    #: распараллеливается плохо: у кадра 320x180 всего три строки CTU,
    #: поэтому наращивать надо число задач, а не потоки внутри задачи.
    cpu_per_job: int = 4
    #: Порядок в меню: меньше — выше.
    order: int = 100
    source: Path | None = None
    builtin: bool = False
    #: Какие дорожки брать по умолчанию; флаги и мастер это перекрывают.
    tracks: TrackPolicy = field(default_factory=TrackPolicy)

    @property
    def supports_tracks(self) -> bool:
        """Шаблон умеет принимать выбор дорожек."""
        return any(
            arg in SPLICE_PLACEHOLDERS
            for spec in self.passes
            for arg in spec.args
        )

    @property
    def multipass(self) -> bool:
        return len(self.passes) > 1

    @property
    def title(self) -> str:
        marks = [self.engine.value]
        if self.multipass:
            marks.append(f"{len(self.passes)} прохода")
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
    """Значения подстановок для одного файла."""

    input: Path
    output: Path
    passlog: Path
    workdir: Path
    threads: int
    null: str = field(default_factory=lambda: os.devnull)
    #: Развороты для {audio}, {subtitles}, {maps}: ключ — плейсхолдер целиком.
    splices: dict[str, list[str]] = field(default_factory=dict)
    #: Хвост цепочки фильтров для {burn}, например ",subtitles=...".
    burn: str = ""

    def as_map(self) -> dict[str, str]:
        return {
            "input": str(self.input),
            "output": str(self.output),
            "passlog": str(self.passlog),
            "workdir": str(self.workdir),
            "threads": str(self.threads),
            "null": self.null,
            "burn": self.burn,
        }


def expand(args: tuple[str, ...], values: Substitutions) -> list[str]:
    """Подставляет значения в аргументы.

    Никакого шелла: аргументы уходят в процесс списком, поэтому пробелы,
    кавычки и кириллица в путях не требуют экранирования.
    """
    mapping = values.as_map()
    expanded: list[str] = []
    for arg in args:
        if arg in SPLICE_PLACEHOLDERS:
            # Отдельный аргумент-плейсхолдер: на его место встаёт список
            # (возможно, пустой — тогда аргумент просто исчезает).
            expanded.extend(values.splices.get(arg, []))
            continue
        # Один проход по строке: путь, в имени которого есть «{output}»,
        # не подменится повторно.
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
                    where, f"{splice} должен стоять отдельным аргументом"
                )
        for name in _PLACEHOLDER_RE.findall(arg):
            if name not in PLACEHOLDERS:
                allowed = ", ".join(sorted(PLACEHOLDERS))
                raise PresetError(
                    where, f"неизвестная подстановка {{{name}}}; доступны: {allowed}"
                )


def validate_preset(preset: Preset) -> None:
    where = preset.source or preset.id
    if not _ID_RE.match(preset.id):
        raise PresetError(
            where, "id может содержать только латиницу в нижнем регистре, цифры, .-_"
        )
    if not preset.passes:
        raise PresetError(where, "не задано ни одного прохода")

    for index, spec in enumerate(preset.passes, start=1):
        validate_args(spec.args, f"{where} (проход {index})")
        if not spec.args:
            raise PresetError(where, f"проход {index}: пустой список аргументов")
        has_output = any("{output}" in arg for arg in spec.args)
        if spec.analysis and has_output:
            raise PresetError(
                where,
                f"проход {index} помечен как analysis, но пишет в {{output}}",
            )
        if not spec.analysis and not has_output:
            raise PresetError(
                where,
                f"проход {index} не analysis, но не содержит {{output}} — "
                "результат некуда записать",
            )

    if preset.passes[-1].analysis:
        raise PresetError(where, "последний проход не может быть analysis")
    if not any("{input}" in arg for spec in preset.passes for arg in spec.args):
        raise PresetError(where, "нигде не используется {input}")

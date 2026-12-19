"""Проверка внешних утилит и python-зависимостей."""

from __future__ import annotations

import shutil
from dataclasses import dataclass

#: Подсказки по установке кодировщиков. Нужен тот, чей пресет выбран.
ENGINE_HINTS: dict[str, str] = {
    "HandBrakeCLI": (
        "Debian/Ubuntu: sudo apt install handbrake-cli · Fedora: sudo dnf "
        "install HandBrake-cli · macOS: brew install handbrake"
    ),
    "ffmpeg": "sudo apt install ffmpeg (Fedora: dnf, macOS: brew install ffmpeg)",
}

OPTIONAL_BINARIES: tuple[tuple[str, str, str], ...] = (
    (
        "ffprobe",
        "sudo apt install ffmpeg (Fedora: dnf, macOS: brew install ffmpeg)",
        "без него результат проверяется только по размеру файла, "
        "а не по длительности",
    ),
)


@dataclass(frozen=True, slots=True)
class DependencyReport:
    missing_required: list[str]
    missing_optional: list[str]
    hints: dict[str, str]

    @property
    def ok(self) -> bool:
        return not self.missing_required

    @property
    def has_ffprobe(self) -> bool:
        return "ffprobe" not in self.missing_optional


def check_dependencies(required: tuple[str, ...] = ()) -> DependencyReport:
    """required — бинарники движка выбранного пресета."""
    missing_required: list[str] = []
    missing_optional: list[str] = []
    hints: dict[str, str] = {}

    for name in required:
        if shutil.which(name) is None:
            missing_required.append(name)
            hints[name] = ENGINE_HINTS.get(name, "")

    for name, hint, why in OPTIONAL_BINARIES:
        if shutil.which(name) is None:
            missing_optional.append(name)
            hints[name] = f"{hint} — {why}"

    return DependencyReport(missing_required, missing_optional, hints)

"""Checks for external tools and Python dependencies."""

from __future__ import annotations

import shutil
from dataclasses import dataclass

#: Install hints for encoders. The one the chosen preset uses is required.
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
        "without it the result is checked only by file size, "
        "not by duration",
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
    """required: binaries of the chosen preset's engine."""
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

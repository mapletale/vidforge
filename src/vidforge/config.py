"""Run settings model.

The encoding method is defined entirely by the preset: there are no
overlapping device, codec and speed switches at runtime. Everything that
affects picture and sound lives in one preset file.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

from .limits import WorkLimit
from .presets.model import Preset
from .tracks import TrackPolicy


class SaveMode(str, Enum):
    SEPARATE = "separate"
    REPLACE = "replace"

    @property
    def title(self) -> str:
        return {
            SaveMode.SEPARATE: "to a separate folder (originals kept)",
            SaveMode.REPLACE: "REPLACING ORIGINALS",
        }[self]


@dataclass(frozen=True, slots=True)
class EncodeConfig:
    """What the user chose plus the computed parallelism."""

    input_dir: Path
    preset: Preset
    save_mode: SaveMode
    jobs: int
    threads_per_job: int
    limit: WorkLimit = field(default_factory=WorkLimit)
    nice: int = 0
    idle_io: bool = False
    #: In replace mode, replace even when the result is not smaller.
    allow_larger: bool = False
    #: None means: take the track policy from the preset.
    track_policy: TrackPolicy | None = None

    @property
    def tracks(self) -> TrackPolicy:
        return self.track_policy or self.preset.tracks

    @property
    def replace(self) -> bool:
        return self.save_mode is SaveMode.REPLACE

    @property
    def profile_name(self) -> str:
        return self.preset.name

    @property
    def output_dir(self) -> Path:
        """Root folder for the results."""
        if self.replace:
            return self.input_dir
        tag = self.preset.suffix or self.preset.id
        return self.input_dir.parent / f"{self.input_dir.name}_{tag}"

    def target_name(self, source: Path) -> str:
        """Output file name for a given source."""
        return self.preset.output_name(source.stem, with_suffix=not self.replace)

    @property
    def profile_id(self) -> str:
        """Profile fingerprint, stored in the journal."""
        return f"preset:{self.preset.id}"

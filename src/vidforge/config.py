"""Модель настроек запуска.

Способ кодирования задаётся пресетом целиком: никаких пересекающихся
переключателей устройства, кодека и скорости в рантайме нет. Всё, что
влияет на картинку и звук, лежит в одном файле пресета.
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
            SaveMode.SEPARATE: "в отдельную папку (оригиналы целы)",
            SaveMode.REPLACE: "С ЗАМЕНОЙ ОРИГИНАЛОВ",
        }[self]


@dataclass(frozen=True, slots=True)
class EncodeConfig:
    """Что выбрал пользователь плюс вычисленный параллелизм."""

    input_dir: Path
    preset: Preset
    save_mode: SaveMode
    jobs: int
    threads_per_job: int
    limit: WorkLimit = field(default_factory=WorkLimit)
    nice: int = 0
    idle_io: bool = False
    #: None — взять политику дорожек из пресета.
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
        """Корень, куда складываем результат."""
        if self.replace:
            return self.input_dir
        tag = self.preset.suffix or self.preset.id
        return self.input_dir.parent / f"{self.input_dir.name}_{tag}"

    def target_name(self, source: Path) -> str:
        """Имя выходного файла для конкретного исходника."""
        return self.preset.output_name(source.stem, with_suffix=not self.replace)

    @property
    def profile_id(self) -> str:
        """Отпечаток профиля, попадает в журнал."""
        return f"preset:{self.preset.id}"

"""Ready-made limit options for night mode.

The logic lives outside the wizard so it can be tested
separately from the interactive questions.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import time, timedelta

from .limits import WorkLimit


@dataclass(frozen=True, slots=True)
class LimitOption:
    key: str
    label: str
    hint: str
    limit: WorkLimit | None  # None means: go to manual setup

    @property
    def manual(self) -> bool:
        return self.limit is None


#: The order defines the menu. Values are chosen for typical scenarios:
#: "overnight", "try a little", "free the machine by morning".
LIMIT_OPTIONS: tuple[LimitOption, ...] = (
    LimitOption(
        "all",
        "Everything - process the whole folder",
        "no limits",
        WorkLimit(),
    ),
    LimitOption(
        "until-7",
        "Until 07:00 - free the machine by morning",
        "no new files start after seven",
        WorkLimit(until=time(7, 0)),
    ),
    LimitOption(
        "hours-8",
        "8 hours - overnight, whenever you start",
        "counted from the start of the run",
        WorkLimit(duration=timedelta(hours=8)),
    ),
    LimitOption(
        "batches-2",
        "2 waves - a short run",
        "wave = as many files as there are parallel jobs",
        WorkLimit(batches=2),
    ),
    LimitOption(
        "files-5",
        "5 files - try on a small batch",
        "handy for evaluating a preset",
        WorkLimit(files=5),
    ),
    LimitOption(
        "manual",
        "Configure manually...",
        "any combination of limits",
        None,
    ),
)


def option_by_key(key: str) -> LimitOption:
    for option in LIMIT_OPTIONS:
        if option.key == key:
            return option
    raise KeyError(key)


def compose_limit(
    kinds: list[str],
    batches: int | None = None,
    files: int | None = None,
    until: time | None = None,
    duration: timedelta | None = None,
) -> WorkLimit:
    """Builds a WorkLimit from the limit kinds the user ticked."""
    return WorkLimit(
        batches=batches if "batches" in kinds else None,
        files=files if "files" in kinds else None,
        until=until if "until" in kinds else None,
        duration=duration if "duration" in kinds else None,
    )

"""Готовые варианты ограничений для ночного режима.

Логика вынесена из мастера, чтобы её можно было проверить тестами
отдельно от интерактивных вопросов.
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
    limit: WorkLimit | None  # None — перейти к ручной настройке

    @property
    def manual(self) -> bool:
        return self.limit is None


#: Порядок задаёт вид меню. Значения подобраны под типовые сценарии:
#: «на ночь», «попробовать немного», «освободить машину к утру».
LIMIT_OPTIONS: tuple[LimitOption, ...] = (
    LimitOption(
        "all",
        "Всё сразу — обработать всю папку",
        "без ограничений",
        WorkLimit(),
    ),
    LimitOption(
        "until-7",
        "До 07:00 — освободить машину к утру",
        "не начинать новые файлы после семи",
        WorkLimit(until=time(7, 0)),
    ),
    LimitOption(
        "hours-8",
        "8 часов — на ночь, во сколько бы ни начали",
        "отсчёт от момента запуска",
        WorkLimit(duration=timedelta(hours=8)),
    ),
    LimitOption(
        "batches-2",
        "2 волны — короткий прогон",
        "волна = столько файлов, сколько задач идёт параллельно",
        WorkLimit(batches=2),
    ),
    LimitOption(
        "files-5",
        "5 файлов — попробовать на небольшом куске",
        "удобно, чтобы оценить профиль",
        WorkLimit(files=5),
    ),
    LimitOption(
        "manual",
        "Настроить вручную…",
        "любое сочетание ограничений",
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
    """Собирает WorkLimit из отмеченных пользователем видов ограничений."""
    return WorkLimit(
        batches=batches if "batches" in kinds else None,
        files=files if "files" in kinds else None,
        until=until if "until" in kinds else None,
        duration=duration if "duration" in kinds else None,
    )

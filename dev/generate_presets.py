#!/usr/bin/env python3
"""Порождает HandBrake-пресеты из рецептов (dev/recipes.py).

Файлы в vidforge/presets/builtin/ не пишутся руками: они выводятся из
единственного источника правды — функции build_command(), перенесённой
из bash-скрипта. Тест test_presets_match_build_command сверяет, что
файлы на диске всё ещё соответствуют коду.

Запуск:  python3 dev/generate_presets.py
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

from dev.recipes import (  # noqa: E402
    Codec,
    Content,
    Device,
    Speed,
    SubtitleMode,
    build_command,
)

BUILTIN = ROOT / "src" / "vidforge" / "presets" / "builtin"


@dataclass(frozen=True)
class Recipe:
    id: str
    name: str
    description: str
    suffix: str
    order: int
    device: Device
    content: Content
    codec: Codec
    speed: Speed
    subtitles: SubtitleMode
    #: Сколько ядер одна задача реально утилизирует. 720p и 1080p
    #: распараллеливаются нормально, поэтому четыре.
    cpu_per_job: int = 4


RECIPES: tuple[Recipe, ...] = (
    # ---- Fire HD 8: проверенный профиль ---------------------------
    Recipe(
        "firehd8-anim-h265",
        "Fire HD 8 · анимация · H.265",
        "720p, тюнинг под анимацию, стерео AAC 160 кбит/с с компрессией "
        "динамического диапазона для разборчивых диалогов. Субтитры "
        "переносятся дорожками. Меньше файл, но старые планшеты могут "
        "подтормаживать.",
        "FireHD8_Anim_H265", 100,
        Device.FIREHD8, Content.ANIM, Codec.H265, Speed.MEDIUM, SubtitleMode.SOFT,
    ),
    Recipe(
        "firehd8-anim-h264",
        "Fire HD 8 · анимация · H.264",
        "То же, что и вариант с H.265, но кодек совместим со всем. "
        "Файлы примерно в полтора раза крупнее, воспроизведение гладкое.",
        "FireHD8_Anim_H264", 101,
        Device.FIREHD8, Content.ANIM, Codec.H264, Speed.MEDIUM, SubtitleMode.SOFT,
    ),
    Recipe(
        "firehd8-film-h265",
        "Fire HD 8 · кино · H.265",
        "720p для фильмов и сериалов, стерео AAC 160 кбит/с с компрессией "
        "динамического диапазона. Субтитры дорожками.",
        "FireHD8_Film_H265", 102,
        Device.FIREHD8, Content.FILM, Codec.H265, Speed.MEDIUM, SubtitleMode.SOFT,
    ),
    Recipe(
        "firehd8-film-h264",
        "Fire HD 8 · кино · H.264",
        "720p для фильмов, максимум совместимости с плеерами планшета.",
        "FireHD8_Film_H264", 103,
        Device.FIREHD8, Content.FILM, Codec.H264, Speed.MEDIUM, SubtitleMode.SOFT,
    ),
    Recipe(
        "firehd8-film-h265-burn",
        "Fire HD 8 · кино · H.265 · прожиг субтитров",
        "То же, что firehd8-film-h265, но одна полная дорожка субтитров "
        "впечатывается в картинку: внешний .srt/.ass рядом с фильмом или "
        "встроенная на языке из --sub-lang. Нужно для PGS, которые в MP4 "
        "дорожкой не кладутся. Выключить их потом будет нельзя.",
        "FireHD8_Film_H265_Sub", 104,
        Device.FIREHD8, Content.FILM, Codec.H265, Speed.MEDIUM, SubtitleMode.BURN,
    ),
    Recipe(
        "firehd8-anim-h265-slow",
        "Fire HD 8 · анимация · H.265 · медленно",
        "Как firehd8-anim-h265, но пресет кодировщика slow: файл меньше "
        "процентов на десять, кодирование заметно дольше. Для ночных "
        "прогонов.",
        "FireHD8_Anim_H265_Slow", 105,
        Device.FIREHD8, Content.ANIM, Codec.H265, Speed.SLOW, SubtitleMode.SOFT,
    ),
    # ---- ТВ и универсальный просмотр -------------------------------
    Recipe(
        "tv-film-h264",
        "ТВ 1080p · кино · H.264",
        "1080p, звук копируется как есть (многоканальный остаётся "
        "многоканальным), субтитры дорожками. Максимум совместимости с "
        "телевизорами и приставками.",
        "TV_Film_H264", 200,
        Device.TV, Content.FILM, Codec.H264, Speed.MEDIUM, SubtitleMode.SOFT,
    ),
    Recipe(
        "tv-film-h265",
        "ТВ 1080p · кино · H.265",
        "1080p с копированием звука. Файлы меньше, но нужен телевизор с "
        "поддержкой HEVC — почти все после 2016 года.",
        "TV_Film_H265", 201,
        Device.TV, Content.FILM, Codec.H265, Speed.MEDIUM, SubtitleMode.SOFT,
    ),
    Recipe(
        "tv-anim-h265",
        "ТВ 1080p · анимация · H.265",
        "1080p с тюнингом под анимацию и копированием звука. Плоские "
        "заливки и чёткие контуры сохраняются лучше.",
        "TV_Anim_H265", 202,
        Device.TV, Content.ANIM, Codec.H265, Speed.MEDIUM, SubtitleMode.SOFT,
    ),
    Recipe(
        "tv-film-h264-burn",
        "ТВ 1080p · кино · H.264 · прожиг субтитров",
        "1080p с впечатанной полной дорожкой субтитров (внешний файл или "
        "встроенная на языке из --sub-lang). Для рипов с PGS, когда нужен "
        "именно MP4.",
        "TV_Film_H264_Sub", 203,
        Device.TV, Content.FILM, Codec.H264, Speed.MEDIUM, SubtitleMode.BURN,
    ),
    Recipe(
        "tv-film-h265-nosub",
        "ТВ 1080p · кино · H.265 · без субтитров",
        "1080p с копированием звука, субтитры не переносятся вовсе.",
        "TV_Film_H265_NoSub", 204,
        Device.TV, Content.FILM, Codec.H265, Speed.MEDIUM, SubtitleMode.NONE,
    ),
)

HEADER = """\
# СГЕНЕРИРОВАНО dev/generate_presets.py — не редактируйте здесь.
# Параметры кодека перенесены из bash-версии дословно и покрыты тестами.
# Чтобы изменить рецепт под себя, скопируйте файл в
# ~/.config/vidforge/presets/ — версия оттуда перекроет эту.
"""


def toml_string(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def wrap(text: str, width: int = 74) -> list[str]:
    words, lines, current = text.split(), [], ""
    for word in words:
        if current and len(current) + 1 + len(word) > width:
            lines.append(current)
            current = word
        else:
            current = f"{current} {word}".strip()
    if current:
        lines.append(current)
    return lines


def group_args(args: list[str]) -> list[list[str]]:
    """Раскладывает по строкам парами «флаг — значение», чтобы читалось."""
    grouped: list[list[str]] = []
    index = 0
    while index < len(args):
        current = args[index]
        following = args[index + 1] if index + 1 < len(args) else None
        pairs = (
            current.startswith("-")
            and following is not None
            and not following.startswith("-")
        )
        if pairs:
            grouped.append([current, following])
            index += 2
        else:
            grouped.append([current])
            index += 1
    return grouped


def render(recipe: Recipe) -> str:
    args = build_command(
        recipe.device,
        recipe.content,
        recipe.codec,
        recipe.speed,
    )
    # Имя бинарника подставляет движок, в файле его быть не должно.
    assert args[0] == "HandBrakeCLI"
    args = args[1:]

    lines = [HEADER]
    lines.append(f"id = {toml_string(recipe.id)}")
    lines.append(f"name = {toml_string(recipe.name)}")
    lines.append('description = """\\')
    body = wrap(recipe.description)
    # Обратный слэш в конце строки TOML съедает перевод строки И все
    # пробелы в начале следующей — без пробела перед ним слова слипнутся.
    for index, line in enumerate(body):
        lines.append(line + (" \\" if index < len(body) - 1 else '"""'))
    lines.append("")
    lines.append('engine = "handbrake"')
    lines.append(f"suffix = {toml_string(recipe.suffix)}")
    lines.append('container = "mp4"')
    lines.append(f"memory_per_job_mb = {recipe.device.memory_per_job_mb}")
    lines.append(f"cpu_per_job = {recipe.cpu_per_job}")
    lines.append(f"order = {recipe.order}")
    lines.append("")
    lines.append("# Дорожки: режим субтитров и языки по умолчанию.")
    lines.append("# Флаги --subs, --audio-lang, --sub-lang перекрывают эти значения.")
    lines.append(f"subtitles = {toml_string(recipe.subtitles.value)}")
    lines.append("audio_languages = []")
    lines.append("subtitle_languages = []")
    if recipe.subtitles is SubtitleMode.BURN:
        lines.append("# Оформление прожига текстовых субтитров (SRT/ASS).")
        lines.append('# Графические PGS/VobSub прожигаются как есть.')
        lines.append(
            'subtitle_style = { color = "yellow", font = "", size = "medium" }'
        )
    lines.append("")
    lines.append("[[pass]]")
    lines.append('label = "кодирование"')
    lines.append("args = [")
    for chunk in group_args(args):
        lines.append("  " + ", ".join(toml_string(a) for a in chunk) + ",")
    lines.append("]")
    return "\n".join(lines) + "\n"


def main() -> int:
    BUILTIN.mkdir(parents=True, exist_ok=True)
    written = []
    for recipe in RECIPES:
        path = BUILTIN / f"{recipe.id}.toml"
        path.write_text(render(recipe), encoding="utf-8")
        written.append(path.name)
    print(f"Записано пресетов: {len(written)}")
    for name in written:
        print(f"  {name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

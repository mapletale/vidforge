"""Мастер выбора дорожек по настоящим файлам.

Берёт одну-две серии из папки, показывает их звук и субтитры (язык,
формат, текстовые они или графические) и даёт выбрать из списка.
Выбор запоминается образцом (`TrackPick`), и в остальных файлах
ищется такая же дорожка.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import questionary
from questionary import Choice
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from ..discovery import find_videos
from ..presets.model import Preset
from ..probe import Prober
from ..tracks import (
    ExternalSubtitle,
    SourceTracks,
    Stream,
    SubtitleMode,
    SubtitleStyle,
    TrackPick,
    TrackPolicy,
    find_external_subtitles,
    parse_color,
)

#: Шрифты, которые стоит показать первыми, если они установлены.
_PREFERRED_FONTS = (
    "DejaVu Sans", "Liberation Sans", "Arial", "Noto Sans", "Roboto",
    "Open Sans", "PT Sans", "Ubuntu", "Verdana", "FreeSans",
)
_SAMPLE_FILES = 2


def installed_fonts() -> list[str]:
    """Семейства шрифтов из fontconfig: сначала привычные, потом остальные."""
    if shutil.which("fc-list") is None:
        return []
    try:
        proc = subprocess.run(
            ["fc-list", ":", "family"], capture_output=True, text=True, timeout=20
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    families = {
        line.split(",")[0].strip()
        for line in proc.stdout.splitlines()
        if line.strip()
    }
    preferred = [name for name in _PREFERRED_FONTS if name in families]
    rest = sorted(families - set(preferred), key=str.lower)
    return preferred + rest


def _signature(tracks: SourceTracks) -> tuple:
    return (
        tuple((s.language, s.codec) for s in tracks.audio),
        tuple((s.language, s.codec, s.looks_forced) for s in tracks.subtitles),
    )


def show_tracks(
    console: Console,
    video: Path,
    tracks: SourceTracks,
    external: list[ExternalSubtitle],
) -> None:
    table = Table(
        title=f"Дорожки в «{escape(video.name)}»",
        border_style="panel.border",
        title_justify="left",
    )
    table.add_column("№", justify="right", style="key")
    table.add_column("тип")
    table.add_column("язык", style="value")
    table.add_column("формат")
    table.add_column("вид")
    table.add_column("название", overflow="fold")
    for stream in tracks.audio:
        flags = " [комментарий]" if stream.commentary else ""
        table.add_row(
            str(stream.handbrake_number), "звук", stream.language,
            f"{stream.codec} {stream.channels}ch",
            "по умолчанию" if stream.default else "",
            escape(stream.title) + flags,
        )
    for stream in tracks.subtitles:
        kind = (
            "[warn]графика[/warn]" if stream.is_bitmap else "[ok]текст[/ok]"
        )
        if stream.looks_forced:
            kind += " · forced"
        table.add_row(
            str(stream.handbrake_number), "субтитры", stream.language,
            stream.codec, kind, escape(stream.title),
        )
    for item in external:
        table.add_row(
            "—", "файл", item.language, item.path.suffix.lstrip(".").lower(),
            "[ok]текст[/ok]" + (" · forced" if item.forced else ""),
            escape(item.path.name),
        )
    console.print(table)
    if any(s.is_bitmap for s in tracks.subtitles):
        console.print(
            "[muted]Графические субтитры (PGS/VobSub) — это картинки: их можно "
            "прожечь как есть, но перекрасить или сменить шрифт нельзя.[/muted]"
        )


def _is_graphic(item: Stream | ExternalSubtitle) -> bool:
    return isinstance(item, Stream) and item.is_bitmap


def _sub_label(item: Stream | ExternalSubtitle) -> str:
    if isinstance(item, ExternalSubtitle):
        return f"файл {item.describe()}"
    return f"#{item.handbrake_number} {item.describe()}"


def ask_style(ask, style_q) -> SubtitleStyle | None:
    """Цвет, шрифт и размер прожига. None — оставить как в субтитрах."""
    colour = ask(
        questionary.select(
            "Цвет прожигаемых субтитров:",
            choices=[
                Choice("Жёлтый", "FFFF00"),
                Choice("Белый", "FFFFFF"),
                Choice("Голубой", "00FFFF"),
                Choice("Свой (#RRGGBB)", "custom"),
                Choice("Как в самих субтитрах", None),
            ],
            style=style_q,
        )
    )
    if colour is None:
        return None
    if colour == "custom":
        def valid(text: str) -> bool | str:
            try:
                parse_color(text)
            except ValueError as error:
                return str(error)
            return True

        colour = parse_color(
            ask(questionary.text("Цвет, например #FFD000:", validate=valid,
                                 style=style_q))
        )

    fonts = installed_fonts()
    font_choices = [Choice("Не менять (шрифт из субтитров)", "")]
    font_choices += [Choice(name, name) for name in fonts[:30]]
    font_choices.append(Choice("Другой — ввести название", "custom"))
    font = ask(
        questionary.select(
            "Шрифт:", choices=font_choices, style=style_q
        )
    )
    if font == "custom":
        font = ask(questionary.text("Название шрифта:", style=style_q)).strip()

    size = ask(
        questionary.select(
            "Размер:",
            choices=[
                Choice("Мелкий", 40), Choice("Средний", 48), Choice("Крупный", 60),
            ],
            default=48,
            style=style_q,
        )
    )
    return SubtitleStyle(color=colour, font=font, size=size)


def ask_tracks_from_files(
    console: Console, preset: Preset, input_dir: Path, ask, style_q
) -> TrackPolicy | None:
    """None — посмотреть файлы не удалось, нужен выбор по языкам."""
    prober = Prober()
    if not prober.available:
        console.print("[warn]Нет ffprobe — дорожки выберем по языкам.[/warn]")
        return None
    samples = []
    for video in find_videos(input_dir)[:_SAMPLE_FILES]:
        tracks = prober.tracks(video)
        if tracks is not None:
            samples.append((video, tracks, find_external_subtitles(video)))
    if not samples:
        return None

    video, tracks, external = samples[0]
    console.print()
    show_tracks(console, video, tracks, external)
    if len(samples) > 1 and _signature(samples[1][1]) != _signature(tracks):
        console.print(
            f"[warn]В «{escape(samples[1][0].name)}» дорожки другие[/warn] — "
            "[muted]в каждом файле будет подобрана похожая дорожка "
            "(тот же язык и вид), а чего нет — покажет --dry-run.[/muted]"
        )

    base = preset.tracks

    # ---- звук ---------------------------------------------------------
    audio_picks: tuple[TrackPick, ...] = ()
    if len(tracks.audio) > 1:
        chosen = ask(
            questionary.checkbox(
                "Звуковые дорожки (пробел — отметить, порядок как в списке):",
                choices=[
                    Choice(
                        f"#{s.handbrake_number} {s.describe()}", s,
                        checked=not s.commentary,
                    )
                    for s in tracks.audio
                ],
                validate=lambda items: bool(items) or "Нужна хотя бы одна",
                style=style_q,
            )
        )
        audio_picks = tuple(TrackPick.of(s) for s in chosen)

    # ---- субтитры -----------------------------------------------------
    subtitle_items: list[Stream | ExternalSubtitle] = [*tracks.subtitles, *external]
    if not subtitle_items:
        console.print("[muted]Субтитров в файле нет.[/muted]")
        return TrackPolicy(
            subtitles=SubtitleMode.NONE,
            audio_picks=audio_picks,
            drop_commentary=base.drop_commentary,
            audio_limit=0 if audio_picks else base.audio_limit,
        )

    mode = ask(
        questionary.select(
            "Что делать с субтитрами:",
            choices=[Choice(item.title, item) for item in SubtitleMode],
            default=base.subtitles,
            style=style_q,
        )
    )

    subtitle_picks: tuple[TrackPick, ...] = ()
    style = None
    if mode is SubtitleMode.BURN:
        default_item = next(
            (
                item for item in subtitle_items
                if not _is_graphic(item)
                and not (isinstance(item, Stream) and item.looks_forced)
            ),
            subtitle_items[0],
        )
        item = ask(
            questionary.select(
                "Какие субтитры прожечь:",
                choices=[
                    Choice(
                        _sub_label(i)
                        + (" — цвет не меняется" if _is_graphic(i) else ""),
                        i,
                    )
                    for i in subtitle_items
                ],
                default=default_item,
                style=style_q,
            )
        )
        subtitle_picks = (TrackPick.of(item),)
        if isinstance(item, Stream) and item.is_bitmap:
            console.print(
                "[warn]Это графические субтитры:[/warn] прожгутся как есть. "
                "Чтобы сделать их жёлтыми, нужен текстовый вариант — "
                "положите .srt рядом с видео."
            )
        else:
            style = ask_style(ask, style_q)
    elif mode is SubtitleMode.SOFT:
        mp4 = preset.container == "mp4"
        chosen = ask(
            questionary.checkbox(
                "Субтитры дорожками:",
                choices=[
                    Choice(
                        _sub_label(i), i,
                        checked=not (mp4 and isinstance(i, Stream) and i.is_bitmap),
                        disabled=(
                            "графика не помещается в MP4"
                            if mp4 and isinstance(i, Stream) and i.is_bitmap
                            else None
                        ),
                    )
                    for i in subtitle_items
                ],
                style=style_q,
            )
        )
        subtitle_picks = tuple(TrackPick.of(i) for i in chosen)
        if not subtitle_picks:
            mode = SubtitleMode.NONE

    languages = tuple(dict.fromkeys(p.language for p in audio_picks))
    sub_languages = tuple(dict.fromkeys(p.language for p in subtitle_picks))
    return TrackPolicy(
        audio_languages=languages,
        subtitle_languages=sub_languages,
        subtitles=mode,
        drop_commentary=base.drop_commentary,
        external_subtitles=base.external_subtitles,
        audio_limit=0 if audio_picks else base.audio_limit,
        audio_picks=audio_picks,
        subtitle_picks=subtitle_picks,
        style=style,
    )

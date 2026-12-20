"""Track selection wizard based on the real files.

Probes a handful of files from the folder, shows the one with the most
tracks (audio, subtitles, text or bitmap) and lets you pick from a list.
With everything ticked each file keeps all of its own tracks; otherwise the
choice is remembered as a sample (`TrackPick`), and the same track is looked
up in the other files.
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

#: Fonts worth showing first if they are installed.
_PREFERRED_FONTS = (
    "DejaVu Sans", "Liberation Sans", "Arial", "Noto Sans", "Roboto",
    "Open Sans", "PT Sans", "Ubuntu", "Verdana", "FreeSans",
)
#: How many files to probe when looking for the sample to show.
_PROBE_FILES = 12


def installed_fonts() -> list[str]:
    """Font families from fontconfig: familiar ones first, then the rest."""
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


def _spread(items: list, count: int) -> list:
    """Up to `count` items evenly spread over the list, first and last included."""
    if len(items) <= count:
        return list(items)
    step = (len(items) - 1) / (count - 1)
    return [items[round(i * step)] for i in range(count)]


def _richness(sample: tuple[Path, SourceTracks, list[ExternalSubtitle]]) -> tuple:
    video, tracks, external = sample
    total = len(tracks.audio) + len(tracks.subtitles) + len(external)
    return (total, video.suffix.lower() == ".mkv")


def pick_sample(
    samples: list[tuple[Path, SourceTracks, list[ExternalSubtitle]]],
) -> tuple[Path, SourceTracks, list[ExternalSubtitle]]:
    """The file with the most tracks; MKV wins a tie, then folder order."""
    return max(samples, key=_richness)


def show_tracks(
    console: Console,
    video: Path,
    tracks: SourceTracks,
    external: list[ExternalSubtitle],
) -> None:
    table = Table(
        title=f'Tracks in "{escape(video.name)}"',
        border_style="panel.border",
        title_justify="left",
    )
    table.add_column("#", justify="right", style="key")
    table.add_column("type")
    table.add_column("language", style="value")
    table.add_column("format")
    table.add_column("kind")
    table.add_column("title", overflow="fold")
    for stream in tracks.audio:
        flags = " [commentary]" if stream.commentary else ""
        table.add_row(
            str(stream.handbrake_number), "audio", stream.language,
            f"{stream.codec} {stream.channels}ch",
            "default" if stream.default else "",
            escape(stream.title) + flags,
        )
    for stream in tracks.subtitles:
        kind = (
            "[warn]bitmap[/warn]" if stream.is_bitmap else "[ok]text[/ok]"
        )
        if stream.looks_forced:
            kind += " · forced"
        table.add_row(
            str(stream.handbrake_number), "subtitles", stream.language,
            stream.codec, kind, escape(stream.title),
        )
    for item in external:
        table.add_row(
            "-", "file", item.language, item.path.suffix.lstrip(".").lower(),
            "[ok]text[/ok]" + (" · forced" if item.forced else ""),
            escape(item.path.name),
        )
    console.print(table)
    if any(s.is_bitmap for s in tracks.subtitles):
        console.print(
            "[muted]Bitmap subtitles (PGS/VobSub) are pictures: they can be "
            "burned as is, but not recoloured or given another font.[/muted]"
        )


def _is_graphic(item: Stream | ExternalSubtitle) -> bool:
    return isinstance(item, Stream) and item.is_bitmap


def _sub_label(item: Stream | ExternalSubtitle) -> str:
    if isinstance(item, ExternalSubtitle):
        return f"file {item.describe()}"
    return f"#{item.handbrake_number} {item.describe()}"


def ask_style(ask, style_q) -> SubtitleStyle | None:
    """Burn colour, font and size. None means keep them as in the subtitles."""
    colour = ask(
        questionary.select(
            "Colour of burned subtitles:",
            choices=[
                Choice("Yellow", "FFFF00"),
                Choice("White", "FFFFFF"),
                Choice("Cyan", "00FFFF"),
                Choice("Custom (#RRGGBB)", "custom"),
                Choice("As in the subtitles", None),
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
            ask(questionary.text("Colour, e.g. #FFD000:", validate=valid,
                                 style=style_q))
        )

    fonts = installed_fonts()
    font_choices = [Choice("Keep (font from the subtitles)", "")]
    font_choices += [Choice(name, name) for name in fonts[:30]]
    font_choices.append(Choice("Other: type a name", "custom"))
    font = ask(
        questionary.select(
            "Font:", choices=font_choices, style=style_q
        )
    )
    if font == "custom":
        font = ask(questionary.text("Font name:", style=style_q)).strip()

    size = ask(
        questionary.select(
            "Size:",
            choices=[
                Choice("Small", 40), Choice("Medium", 48), Choice("Large", 60),
            ],
            default=48,
            style=style_q,
        )
    )
    return SubtitleStyle(color=colour, font=font, size=size)


def all_tracks_policy(base: TrackPolicy) -> TrackPolicy:
    """Every audio and subtitle track of each file, nothing is analysed.

    Burning presets still burn: that is what they are for. Everything else
    gets every subtitle track as a track.
    """
    burns = base.subtitles in (SubtitleMode.BURN, SubtitleMode.FORCED)
    return TrackPolicy(
        subtitles=base.subtitles if burns else SubtitleMode.SOFT,
        subtitle_languages=base.subtitle_languages if burns else (),
        style=base.style if burns else None,
        external_subtitles=base.external_subtitles,
        drop_commentary=False,
    )


def ask_all_tracks(preset: Preset, ask, style_q) -> bool:
    """First question about tracks: all of them, or pick them from a file."""
    burns = preset.tracks.subtitles in (SubtitleMode.BURN, SubtitleMode.FORCED)
    everything = (
        "All tracks: every audio track; subtitles burned as the preset says"
        if burns
        else "All tracks: every audio and subtitle track of each file"
    )
    return ask(
        questionary.select(
            "Tracks:",
            choices=[
                Choice(everything, True),
                Choice("Selected tracks: look at the files and choose", False),
            ],
            default=True,
            style=style_q,
        )
    )


def ask_tracks_from_files(
    console: Console, preset: Preset, input_dir: Path, ask, style_q
) -> TrackPolicy | None:
    """None means the files could not be inspected; choose by language instead."""
    prober = Prober()
    if not prober.available:
        console.print("[warn]No ffprobe: tracks will be chosen by language.[/warn]")
        return None
    samples = []
    for video in _spread(find_videos(input_dir), _PROBE_FILES):
        tracks = prober.tracks(video)
        if tracks is not None:
            samples.append((video, tracks, find_external_subtitles(video)))
    if not samples:
        return None

    video, tracks, external = pick_sample(samples)
    console.print()
    show_tracks(console, video, tracks, external)
    differing = sum(1 for s in samples if _signature(s[1]) != _signature(tracks))
    if differing:
        console.print(
            f"[warn]{differing} of {len(samples)} checked files have different "
            "tracks.[/warn] [muted]Leave everything ticked and each file keeps "
            "all of its own tracks. If you untick something, the closest match "
            "(same language and kind) is picked in each file, and --dry-run "
            "shows what is missing.[/muted]"
        )

    base = preset.tracks

    # ---- audio --------------------------------------------------------
    audio_picks: tuple[TrackPick, ...] = ()
    keep_all_audio = True
    if len(tracks.audio) > 1:
        chosen = ask(
            questionary.checkbox(
                "Audio tracks (Space = tick; all ticked = every track of each file):",
                choices=[
                    Choice(f"#{s.handbrake_number} {s.describe()}", s, checked=True)
                    for s in tracks.audio
                ],
                validate=lambda items: bool(items) or "At least one is required",
                style=style_q,
            )
        )
        # Everything ticked: take every track of every file rather than
        # look for this sample's tracks, since other movies may differ.
        keep_all_audio = len(chosen) == len(tracks.audio)
        if not keep_all_audio:
            audio_picks = tuple(TrackPick.of(s) for s in chosen)

    # ---- subtitles ----------------------------------------------------
    subtitle_items: list[Stream | ExternalSubtitle] = [*tracks.subtitles, *external]
    if not subtitle_items:
        # Not a reason to drop subtitles everywhere: other files keep theirs.
        console.print(
            "[muted]This file has no subtitles; other files are handled as the "
            f"preset says: {base.subtitles.title}.[/muted]"
        )
        return TrackPolicy(
            subtitles=base.subtitles,
            subtitle_languages=base.subtitle_languages,
            external_subtitles=base.external_subtitles,
            style=base.style,
            audio_picks=audio_picks,
            drop_commentary=False if keep_all_audio else base.drop_commentary,
            audio_limit=0 if audio_picks else base.audio_limit,
        )

    mode = ask(
        questionary.select(
            "What to do with subtitles:",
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
                "Which subtitles to burn:",
                choices=[
                    Choice(
                        _sub_label(i)
                        + (" (colour is not changed)" if _is_graphic(i) else ""),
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
                "[warn]These are bitmap subtitles:[/warn] they will be burned as is. "
                "To make them yellow you need a text version: "
                "put an .srt next to the video."
            )
        else:
            style = ask_style(ask, style_q)
    elif mode is SubtitleMode.SOFT:
        mp4 = preset.container == "mp4"
        selectable = [
            i for i in subtitle_items
            if not (mp4 and isinstance(i, Stream) and i.is_bitmap)
        ]
        chosen = ask(
            questionary.checkbox(
                "Subtitles as tracks (all ticked = every track of each file):",
                choices=[
                    Choice(
                        _sub_label(i), i,
                        checked=not (mp4 and isinstance(i, Stream) and i.is_bitmap),
                        disabled=(
                            "bitmap does not fit into MP4"
                            if mp4 and isinstance(i, Stream) and i.is_bitmap
                            else None
                        ),
                    )
                    for i in subtitle_items
                ],
                style=style_q,
            )
        )
        if not chosen:
            mode = SubtitleMode.NONE
        elif len(chosen) < len(selectable):
            subtitle_picks = tuple(TrackPick.of(i) for i in chosen)

    languages = tuple(dict.fromkeys(p.language for p in audio_picks))
    sub_languages = tuple(dict.fromkeys(p.language for p in subtitle_picks))
    return TrackPolicy(
        audio_languages=languages,
        subtitle_languages=sub_languages,
        subtitles=mode,
        drop_commentary=False if keep_all_audio else base.drop_commentary,
        external_subtitles=base.external_subtitles,
        audio_limit=0 if audio_picks else base.audio_limit,
        audio_picks=audio_picks,
        subtitle_picks=subtitle_picks,
        style=style,
    )

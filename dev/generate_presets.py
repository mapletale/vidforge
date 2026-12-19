#!/usr/bin/env python3
"""Generates HandBrake presets from recipes (dev/recipes.py).

The files in vidforge/presets/builtin/ are not written by hand: they are
derived from the single source of truth, the build_command() function ported
from the bash script. The test test_presets_match_build_command checks that
the files on disk still match the code.

Run:  python3 dev/generate_presets.py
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
    #: How many cores one job actually uses. 720p and 1080p
    #: parallelise well, hence four.
    cpu_per_job: int = 4


RECIPES: tuple[Recipe, ...] = (
    # ---- Fire HD 8: the proven profile ----------------------------
    Recipe(
        "firehd8-anim-h265",
        "Fire HD 8 · animation · H.265",
        "720p, tuned for animation, stereo AAC 160 kbit/s with dynamic "
        "range compression for intelligible dialogue. Subtitles are "
        "carried over as tracks. Smaller files, but older tablets may "
        "stutter.",
        "FireHD8_Anim_H265", 100,
        Device.FIREHD8, Content.ANIM, Codec.H265, Speed.MEDIUM, SubtitleMode.SOFT,
    ),
    Recipe(
        "firehd8-anim-h264",
        "Fire HD 8 · animation · H.264",
        "Same as the H.265 variant, but the codec plays everywhere. "
        "Files are about one and a half times larger, playback is smooth.",
        "FireHD8_Anim_H264", 101,
        Device.FIREHD8, Content.ANIM, Codec.H264, Speed.MEDIUM, SubtitleMode.SOFT,
    ),
    Recipe(
        "firehd8-film-h265",
        "Fire HD 8 · film · H.265",
        "720p for movies and series, stereo AAC 160 kbit/s with dynamic "
        "range compression. Subtitles as tracks.",
        "FireHD8_Film_H265", 102,
        Device.FIREHD8, Content.FILM, Codec.H265, Speed.MEDIUM, SubtitleMode.SOFT,
    ),
    Recipe(
        "firehd8-film-h264",
        "Fire HD 8 · film · H.264",
        "720p for movies, maximum compatibility with tablet players.",
        "FireHD8_Film_H264", 103,
        Device.FIREHD8, Content.FILM, Codec.H264, Speed.MEDIUM, SubtitleMode.SOFT,
    ),
    Recipe(
        "firehd8-film-h265-burn",
        "Fire HD 8 · film · H.265 · burned subtitles",
        "Same as firehd8-film-h265, but one full subtitle track is "
        "burned into the picture: an external .srt/.ass next to the movie or "
        "an embedded one in the --sub-lang language. Needed for PGS, which "
        "cannot go into MP4 as a track. They cannot be turned off later.",
        "FireHD8_Film_H265_Sub", 104,
        Device.FIREHD8, Content.FILM, Codec.H265, Speed.MEDIUM, SubtitleMode.BURN,
    ),
    Recipe(
        "firehd8-anim-h265-slow",
        "Fire HD 8 · animation · H.265 · slow",
        "Like firehd8-anim-h265, but with the slow encoder preset: files are "
        "about ten percent smaller, encoding takes noticeably longer. For night "
        "runs.",
        "FireHD8_Anim_H265_Slow", 105,
        Device.FIREHD8, Content.ANIM, Codec.H265, Speed.SLOW, SubtitleMode.SOFT,
    ),
    # ---- TV and general viewing -------------------------------------
    Recipe(
        "tv-film-h264",
        "TV 1080p · film · H.264",
        "1080p, audio is copied as is (multichannel stays "
        "multichannel), subtitles as tracks. Maximum compatibility with "
        "TVs and set-top boxes.",
        "TV_Film_H264", 200,
        Device.TV, Content.FILM, Codec.H264, Speed.MEDIUM, SubtitleMode.SOFT,
    ),
    Recipe(
        "tv-film-h265",
        "TV 1080p · film · H.265",
        "1080p with audio copy. Smaller files, but needs a TV with "
        "HEVC support, which almost every TV since 2016 has.",
        "TV_Film_H265", 201,
        Device.TV, Content.FILM, Codec.H265, Speed.MEDIUM, SubtitleMode.SOFT,
    ),
    Recipe(
        "tv-anim-h265",
        "TV 1080p · animation · H.265",
        "1080p tuned for animation, with audio copy. Flat "
        "fills and sharp outlines are preserved better.",
        "TV_Anim_H265", 202,
        Device.TV, Content.ANIM, Codec.H265, Speed.MEDIUM, SubtitleMode.SOFT,
    ),
    Recipe(
        "tv-film-h264-burn",
        "TV 1080p · film · H.264 · burned subtitles",
        "1080p with a full subtitle track burned in (an external file or "
        "an embedded one in the --sub-lang language). For rips with PGS when "
        "MP4 is a must.",
        "TV_Film_H264_Sub", 203,
        Device.TV, Content.FILM, Codec.H264, Speed.MEDIUM, SubtitleMode.BURN,
    ),
    Recipe(
        "tv-film-h265-nosub",
        "TV 1080p · film · H.265 · no subtitles",
        "1080p with audio copy, subtitles are not carried over at all.",
        "TV_Film_H265_NoSub", 204,
        Device.TV, Content.FILM, Codec.H265, Speed.MEDIUM, SubtitleMode.NONE,
    ),
)

HEADER = """\
# GENERATED by dev/generate_presets.py - do not edit here.
# Codec parameters are ported from the bash version verbatim and covered by tests.
# To adapt a recipe, copy the file to
# ~/.config/vidforge/presets/ - the copy there overrides this one.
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
    """Splits into lines by "flag value" pairs, for readability."""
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
    # The engine supplies the binary name; it must not be in the file.
    assert args[0] == "HandBrakeCLI"
    args = args[1:]

    lines = [HEADER]
    lines.append(f"id = {toml_string(recipe.id)}")
    lines.append(f"name = {toml_string(recipe.name)}")
    lines.append('description = """\\')
    body = wrap(recipe.description)
    # A backslash at the end of a TOML line eats the newline AND all
    # leading spaces of the next line, so without a space before it words merge.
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
    lines.append("# Tracks: subtitle mode and default languages.")
    lines.append("# The --subs, --audio-lang, --sub-lang flags override these values.")
    lines.append(f"subtitles = {toml_string(recipe.subtitles.value)}")
    lines.append("audio_languages = []")
    lines.append("subtitle_languages = []")
    if recipe.subtitles is SubtitleMode.BURN:
        lines.append("# Styling of burned text subtitles (SRT/ASS).")
        lines.append('# Bitmap PGS/VobSub are burned as is.')
        lines.append(
            'subtitle_style = { color = "yellow", font = "", size = "medium" }'
        )
    lines.append("")
    lines.append("[[pass]]")
    lines.append('label = "encoding"')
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
    print(f"Presets written: {len(written)}")
    for name in written:
        print(f"  {name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Generates HandBrake presets from recipes (dev/recipes.py).

The files in vidforge/presets/builtin/ are not written by hand: they are
derived from the single source of truth, the build_*command() functions in
dev/recipes.py. The test test_presets_match_build_command checks that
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
    Screen,
    Speed,
    SubtitleMode,
    build_command,
    build_sized_command,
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
    #: One short line for the menu: what the preset is for.
    purpose: str = ""

    @property
    def group(self) -> str:
        return FIRE_HD if self.device is Device.FIREHD8 else TV_QUALITY


@dataclass(frozen=True)
class SizedRecipe:
    """A preset with a file size known in advance."""

    id: str
    name: str
    purpose: str
    description: str
    suffix: str
    order: int
    screen: Screen
    #: The [size] table.
    size: dict[str, int]

    @property
    def group(self) -> str:
        return SIZED_TABLET if self.screen is Screen.TABLET else SIZED_TV

    @property
    def container(self) -> str:
        return "mp4" if self.screen is Screen.TABLET else "mkv"

    @property
    def hdr(self) -> str:
        return "keep" if self.screen is Screen.TV_4K else "sdr"

    @property
    def memory_per_job_mb(self) -> int:
        return {
            Screen.TV_4K: 7000, Screen.TV_1080P: 2500, Screen.TABLET: 1200,
        }[self.screen]


# Menu sections.
SIZED_TV = "For a TV: file size known in advance, every track kept (MKV)"
SIZED_TABLET = "For a tablet or phone: file size known in advance (MP4)"
FIRE_HD = "Fire HD 8: constant quality, the size depends on the movie (MP4)"
TV_QUALITY = "TV 1080p: constant quality, the size depends on the movie (MP4)"

SIZED_RECIPES: tuple[SizedRecipe, ...] = (
    SizedRecipe(
        "movie-1080p-4gb",
        "Movie · 1080p · 4 GB",
        "movies on any TV, very good picture (start here)",
        "1080p H.265 in two passes; every movie comes out at about 4 GB "
        "whatever its length, or less if the source is small itself. HDR "
        "becomes SDR, so it looks right on any TV. All audio and subtitle "
        "tracks are kept, PGS included; DTS and TrueHD become E-AC-3 5.1 to "
        "leave room for the picture.",
        "Movie_1080p_4GB", 10, Screen.TV_1080P,
        {"movie_mb": 4096, "min_video_kbps": 1500, "max_video_kbps": 12000},
    ),
    SizedRecipe(
        "movie-1080p-2gb",
        "Movie · 1080p · 2 GB",
        "movies on a TV when disk space matters",
        "Same as movie-1080p-4gb in half the space. Good for calm movies; "
        "action and film grain look softer.",
        "Movie_1080p_2GB", 11, Screen.TV_1080P,
        {"movie_mb": 2048, "min_video_kbps": 800, "max_video_kbps": 12000},
    ),
    SizedRecipe(
        "movie-4k-12gb",
        "Movie · 4K HDR · 12 GB",
        "4K movies on a 4K TV, HDR is kept",
        "4K H.265 10-bit in two passes, about 12 GB per movie. HDR10 stays HDR "
        "with its metadata, so an HDR TV is needed for HDR sources. All audio "
        "and subtitle tracks are kept. Encoding is slow: 4K has four times the "
        "pixels of 1080p.",
        "Movie_4K_12GB", 12, Screen.TV_4K,
        {"movie_mb": 12288, "min_video_kbps": 5000, "max_video_kbps": 35000,
         "surround_kbps": 640},
    ),
    SizedRecipe(
        "series-1080p",
        "Series · 1080p · 1.2 GB per hour",
        "TV episodes: 45 min = 920 MB, 22 min = 450 MB",
        "1080p H.265 in two passes. The size follows the length of the episode, "
        "so a whole season has the same quality. HDR becomes SDR. All audio and "
        "subtitle tracks are kept.",
        "Series_1080p", 13, Screen.TV_1080P,
        {"mb_per_hour": 1229, "min_video_kbps": 1000, "max_video_kbps": 12000},
    ),
    SizedRecipe(
        "movie-720p-1gb",
        "Movie · 720p · 1 GB",
        "movies on a tablet or phone",
        "720p H.265 in two passes, every movie at about 1 GB. Stereo AAC "
        "160 kbit/s with dynamic range compression for clear dialogue, text "
        "subtitles as tracks. HDR becomes SDR. Every extra audio track takes "
        "its share: --audio-lang keeps only the languages you need.",
        "Movie_720p_1GB", 20, Screen.TABLET,
        {"movie_mb": 1024, "min_video_kbps": 500, "max_video_kbps": 4000,
         "audio_kbps": 160},
    ),
    SizedRecipe(
        "series-720p",
        "Series · 720p · 500 MB per hour",
        "TV episodes: 45 min = 375 MB, 22 min = 180 MB",
        "720p H.265 in two passes, the size follows the length of the episode. "
        "Stereo AAC 160 kbit/s with dynamic range compression, text subtitles "
        "as tracks. HDR becomes SDR.",
        "Series_720p", 21, Screen.TABLET,
        {"mb_per_hour": 500, "min_video_kbps": 500, "max_video_kbps": 4000,
         "audio_kbps": 160},
    ),
)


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
        purpose="cartoons and anime on the tablet",
    ),
    Recipe(
        "firehd8-anim-h264",
        "Fire HD 8 · animation · H.264",
        "Same as the H.265 variant, but the codec plays everywhere. "
        "Files are about one and a half times larger, playback is smooth.",
        "FireHD8_Anim_H264", 101,
        Device.FIREHD8, Content.ANIM, Codec.H264, Speed.MEDIUM, SubtitleMode.SOFT,
        purpose="the same for old tablets that stutter on H.265",
    ),
    Recipe(
        "firehd8-film-h265",
        "Fire HD 8 · film · H.265",
        "720p for movies and series, stereo AAC 160 kbit/s with dynamic "
        "range compression. Subtitles as tracks.",
        "FireHD8_Film_H265", 102,
        Device.FIREHD8, Content.FILM, Codec.H265, Speed.MEDIUM, SubtitleMode.SOFT,
        purpose="movies and series on the tablet",
    ),
    Recipe(
        "firehd8-film-h264",
        "Fire HD 8 · film · H.264",
        "720p for movies, maximum compatibility with tablet players.",
        "FireHD8_Film_H264", 103,
        Device.FIREHD8, Content.FILM, Codec.H264, Speed.MEDIUM, SubtitleMode.SOFT,
        purpose="the same for old tablets that stutter on H.265",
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
        purpose="subtitles drawn into the picture for good",
    ),
    Recipe(
        "firehd8-anim-h265-slow",
        "Fire HD 8 · animation · H.265 · slow",
        "Like firehd8-anim-h265, but with the slow encoder preset: files are "
        "about ten percent smaller, encoding takes noticeably longer. For night "
        "runs.",
        "FireHD8_Anim_H265_Slow", 105,
        Device.FIREHD8, Content.ANIM, Codec.H265, Speed.SLOW, SubtitleMode.SOFT,
        purpose="cartoons, about 10 % smaller, slow: for night runs",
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
        purpose="movies on any TV or set-top box, even an old one",
    ),
    Recipe(
        "tv-film-h265",
        "TV 1080p · film · H.265",
        "1080p with audio copy. Smaller files, but needs a TV with "
        "HEVC support, which almost every TV since 2016 has.",
        "TV_Film_H265", 201,
        Device.TV, Content.FILM, Codec.H265, Speed.MEDIUM, SubtitleMode.SOFT,
        purpose="movies on a TV from 2016 or newer, smaller files",
    ),
    Recipe(
        "tv-anim-h265",
        "TV 1080p · animation · H.265",
        "1080p tuned for animation, with audio copy. Flat "
        "fills and sharp outlines are preserved better.",
        "TV_Anim_H265", 202,
        Device.TV, Content.ANIM, Codec.H265, Speed.MEDIUM, SubtitleMode.SOFT,
        purpose="cartoons and anime on a TV from 2016 or newer",
    ),
    Recipe(
        "tv-film-h264-burn",
        "TV 1080p · film · H.264 · burned subtitles",
        "1080p with a full subtitle track burned in (an external file or "
        "an embedded one in the --sub-lang language). For rips with PGS when "
        "MP4 is a must.",
        "TV_Film_H264_Sub", 203,
        Device.TV, Content.FILM, Codec.H264, Speed.MEDIUM, SubtitleMode.BURN,
        purpose="subtitles drawn into the picture for good",
    ),
    Recipe(
        "tv-film-h265-nosub",
        "TV 1080p · film · H.265 · no subtitles",
        "1080p with audio copy, subtitles are not carried over at all.",
        "TV_Film_H265_NoSub", 204,
        Device.TV, Content.FILM, Codec.H265, Speed.MEDIUM, SubtitleMode.NONE,
        purpose="movies without any subtitles",
    ),
)

HEADER = """\
# GENERATED by dev/generate_presets.py - do not edit here.
# Codec parameters come from the bash version and are covered by tests.
# To adapt a recipe, copy the file to
# ~/.config/vidforge/presets/ - the copy there overrides this one.
"""


SIZED_HEADER = """\
# GENERATED by dev/generate_presets.py - do not edit here.
# For another size, copy the file to ~/.config/vidforge/presets/, change the id,
# the suffix and movie_mb (or mb_per_hour).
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
            and following != "{filters}"
        )
        if pairs:
            grouped.append([current, following])
            index += 2
        else:
            grouped.append([current])
            index += 1
    return grouped


def command_for(recipe: Recipe | SizedRecipe) -> list[str]:
    if isinstance(recipe, SizedRecipe):
        return build_sized_command(recipe.screen)
    return build_command(
        recipe.device, recipe.content, recipe.codec, recipe.speed
    )


def render(recipe: Recipe | SizedRecipe) -> str:
    sized = isinstance(recipe, SizedRecipe)
    args = command_for(recipe)
    # The engine supplies the binary name; it must not be in the file.
    assert args[0] == "HandBrakeCLI"
    args = args[1:]

    lines = [SIZED_HEADER if sized else HEADER]
    lines.append(f"id = {toml_string(recipe.id)}")
    lines.append(f"name = {toml_string(recipe.name)}")
    lines.append(f"group = {toml_string(recipe.group)}")
    lines.append(f"purpose = {toml_string(recipe.purpose)}")
    lines.append('description = """\\')
    body = wrap(recipe.description)
    # A backslash at the end of a TOML line eats the newline AND all
    # leading spaces of the next line, so without a space before it words merge.
    for index, line in enumerate(body):
        lines.append(line + (" \\" if index < len(body) - 1 else '"""'))
    lines.append("")
    lines.append('engine = "handbrake"')
    lines.append(f"suffix = {toml_string(recipe.suffix)}")
    if sized:
        memory, cpu, subtitles = recipe.memory_per_job_mb, 4, SubtitleMode.SOFT
        lines.append(f"container = {toml_string(recipe.container)}")
        lines.append(f"hdr = {toml_string(recipe.hdr)}")
    else:
        memory, cpu = recipe.device.memory_per_job_mb, recipe.cpu_per_job
        subtitles = recipe.subtitles
        lines.append('container = "mp4"')
    lines.append(f"memory_per_job_mb = {memory}")
    lines.append(f"cpu_per_job = {cpu}")
    lines.append(f"order = {recipe.order}")
    lines.append("")
    lines.append("# Tracks: subtitle mode and default languages.")
    lines.append("# The --subs, --audio-lang, --sub-lang flags override these values.")
    lines.append(f"subtitles = {toml_string(subtitles.value)}")
    lines.append("audio_languages = []")
    lines.append("subtitle_languages = []")
    if subtitles is SubtitleMode.BURN:
        lines.append("# Styling of burned text subtitles (SRT/ASS).")
        lines.append('# Bitmap PGS/VobSub are burned as is.')
        lines.append(
            'subtitle_style = { color = "yellow", font = "", size = "medium" }'
        )
    if sized:
        lines.append("")
        lines.append("# The video bitrate is computed for each file from this table.")
        lines.append("[size]")
        lines += [f"{key} = {value}" for key, value in recipe.size.items()]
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
    for recipe in (*SIZED_RECIPES, *RECIPES):
        path = BUILTIN / f"{recipe.id}.toml"
        path.write_text(render(recipe), encoding="utf-8")
        written.append(path.name)
    print(f"Presets written: {len(written)}")
    for name in written:
        print(f"  {name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

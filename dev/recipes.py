"""Recipes for the built-in HandBrake presets, ported from the bash version.

This is a development tool and is not part of the package: the program works
only with .toml presets. The files in src/vidforge/presets/builtin/
are generated from here by dev/generate_presets.py, and a test checks
that they have not drifted from the code.

IMPORTANT: codec parameters are ported from the bash version verbatim, except
the TV bitrate ceiling (see _PEAK_KBPS). Changing values here means changing the
quality of the result.

build_sized_command() describes the presets with a file size known in advance.
"""

from __future__ import annotations

from enum import Enum

from vidforge.tracks import SubtitleMode


class Device(str, Enum):
    FIREHD8 = "FireHD8"
    TV = "TV"
    CUSTOM = "Custom"

    @property
    def memory_per_job_mb(self) -> int:
        return {Device.FIREHD8: 1200, Device.TV: 2500, Device.CUSTOM: 2200}[self]


class Content(str, Enum):
    ANIM = "Anim"
    FILM = "Film"


class Codec(str, Enum):
    H264 = "H264"
    H265 = "H265"


class Speed(str, Enum):
    FAST = "fast"
    MEDIUM = "medium"
    SLOW = "slow"


#: Peak video bitrate. 2500 is enough for 720p on a tablet, but at 1080p it
#: starves dark and busy scenes, so TV presets have more room. Quality is still
#: set by --quality: easy scenes do not grow.
_PEAK_KBPS = {
    (Device.FIREHD8, Codec.H264): 2500,
    (Device.FIREHD8, Codec.H265): 2500,
    (Device.TV, Codec.H264): 10000,
    (Device.TV, Codec.H265): 8000,
}


def build_command(
    device: Device,
    content: Content,
    codec: Codec,
    speed: Speed,
    source: str = "{input}",
    destination: str = "{output}",
    threads: str | int = "{threads}",
    custom_size: tuple[int, int] = (1920, 1080),
) -> list[str]:
    """Builds a HandBrakeCLI call. Codec parameters are as in the bash version.

    Which audio and subtitle tracks to take is not decided here: in their place
    stand {audio} and {subtitles}, and the program makes the choice via ffprobe.
    HandBrake applies the audio encoder (-E, --mixdown, -B) to all
    selected tracks.
    """
    cmd: list[str] = [
        "HandBrakeCLI",
        "-i", str(source),
        "-o", str(destination),
        "-O",
        "--markers",
        "--crop", "auto",
        "--rate", "auto",
        "--vfr",
        # Empty for an ordinary source; deinterlacing and HDR to SDR if needed.
        "{filters}",
    ]
    peak = _PEAK_KBPS.get((device, codec), 2500)

    # ---- video dimensions and audio ----------------------------------
    if device is Device.FIREHD8:
        # Stereo mix and dynamic range compression (--drc 2.0)
        # for loud and clear dialogue.
        cmd += [
            "--maxWidth", "1280", "--maxHeight", "720",
            "{audio}",
            "-E", "av_aac", "--mixdown", "stereo", "--drc", "2.0", "-B", "160",
        ]
    elif device is Device.TV:
        # Full audio copy without changes (passthrough).
        cmd += [
            "--maxWidth", "1920", "--maxHeight", "1080",
            "{audio}",
            "-E", "copy", "--audio-fallback", "av_aac", "-B", "448",
        ]
    else:
        width, height = custom_size
        cmd += [
            "--maxWidth", str(width), "--maxHeight", str(height),
            "{audio}",
            "-E", "copy", "--audio-fallback", "av_aac", "-B", "320",
        ]

    # ---- subtitles: the mode comes from the preset's subtitles field --
    cmd += ["{subtitles}"]

    # ---- codec -----------------------------------------------------
    if codec is Codec.H264:
        cmd += [
            "--encoder", "x264",
            "--quality", "24",
            "--encoder-preset", speed.value,
            "--encoder-profile", "main",
            "--encoder-level", "4.0",
            "--encopts",
            f"ref=4:bframes=3:keyint=240:vbv-maxrate={peak}:"
            f"vbv-bufsize={peak * 2}:threads={threads}",
        ]
    else:
        cmd += [
            "--encoder", "x265",
            "--quality", "25",
            "--encoder-preset", speed.value,
            "--encoder-profile", "main",
            "--encoder-level", "4.1",
            "--encopts",
            f"ref=4:bframes=3:keyint=240:vbv-maxrate={peak}:"
            f"vbv-bufsize={peak * 2}:pools={threads}:frame-threads=1",
        ]

    if content is Content.ANIM:
        cmd += ["--encoder-tune", "animation"]

    return cmd


class Screen(str, Enum):
    TV_4K = "4K"
    TV_1080P = "1080p"
    TABLET = "720p"


def build_sized_command(screen: Screen) -> list[str]:
    """H.265 in two passes with the bitrate computed for each file."""
    width, height, peak, level = {
        Screen.TV_4K: (3840, 2160, 40000, "5.1"),
        Screen.TV_1080P: (1920, 1080, 20000, "4.1"),
        Screen.TABLET: (1280, 720, 6000, "4.0"),
    }[screen]
    tablet = screen is Screen.TABLET
    cmd = [
        "HandBrakeCLI",
        "-i", "{input}",
        "-o", "{output}",
        "-O",
        "--markers",
        "--crop", "auto",
        "--rate", "auto",
        "--vfr",
        "{filters}",
        "--maxWidth", str(width), "--maxHeight", str(height),
        # On a TV the program also adds the encoder of each track here.
        "{audio}",
    ]
    if tablet:
        cmd += ["-E", "av_aac", "--mixdown", "stereo", "--drc", "2.0", "-B", "160"]
    cmd += [
        "{subtitles}",
        "--encoder", "x265" if tablet else "x265_10bit",
        "--vb", "{video_kbps}",
        "--multi-pass", "--turbo",
        "--encoder-preset", "medium",
        "--encoder-profile", "main" if tablet else "main10",
        "--encoder-level", level,
        "--encopts",
        f"keyint=240:vbv-maxrate={peak}:vbv-bufsize={peak}:pools={{threads}}",
    ]
    return cmd


__all__ = [
    "Codec",
    "Content",
    "Device",
    "Screen",
    "Speed",
    "SubtitleMode",
    "build_command",
    "build_sized_command",
]

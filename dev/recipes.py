"""Рецепты встроенных HandBrake-пресетов — перенос из bash-версии.

Это инструмент разработки, в пакет он не входит: программа работает
только с .toml-пресетами. Файлы в src/vidforge/presets/builtin/
порождаются отсюда скриптом dev/generate_presets.py, а тест сверяет,
что они не разошлись с кодом.

ВАЖНО: параметры кодека перенесены из bash-версии дословно. Менять
значения здесь — значит менять качество результата.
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
    """Строит вызов HandBrakeCLI. Параметры кодека — как в bash-версии.

    Какие дорожки звука и субтитров брать, здесь не решается: на их месте
    стоят {audio} и {subtitles}, а выбор делает программа по ffprobe.
    Кодировщик звука (-E, --mixdown, -B) HandBrake применяет ко всем
    выбранным дорожкам.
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
    ]

    # ---- видео-габариты и звук ------------------------------------
    if device is Device.FIREHD8:
        # Стерео-микс и компрессия динамического диапазона (--drc 2.0)
        # для громких и чётких диалогов.
        cmd += [
            "--maxWidth", "1280", "--maxHeight", "720",
            "{audio}",
            "-E", "av_aac", "--mixdown", "stereo", "--drc", "2.0", "-B", "160",
        ]
    elif device is Device.TV:
        # Полное копирование звука без изменений (passthrough).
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

    # ---- субтитры: режим задаёт поле subtitles пресета --------------
    cmd += ["{subtitles}"]

    # ---- кодек -----------------------------------------------------
    if codec is Codec.H264:
        cmd += [
            "--encoder", "x264",
            "--quality", "24",
            "--encoder-preset", speed.value,
            "--encoder-profile", "main",
            "--encoder-level", "4.0",
            "--encopts",
            "ref=4:bframes=3:keyint=240:vbv-maxrate=2500:"
            f"vbv-bufsize=5000:threads={threads}",
        ]
    else:
        cmd += [
            "--encoder", "x265",
            "--quality", "25",
            "--encoder-preset", speed.value,
            "--encoder-profile", "main",
            "--encoder-level", "4.1",
            "--encopts",
            "ref=4:bframes=3:keyint=240:vbv-maxrate=2500:"
            f"vbv-bufsize=5000:pools={threads}:frame-threads=1",
        ]

    if content is Content.ANIM:
        cmd += ["--encoder-tune", "animation"]

    return cmd


__all__ = [
    "Codec",
    "Content",
    "Device",
    "Speed",
    "SubtitleMode",
    "build_command",
]

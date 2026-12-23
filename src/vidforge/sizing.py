"""Presets with a file size known in advance.

The preset names a size (per movie or per hour), and the video bitrate is
computed for each file: the size minus audio and subtitles, divided by the
duration. The limits keep a very long movie watchable and a short clip from
being inflated, and a file never gets more bitrate than its source is worth.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .picture import Picture
from .tracks import Stream, TrackSelection
from .utils import human_size

_MB = 1024 * 1024
#: Room for container overhead and the bitrate drift of the encoder.
_USABLE = 0.985
#: Below this video is not worth encoding at all.
_ABSOLUTE_MIN_KBPS = 100
#: H.265 needs less than these older codecs for the same picture, so more
#: than this share of the source bitrate would only store its artefacts.
_OLD_CODEC_SHARE = 0.7
_MODERN_CODECS = frozenset({"hevc", "av1", "vp9"})
#: A bitmap subtitle track of unknown size (PGS is usually 20-40 MB).
_BITMAP_TRACK_BYTES = 30 * _MB

#: Lossy formats worth copying: HandBrake encoder name by ffprobe codec.
_COPY_ENCODERS = {
    "ac3": "copy:ac3", "eac3": "copy:eac3", "aac": "copy:aac", "mp3": "copy:mp3",
}
#: A copied track must not eat the budget of the picture.
_COPY_LIMIT_KBPS = 800


@dataclass(frozen=True, slots=True)
class SizeTarget:
    """The [size] table of a preset: exactly one of the first two is set."""

    movie_mb: int = 0
    mb_per_hour: int = 0
    min_video_kbps: int = 800
    max_video_kbps: int = 12000
    #: Bitrate of each audio track when the preset template encodes audio
    #: itself. 0: the program copies compact tracks and re-encodes the rest.
    audio_kbps: int = 0
    #: E-AC-3 bitrate for re-encoded 5.1 and 7.1 tracks.
    surround_kbps: int = 448

    def describe(self) -> str:
        if self.movie_mb:
            return f"about {human_size(self.movie_mb * _MB)} per movie"
        return f"about {human_size(self.mb_per_hour * _MB)} per hour"

    def bytes_for(self, duration: float) -> int:
        if self.movie_mb:
            return self.movie_mb * _MB
        return int(self.mb_per_hour * _MB * duration / 3600)


@dataclass(frozen=True, slots=True)
class AudioChoice:
    """How one audio track is stored."""

    encoder: str
    kbps: int
    mixdown: str = "none"


@dataclass(slots=True)
class SizePlan:
    video_kbps: int
    expected_bytes: int
    target_bytes: int
    #: HandBrake options to add after --audio; empty: the template has its own.
    audio_args: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def choose_audio(stream: Stream, target: SizeTarget) -> AudioChoice:
    if target.audio_kbps:
        return AudioChoice("template", target.audio_kbps)
    encoder = _COPY_ENCODERS.get(stream.codec)
    # Matroska often does not know the AAC/MP3 bitrate; 80 per channel is
    # already generous for them.
    kbps = (
        round(stream.bitrate / 1000) if stream.bitrate
        else 80 * max(stream.channels, 1)
    )
    if encoder and kbps <= _COPY_LIMIT_KBPS:
        return AudioChoice(encoder, kbps)
    if stream.channels == 1:
        return AudioChoice("eac3", 96, "mono")
    if stream.channels in (0, 2):
        return AudioChoice("eac3", 192, "stereo")
    return AudioChoice("eac3", target.surround_kbps, "5point1")


def plan_size(
    target: SizeTarget,
    duration: float,
    source_bytes: int,
    picture: Picture | None,
    selection: TrackSelection,
) -> SizePlan:
    choices = [choose_audio(stream, target) for stream in selection.audio]
    audio_kbps = sum(choice.kbps for choice in choices)
    extra_bytes = audio_kbps * 125 * duration
    for stream in selection.subtitles:
        if stream.size_bytes:
            extra_bytes += stream.size_bytes
        elif stream.is_bitmap:
            extra_bytes += _BITMAP_TRACK_BYTES

    wanted = target.bytes_for(duration)
    video = int((wanted * _USABLE - extra_bytes) / duration / 125)
    notes: list[str] = []
    if video < target.min_video_kbps:
        video = target.min_video_kbps
        notes.append(
            "! the target size is too small for this duration and set of "
            "tracks: the file will be larger"
        )
    video = min(video, target.max_video_kbps)

    source_kbps = _source_video_kbps(duration, source_bytes, picture, selection)
    if picture is None or picture.codec not in _MODERN_CODECS:
        source_kbps = int(source_kbps * _OLD_CODEC_SHARE)
    if 0 < source_kbps < video:
        video = max(source_kbps, _ABSOLUTE_MIN_KBPS)

    audio_args: list[str] = []
    if choices and not target.audio_kbps:
        audio_args = [
            "-E", ",".join(choice.encoder for choice in choices),
            "-B", ",".join(str(choice.kbps) for choice in choices),
            "--mixdown", ",".join(choice.mixdown for choice in choices),
        ]
        converted = [
            f"#{stream.handbrake_number} {stream.codec}"
            for stream, choice in zip(selection.audio, choices, strict=True)
            if choice.encoder == "eac3"
        ]
        if converted:
            notes.append(f"audio {', '.join(converted)} becomes E-AC-3")
    expected = int((video * 125 * duration + extra_bytes) / _USABLE)
    return SizePlan(video, expected, wanted, audio_args, notes)


def _source_video_kbps(
    duration: float,
    source_bytes: int,
    picture: Picture | None,
    selection: TrackSelection,
) -> int:
    if picture is not None and picture.bitrate:
        return picture.bitrate // 1000
    # The whole file without the known audio: an upper bound, never too low.
    audio = sum(stream.bitrate or 0 for stream in selection.audio)
    return max(0, int((source_bytes * 8 / duration - audio) / 1000))

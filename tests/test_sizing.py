"""Presets with a known file size: the bitrate arithmetic."""

from __future__ import annotations

import pytest

from vidforge.picture import Picture
from vidforge.presets.model import PresetError
from vidforge.presets.registry import BUILTIN_DIR, load_registry, parse_preset
from vidforge.sizing import SizeTarget, choose_audio, plan_size
from vidforge.tracks import Stream, TrackSelection

MB = 1024 * 1024
GB = 1024 * MB
HOUR = 3600.0
BLURAY = Picture(codec="h264", width=1920, height=1080, bitrate=28_000_000)


def audio(codec: str, channels: int, bitrate: int | None = None, n: int = 0) -> Stream:
    return Stream(n, "audio", codec, channels=channels, bitrate=bitrate)


def tracks(*streams: Stream, subtitles: tuple[Stream, ...] = ()) -> TrackSelection:
    return TrackSelection(audio=list(streams), subtitles=list(subtitles))


def preset_size(preset_id: str) -> SizeTarget:
    size = load_registry([BUILTIN_DIR]).get(preset_id).size
    assert size is not None
    return size


@pytest.mark.parametrize("hours", [1.4, 2.0, 2.6])
@pytest.mark.parametrize(
    "preset_id,gb", [("movie-1080p-4gb", 4), ("movie-1080p-2gb", 2),
                     ("movie-720p-1gb", 1)]
)
def test_movie_lands_on_its_size_whatever_the_length(preset_id, gb, hours) -> None:
    selection = tracks(audio("dts", 6, 1_509_000), audio("ac3", 6, 448_000, 1))
    plan = plan_size(
        preset_size(preset_id), hours * HOUR, 30 * GB, BLURAY, selection
    )
    assert plan.expected_bytes == pytest.approx(gb * GB, rel=0.01)
    assert not any(note.startswith("!") for note in plan.notes)


def test_series_size_follows_the_length() -> None:
    size = preset_size("series-1080p")
    selection = tracks(audio("ac3", 6, 448_000))
    short = plan_size(size, 22 * 60, 4 * GB, BLURAY, selection)
    long = plan_size(size, 44 * 60, 8 * GB, BLURAY, selection)
    assert long.expected_bytes == pytest.approx(2 * short.expected_bytes, rel=0.01)
    assert long.video_kbps == pytest.approx(short.video_kbps, rel=0.01)


def test_bitmap_subtitles_are_counted() -> None:
    size = preset_size("movie-1080p-2gb")
    pgs = Stream(0, "subtitle", "hdmv_pgs_subtitle", size_bytes=200 * MB)
    without = plan_size(size, 2 * HOUR, 30 * GB, BLURAY, tracks())
    with_pgs = plan_size(size, 2 * HOUR, 30 * GB, BLURAY, tracks(subtitles=(pgs,)))
    assert with_pgs.video_kbps < without.video_kbps
    assert with_pgs.expected_bytes == pytest.approx(2 * GB, rel=0.01)


def test_source_is_never_inflated() -> None:
    """A 700 MB rip must not become 4 GB of the same picture."""
    old = Picture(codec="mpeg4", width=720, height=400, bitrate=900_000)
    plan = plan_size(
        preset_size("movie-1080p-4gb"), 1.5 * HOUR, 700 * MB, old,
        tracks(audio("mp3", 2, 128_000)),
    )
    assert plan.video_kbps == 630
    assert plan.expected_bytes < 700 * MB


def test_unknown_source_bitrate_is_estimated_from_the_file() -> None:
    hevc = Picture(codec="hevc", width=1920, height=1080)
    plan = plan_size(
        preset_size("movie-1080p-4gb"), HOUR, 1 * GB, hevc,
        tracks(audio("aac", 2)),
    )
    assert plan.video_kbps < 2400  # 1 GB per hour is 2386 kbit/s in total


def test_very_long_movie_keeps_a_watchable_bitrate() -> None:
    size = preset_size("movie-1080p-2gb")
    plan = plan_size(size, 8 * HOUR, 60 * GB, BLURAY, tracks(audio("ac3", 6, 640_000)))
    assert plan.video_kbps == size.min_video_kbps
    assert plan.expected_bytes > 2 * GB
    assert any("larger" in note for note in plan.notes)


def test_short_clip_does_not_get_an_absurd_bitrate() -> None:
    size = preset_size("movie-1080p-4gb")
    plan = plan_size(size, 300, 5 * GB, None, tracks())
    assert plan.video_kbps == size.max_video_kbps


@pytest.mark.parametrize(
    "stream,encoder,kbps",
    [
        (audio("ac3", 6, 448_000), "copy:ac3", 448),
        (audio("aac", 2), "copy:aac", 160),
        (audio("truehd", 8), "eac3", 448),
        (audio("dts", 6, 1_509_000), "eac3", 448),
        (audio("flac", 2), "eac3", 192),
        (audio("pcm_s16le", 1), "eac3", 96),
        (audio("eac3", 8, 1_664_000), "eac3", 448),
    ],
)
def test_audio_choice(stream: Stream, encoder: str, kbps: int) -> None:
    choice = choose_audio(stream, SizeTarget(movie_mb=1))
    assert (choice.encoder, choice.kbps) == (encoder, kbps)


def test_audio_arguments_are_listed_per_track() -> None:
    plan = plan_size(
        preset_size("movie-1080p-4gb"), HOUR, 30 * GB, BLURAY,
        tracks(audio("dts", 6, 1_509_000), audio("ac3", 2, 192_000, 1)),
    )
    assert plan.audio_args == [
        "-E", "eac3,copy:ac3", "-B", "448,192", "--mixdown", "5point1,none",
    ]


# ------------------------------------------------------------ the preset file


def sized(size: dict, bitrate: str = "{video_kbps}") -> dict:
    return {
        "id": "t", "name": "T", "engine": "ffmpeg", "size": size,
        "pass": [{"args": ["-i", "{input}", "{maps}", "-b:v", bitrate, "{output}"]}],
    }


@pytest.mark.parametrize(
    "data,message",
    [
        (sized({}), "either"),
        (sized({"movie_mb": 1, "mb_per_hour": 1}), "either"),
        (sized({"movie_mb": "4GB"}), "whole number"),
        (sized({"movie_gb": 4}), "unknown field"),
        (sized({"movie_mb": 9, "min_video_kbps": 9, "max_video_kbps": 1}), "below"),
        (sized({"movie_mb": 9}, bitrate="2000k"), "together"),
        (sized({"movie_mb": 9}), "audio_kbps"),
    ],
)
def test_broken_size_table_is_rejected(data: dict, message: str) -> None:
    with pytest.raises(PresetError, match=message):
        parse_preset(data, "test")

"""Выбор дорожек и их превращение в аргументы движков."""

from __future__ import annotations

import argparse
from pathlib import Path

import pytest

from vidforge.cli import apply_track_flags, build_parser, replace_runtime_flags
from vidforge.config import EncodeConfig, SaveMode
from vidforge.journal import RunLock
from vidforge.presets.model import PresetError, Substitutions, expand, validate_args
from vidforge.presets.registry import BUILTIN_DIR, load_registry, parse_preset
from vidforge.tracks import (
    ExternalSubtitle,
    SourceTracks,
    Stream,
    SubtitleMode,
    TrackPolicy,
    find_external_subtitles,
    normalize_language,
    parse_languages,
    render_ffmpeg,
    render_handbrake,
    select_tracks,
    streams_from_ffprobe,
)


def audio(pos, lang, channels=2, title="", default=False, commentary=False):
    return Stream(
        pos, "audio", "ac3", lang, title, channels, default, False, commentary
    )


def sub(pos, lang, codec="subrip", forced=False, title=""):
    return Stream(pos, "subtitle", codec, lang, title, 0, False, forced, False)


#: Типичный рип: английский 5.1, русский дубляж, комментарий; субтитры
#: русские forced-надписи, русские полные, английские PGS.
FILM = SourceTracks(
    audio=(
        audio(0, "eng", 6, default=True),
        audio(1, "rus", 2),
        audio(2, "eng", 2, title="Director's Commentary", commentary=True),
    ),
    subtitles=(
        sub(0, "rus", forced=True, title="Надписи"),
        sub(1, "rus"),
        sub(2, "eng", codec="hdmv_pgs_subtitle"),
    ),
)


# ---------------------------------------------------------------- языки


def test_language_aliases() -> None:
    assert normalize_language("ru") == "rus"
    assert normalize_language("Russian") == "rus"
    assert normalize_language("deu") == "ger"
    assert normalize_language(None) == "und"
    assert parse_languages("ru, en;jpn") == ("rus", "eng", "jpn")
    assert parse_languages("all") == ()


def test_ffprobe_json_is_parsed() -> None:
    data = {"streams": [
        {"codec_type": "video", "closed_captions": 1},
        {"codec_type": "audio", "codec_name": "aac", "channels": 2,
         "tags": {"language": "rus", "title": "Дубляж"},
         "disposition": {"default": 1}},
        {"codec_type": "audio", "codec_name": "ac3",
         "tags": {"LANGUAGE": "eng", "title": "Commentary"}},
        {"codec_type": "subtitle", "codec_name": "subrip",
         "tags": {"language": "rus"}, "disposition": {"forced": 1}},
    ]}
    tracks = streams_from_ffprobe(data)
    assert tracks.closed_captions
    assert [s.language for s in tracks.audio] == ["rus", "eng"]
    assert tracks.audio[0].default and not tracks.audio[0].commentary
    assert tracks.audio[1].commentary
    assert tracks.subtitles[0].forced and tracks.subtitles[0].position == 0


# ----------------------------------------------------------------- звук


def test_all_audio_without_commentary_by_default() -> None:
    picked = select_tracks(TrackPolicy(), FILM).audio
    assert [s.position for s in picked] == [0, 1]


def test_commentary_kept_on_request() -> None:
    picked = select_tracks(TrackPolicy(drop_commentary=False), FILM).audio
    assert len(picked) == 3


def test_audio_language_order_is_respected() -> None:
    picked = select_tracks(TrackPolicy(audio_languages=("rus", "eng")), FILM).audio
    assert [s.language for s in picked] == ["rus", "eng"]


def test_missing_audio_language_falls_back_with_a_note() -> None:
    selection = select_tracks(TrackPolicy(audio_languages=("jpn",)), FILM)
    assert [s.position for s in selection.audio] == [0]
    assert any("jpn" in note for note in selection.notes)


def test_audio_limit_prefers_default_track() -> None:
    selection = select_tracks(TrackPolicy(audio_limit=1), FILM)
    assert [s.position for s in selection.audio] == [0]
    policy = TrackPolicy(audio_limit=1, audio_languages=("rus",))
    selection = select_tracks(policy, FILM)
    assert [s.position for s in selection.audio] == [1]


# ------------------------------------------------------------- субтитры


def test_soft_in_mp4_skips_pgs_with_a_note() -> None:
    selection = select_tracks(TrackPolicy(), FILM, container="mp4")
    assert [s.position for s in selection.subtitles] == [0, 1]
    assert any("PGS" in note for note in selection.notes)


def test_soft_in_mkv_keeps_pgs() -> None:
    selection = select_tracks(TrackPolicy(), FILM, container="mkv")
    assert len(selection.subtitles) == 3


def test_burn_prefers_full_track_over_forced() -> None:
    policy = TrackPolicy(subtitles=SubtitleMode.BURN, subtitle_languages=("rus",))
    burned = select_tracks(policy, FILM).burned
    assert isinstance(burned, Stream) and burned.position == 1


def test_burn_prefers_external_file(tmp_path: Path) -> None:
    external = [ExternalSubtitle(tmp_path / "film.rus.ass", "rus")]
    policy = TrackPolicy(subtitles=SubtitleMode.BURN, subtitle_languages=("rus",))
    burned = select_tracks(policy, FILM, external).burned
    assert isinstance(burned, ExternalSubtitle)


def test_burn_with_nothing_to_burn_says_so() -> None:
    policy = TrackPolicy(subtitles=SubtitleMode.BURN, subtitle_languages=("jpn",))
    selection = select_tracks(policy, FILM)
    assert selection.burned is None
    assert any("прожигать нечего" in note for note in selection.notes)


def test_without_ffprobe_selection_is_unknown() -> None:
    selection = select_tracks(TrackPolicy(), None)
    assert selection.unknown


# -------------------------------------------------------- внешние файлы


def test_external_subtitles_are_found(tmp_path: Path) -> None:
    video = tmp_path / "Фильм, часть 1.mkv"
    video.write_bytes(b"")
    (tmp_path / "Фильм, часть 1.srt").write_text("1")
    (tmp_path / "Фильм, часть 1.rus.forced.ass").write_text("1")
    (tmp_path / "Subs").mkdir()
    (tmp_path / "Subs" / "Фильм, часть 1.en.srt").write_text("1")
    (tmp_path / "Другой фильм.srt").write_text("1")

    found = {e.path.name: e for e in find_external_subtitles(video)}
    assert set(found) == {
        "Фильм, часть 1.srt",
        "Фильм, часть 1.rus.forced.ass",
        "Фильм, часть 1.en.srt",
    }
    assert found["Фильм, часть 1.srt"].language == "und"
    assert found["Фильм, часть 1.rus.forced.ass"].forced
    assert found["Фильм, часть 1.rus.forced.ass"].format == "ssa"
    assert found["Фильм, часть 1.en.srt"].language == "eng"


# ------------------------------------------------------------- HandBrake


def test_handbrake_audio_and_soft_subs(tmp_path: Path) -> None:
    selection = select_tracks(TrackPolicy(audio_languages=("rus",)), FILM)
    args = render_handbrake(selection, tmp_path)
    assert args["{audio}"] == ["--audio", "2"]
    assert args["{subtitles}"] == ["--subtitle", "1,2"]


def test_handbrake_burns_internal_track(tmp_path: Path) -> None:
    policy = TrackPolicy(subtitles=SubtitleMode.BURN, subtitle_languages=("rus",))
    args = render_handbrake(select_tracks(policy, FILM), tmp_path)
    assert args["{subtitles}"] == ["--subtitle", "2", "--subtitle-burned"]


def test_handbrake_burns_external_file_via_safe_link(tmp_path: Path) -> None:
    media = tmp_path / "media"
    media.mkdir()
    sub_file = media / "Фильм, 1.rus.srt"
    sub_file.write_text("1\n00:00:01,000 --> 00:00:02,000\nПривет\n")
    links = tmp_path / "links"
    links.mkdir()
    policy = TrackPolicy(subtitles=SubtitleMode.BURN)
    selection = select_tracks(policy, FILM, [ExternalSubtitle(sub_file, "rus")])
    args = render_handbrake(selection, links)["{subtitles}"]
    link = Path(args[args.index("--srt-file") + 1])
    assert "," not in link.name and link.read_text().endswith("Привет\n")
    assert "--srt-burn" in args and args[args.index("--srt-lang") + 1] == "rus"


def test_handbrake_forced_mode_keeps_old_behaviour(tmp_path: Path) -> None:
    selection = select_tracks(TrackPolicy(subtitles=SubtitleMode.FORCED), FILM)
    args = render_handbrake(selection, tmp_path)
    assert args["{subtitles}"] == ["--subtitle", "scan", "-F", "--subtitle-burned"]


def test_handbrake_without_ffprobe_takes_everything(tmp_path: Path) -> None:
    args = render_handbrake(select_tracks(TrackPolicy(), None), tmp_path)
    assert args["{audio}"][1].startswith("1,2,3")


# ---------------------------------------------------------------- ffmpeg


def test_ffmpeg_maps_chosen_streams(tmp_path: Path) -> None:
    selection = select_tracks(TrackPolicy(audio_languages=("rus",)), FILM)
    splices, burn = render_ffmpeg(selection, tmp_path / "f.mkv", tmp_path)
    assert splices["{maps}"] == [
        "-map", "0:V:0", "-map", "0:a:1",
        "-map", "0:s:0", "-map", "0:s:1", "-c:s", "mov_text",
    ]
    assert burn == ""


def test_ffmpeg_burn_uses_safe_link_to_source(tmp_path: Path) -> None:
    source = tmp_path / "Фильм: [1], 'режиссёрская'.mkv"
    source.write_bytes(b"")
    links = tmp_path / "links"
    links.mkdir()
    policy = TrackPolicy(subtitles=SubtitleMode.BURN, subtitle_languages=("rus",))
    _, burn = render_ffmpeg(select_tracks(policy, FILM), source, links)
    assert burn == f",subtitles=filename={links / 'source.mkv'}:si=1"


def test_ffmpeg_refuses_to_burn_pgs(tmp_path: Path) -> None:
    policy = TrackPolicy(subtitles=SubtitleMode.BURN, subtitle_languages=("eng",))
    selection = select_tracks(policy, FILM)
    _, burn = render_ffmpeg(selection, tmp_path / "f.mkv", tmp_path)
    assert burn == "" and any("PGS" in note for note in selection.notes)


# --------------------------------------------------------------- пресеты


def test_splice_placeholders_expand_into_several_args(tmp_path: Path) -> None:
    values = Substitutions(
        input=tmp_path / "in {output}.mkv",
        output=tmp_path / "out.mp4",
        passlog=tmp_path / "log",
        workdir=tmp_path,
        threads=2,
        splices={"{audio}": ["--audio", "2,1"], "{subtitles}": []},
        burn=",subtitles=filename=x",
    )
    args = ("-i", "{input}", "{audio}", "{subtitles}", "-vf", "scale=1{burn}")
    assert expand(args, values) == [
        "-i", str(tmp_path / "in {output}.mkv"),  # подстановка не повторяется
        "--audio", "2,1",
        "-vf", "scale=1,subtitles=filename=x",
    ]


def test_splice_placeholder_must_stand_alone() -> None:
    with pytest.raises(PresetError):
        validate_args(("--x={audio}",), "тест")


def test_track_fields_are_read_from_preset() -> None:
    preset = parse_preset(
        {
            "id": "t", "name": "t", "engine": "ffmpeg",
            "subtitles": "burn", "audio_languages": ["ru", "en"],
            "subtitle_languages": "ru", "audio_limit": 1,
            "pass": [{"args": ["-i", "{input}", "{maps}", "{output}"]}],
        },
        "тест",
    )
    assert preset.supports_tracks
    assert preset.tracks.subtitles is SubtitleMode.BURN
    assert preset.tracks.audio_languages == ("rus", "eng")
    assert preset.tracks.subtitle_languages == ("rus",)
    assert preset.tracks.audio_limit == 1


def test_bad_subtitle_mode_is_rejected() -> None:
    with pytest.raises(PresetError):
        parse_preset(
            {"id": "t", "name": "t", "engine": "ffmpeg", "subtitles": "maybe",
             "pass": [{"args": ["-i", "{input}", "{output}"]}]},
            "тест",
        )


def test_every_builtin_preset_supports_tracks() -> None:
    for preset in load_registry([BUILTIN_DIR]).presets:
        assert preset.supports_tracks, preset.id


# ------------------------------------------------------------------- CLI


def _args(*argv: str) -> argparse.Namespace:
    return build_parser().parse_args(list(argv))


def test_flags_override_preset_policy() -> None:
    base = TrackPolicy(audio_languages=("eng",))
    policy = apply_track_flags(
        base, _args("--audio-lang", "ru,en", "--subs", "burn", "--sub-lang", "ru",
                    "--keep-commentary")
    )
    assert policy.audio_languages == ("rus", "eng")
    assert policy.subtitles is SubtitleMode.BURN
    assert policy.subtitle_languages == ("rus",)
    assert not policy.drop_commentary
    assert apply_track_flags(base, _args()) is base


def test_jobs_flag_with_wizard_recomputes_threads(tmp_path: Path) -> None:
    preset = load_registry([BUILTIN_DIR]).get("vhs-320p")
    config = EncodeConfig(
        tmp_path, preset, SaveMode.SEPARATE, jobs=1, threads_per_job=64
    )
    changed = replace_runtime_flags(config, _args("--jobs", "4"))
    assert changed.jobs == 4
    assert changed.threads_per_job != 64


def test_run_lock_is_exclusive(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    first = RunLock.acquire(tmp_path / "out")
    assert first is not None
    assert RunLock.acquire(tmp_path / "out") is None
    assert RunLock.acquire(tmp_path / "other") is not None
    first.release()
    assert RunLock.acquire(tmp_path / "out") is not None

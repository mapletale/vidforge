"""Track selection and turning it into engine arguments."""

from __future__ import annotations

import argparse
import shutil
from pathlib import Path

import pytest

from vidforge.cli import apply_track_flags, build_parser, replace_runtime_flags
from vidforge.config import EncodeConfig, SaveMode
from vidforge.journal import RunLock
from vidforge.presets.model import PresetError, Substitutions, expand, validate_args
from vidforge.presets.registry import BUILTIN_DIR, load_registry, parse_preset
from vidforge.subconv import make_styled_ass
from vidforge.tracks import (
    ExternalSubtitle,
    SourceTracks,
    Stream,
    SubtitleMode,
    SubtitleStyle,
    TrackPick,
    TrackPolicy,
    find_external_subtitles,
    normalize_language,
    parse_color,
    parse_languages,
    parse_size,
    render_ffmpeg,
    render_handbrake,
    restyle_ass,
    select_tracks,
    streams_from_ffprobe,
)


def audio(pos, lang, channels=2, title="", default=False, commentary=False):
    return Stream(
        pos, "audio", "ac3", lang, title, channels, default, False, commentary
    )


def sub(pos, lang, codec="subrip", forced=False, title=""):
    return Stream(pos, "subtitle", codec, lang, title, 0, False, forced, False)


#: A typical rip: English 5.1, Russian dub, commentary; subtitles are
#: Russian forced captions, Russian full, English PGS.
FILM = SourceTracks(
    audio=(
        audio(0, "eng", 6, default=True),
        audio(1, "rus", 2),
        audio(2, "eng", 2, title="Director's Commentary", commentary=True),
    ),
    subtitles=(
        sub(0, "rus", forced=True, title="Signs"),
        sub(1, "rus"),
        sub(2, "eng", codec="hdmv_pgs_subtitle"),
    ),
)


# ---------------------------------------------------------------- languages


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
         "tags": {"language": "rus", "title": "Dub"},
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


# ----------------------------------------------------------------- audio


def test_every_audio_track_by_default() -> None:
    picked = select_tracks(TrackPolicy(), FILM).audio
    assert [s.position for s in picked] == [0, 1, 2]


def test_commentary_dropped_on_request() -> None:
    picked = select_tracks(TrackPolicy(drop_commentary=True), FILM).audio
    assert [s.position for s in picked] == [0, 1]


def test_audio_language_order_is_respected() -> None:
    policy = TrackPolicy(audio_languages=("rus", "eng"), drop_commentary=True)
    picked = select_tracks(policy, FILM).audio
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


# ------------------------------------------------------------- subtitles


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
    assert any("nothing to burn" in note for note in selection.notes)


def test_without_ffprobe_selection_is_unknown() -> None:
    selection = select_tracks(TrackPolicy(), None)
    assert selection.unknown


# -------------------------------------------------------- external files


def test_external_subtitles_are_found(tmp_path: Path) -> None:
    video = tmp_path / "Movie, part 1.mkv"
    video.write_bytes(b"")
    (tmp_path / "Movie, part 1.srt").write_text("1")
    (tmp_path / "Movie, part 1.rus.forced.ass").write_text("1")
    (tmp_path / "Subs").mkdir()
    (tmp_path / "Subs" / "Movie, part 1.en.srt").write_text("1")
    (tmp_path / "Another movie.srt").write_text("1")

    found = {e.path.name: e for e in find_external_subtitles(video)}
    assert set(found) == {
        "Movie, part 1.srt",
        "Movie, part 1.rus.forced.ass",
        "Movie, part 1.en.srt",
    }
    assert found["Movie, part 1.srt"].language == "und"
    assert found["Movie, part 1.rus.forced.ass"].forced
    assert found["Movie, part 1.rus.forced.ass"].format == "ssa"
    assert found["Movie, part 1.en.srt"].language == "eng"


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
    sub_file = media / "Movie, 1.rus.srt"
    sub_file.write_text("1\n00:00:01,000 --> 00:00:02,000\nHello\n")
    links = tmp_path / "links"
    links.mkdir()
    policy = TrackPolicy(subtitles=SubtitleMode.BURN)
    selection = select_tracks(policy, FILM, [ExternalSubtitle(sub_file, "rus")])
    args = render_handbrake(selection, links)["{subtitles}"]
    link = Path(args[args.index("--srt-file") + 1])
    assert "," not in link.name and link.read_text().endswith("Hello\n")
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
        "-map", "0:s:0", "-map", "0:s:1",
        "-c:s:0", "mov_text", "-c:s:1", "mov_text",
    ]
    assert burn == ""


def test_ffmpeg_burn_uses_safe_link_to_source(tmp_path: Path) -> None:
    source = tmp_path / "Movie: [1], 'director's cut'.mkv"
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


# --------------------------------------------------------------- presets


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
        "-i", str(tmp_path / "in {output}.mkv"),  # substitution is not repeated
        "--audio", "2,1",
        "-vf", "scale=1,subtitles=filename=x",
    ]


def test_splice_placeholder_must_stand_alone() -> None:
    with pytest.raises(PresetError):
        validate_args(("--x={audio}",), "test")


def test_track_fields_are_read_from_preset() -> None:
    preset = parse_preset(
        {
            "id": "t", "name": "t", "engine": "ffmpeg",
            "subtitles": "burn", "audio_languages": ["ru", "en"],
            "subtitle_languages": "ru", "audio_limit": 1,
            "pass": [{"args": ["-i", "{input}", "{maps}", "{output}"]}],
        },
        "test",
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
            "test",
        )


def test_every_builtin_preset_supports_tracks() -> None:
    for preset in load_registry([BUILTIN_DIR]).presets:
        # A stream has exactly one audio track and no subtitle tracks, also
        # when "All tracks" is chosen in the wizard.
        if preset.id == "twitch-push":
            assert preset.fixed_tracks == (1, 0)
            continue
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


# ----------------------------------------------- choosing specific tracks


def test_pick_by_example_finds_same_track_in_other_file() -> None:
    # Another episode has a different order, but the same Russian full subtitles.
    other = SourceTracks(
        audio=(audio(0, "rus", 2), audio(1, "eng", 6)),
        subtitles=(sub(0, "eng"), sub(1, "rus"), sub(2, "rus", forced=True,
                                                     title="Signs")),
    )
    pick = TrackPick.of(FILM.subtitles[1])  # rus, full
    assert pick.match(other.subtitles).position == 1
    forced = TrackPick.of(FILM.subtitles[0])
    assert forced.match(other.subtitles).position == 2


def test_audio_picks_override_languages() -> None:
    policy = TrackPolicy(
        audio_languages=("eng",),
        audio_picks=(TrackPick.of(FILM.audio[1]),),
    )
    assert [s.position for s in select_tracks(policy, FILM).audio] == [1]


def test_position_pick_from_flag() -> None:
    policy = TrackPolicy(
        subtitles=SubtitleMode.BURN,
        subtitle_picks=(TrackPick("subtitle", position=2),),
    )
    burned = select_tracks(policy, FILM).burned
    assert isinstance(burned, Stream) and burned.is_bitmap


def test_external_pick_matches_by_name_tail(tmp_path: Path) -> None:
    first = ExternalSubtitle(tmp_path / "S01E01.rus.srt", "rus", tail=".rus.srt")
    second = ExternalSubtitle(tmp_path / "S01E02.rus.srt", "rus", tail=".rus.srt")
    policy = TrackPolicy(
        subtitles=SubtitleMode.BURN, subtitle_picks=(TrackPick.of(first),)
    )
    assert select_tracks(policy, FILM, [second]).burned == second


def test_missing_pick_falls_back_with_a_note() -> None:
    policy = TrackPolicy(
        subtitles=SubtitleMode.BURN,
        subtitle_languages=("rus",),
        subtitle_picks=(TrackPick("subtitle", language="jpn"),),
    )
    selection = select_tracks(policy, FILM)
    assert selection.burned is not None
    assert any("jpn" in note for note in selection.notes)


# ------------------------------------------------------------------ style


SRT_AS_ASS = """[Script Info]
ScriptType: v4.00+
PlayResX: 384
PlayResY: 288

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, \
BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, \
BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Arial,16,&Hffffff,&Hffffff,&H0,&H0,0,0,0,0,100,100,0,0,1,1,0,2,10,10,10,0

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,Hello, world
"""


def _style_line(text: str) -> list[str]:
    line = next(x for x in text.splitlines() if x.startswith("Style:"))
    return line[6:].split(",")


def test_colours_and_sizes_parse() -> None:
    assert parse_color("yellow") == "FFFF00"
    assert parse_color(" Yellow ") == "FFFF00"
    assert parse_color("#ffd000") == "FFD000"
    assert SubtitleStyle(color="FFD000").ass_colour == "&H0000D0FF"
    assert parse_size("large") == 60 and parse_size("52") == 52
    for bad in ("purple-ish", "#12345"):
        with pytest.raises(ValueError):
            parse_color(bad)
    with pytest.raises(ValueError):
        parse_size("huge")


def test_restyle_plain_srt_sets_everything() -> None:
    style = SubtitleStyle(color="FFFF00", font="DejaVu Sans", size=60)
    values = _style_line(restyle_ass(SRT_AS_ASS, style, plain=True))
    assert values[1] == "DejaVu Sans"
    assert values[2] == "24"  # 60px for 720 lines -> 24 for PlayResY 288
    assert values[3] == "&H0000FFFF"
    assert values[15] == "1" and int(values[16]) >= 1  # outline
    assert "Hello, world" in restyle_ass(SRT_AS_ASS, style, plain=True)


def test_restyle_real_ass_keeps_layout() -> None:
    style = SubtitleStyle(color="FFFF00", font="", size=60)
    values = _style_line(restyle_ass(SRT_AS_ASS, style, plain=False))
    assert values[1] == "Arial" and values[2] == "16"
    assert values[3] == "&H0000FFFF"


def test_style_is_read_from_preset() -> None:
    preset = parse_preset(
        {
            "id": "t", "name": "t", "engine": "ffmpeg", "subtitles": "burn",
            "subtitle_style": {"color": "white", "font": "Arial", "size": "small"},
            "pass": [{"args": ["-i", "{input}", "{maps}", "{output}"]}],
        },
        "test",
    )
    assert preset.tracks.style == SubtitleStyle("FFFFFF", "Arial", 40)


def test_builtin_burn_presets_are_yellow() -> None:
    registry = load_registry([BUILTIN_DIR])
    for preset_id in ("firehd8-film-h265-burn", "tv-film-h264-burn"):
        style = registry.get(preset_id).tracks.style
        assert style is not None and style.color == "FFFF00"


def test_style_and_track_flags() -> None:
    policy = apply_track_flags(
        TrackPolicy(),
        _args("--sub-track", "2", "--audio-track", "2,1",
              "--sub-color", "white", "--sub-size", "large"),
    )
    assert [p.position for p in policy.audio_picks] == [1, 0]
    assert policy.subtitle_picks[0].position == 1
    assert policy.style == SubtitleStyle("FFFFFF", "", 60)
    yellow = TrackPolicy(style=SubtitleStyle())
    assert apply_track_flags(yellow, _args("--sub-color", "none")).style is None
    with pytest.raises(ValueError):
        apply_track_flags(TrackPolicy(), _args("--sub-track", "0"))


#: A Cyrillic phrase: legacy .srt files with it are often saved in cp1251.
LEGACY_TEXT = "\u0416\u0451\u043b\u0442\u044b\u0439 \u0442\u0435\u043a\u0441\u0442"


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
def test_cp1251_srt_becomes_yellow_ass(tmp_path: Path) -> None:
    srt = tmp_path / "Movie.rus.srt"
    srt.write_bytes(
        f"1\n00:00:01,000 --> 00:00:02,000\n{LEGACY_TEXT}\n".encode("cp1251")
    )
    out = tmp_path / "styled.ass"
    problem = make_styled_ass(
        ExternalSubtitle(srt, "rus"), tmp_path / "video.mkv", out,
        SubtitleStyle(color="FFFF00", font="DejaVu Sans", size=48),
    )
    assert problem is None
    text = out.read_text(encoding="utf-8")
    assert LEGACY_TEXT in text
    assert _style_line(text)[3] == "&H0000FFFF"


def test_graphic_subtitles_are_not_restyled(tmp_path: Path) -> None:
    pgs = sub(2, "eng", codec="hdmv_pgs_subtitle")
    problem = make_styled_ass(
        pgs, tmp_path / "video.mkv", tmp_path / "x.ass", SubtitleStyle()
    )
    assert problem and "graphic subtitles" in problem


# ------------------------------------------------------ archive presets


def _archive(preset_id: str):
    return load_registry([BUILTIN_DIR]).get(preset_id)


def test_archive_presets_load_and_take_everything() -> None:
    mkv, mp4 = _archive("archive-mkv-h265"), _archive("archive-mp4-h265")
    for preset in (mkv, mp4):
        assert preset.copies_audio and preset.takes_inputs
        assert preset.tracks == TrackPolicy()
    assert mkv.container == "mkv" and mp4.container == "mp4"
    assert mkv.output_name("Movie", True) == "Movie_AMKV.mkv"


def test_mkv_keeps_every_track_as_is(tmp_path: Path) -> None:
    selection = select_tracks(TrackPolicy(), FILM, container="mkv")
    splices, _ = render_ffmpeg(
        selection, tmp_path / "f.mkv", tmp_path, "mkv",
        copy_audio=True, extra_inputs=True,
    )
    assert splices["{inputs}"] == []
    assert splices["{maps}"] == [
        "-map", "0:V:0", "-map", "0:a:0", "-map", "0:a:1", "-map", "0:a:2",
        "-map", "0:s:0", "-map", "0:s:1", "-map", "0:s:2",
        "-map", "0:t?",
        "-c:s:0", "copy", "-c:s:1", "copy", "-c:s:2", "copy",
    ]
    assert not selection.notes


def test_mp4_reencodes_only_audio_it_cannot_hold(tmp_path: Path) -> None:
    source = SourceTracks(audio=(
        Stream(0, "audio", "truehd", "eng", channels=8),
        Stream(1, "audio", "ac3", "rus", channels=6),
        Stream(2, "audio", "pcm_s16le", "jpn", channels=2),
        Stream(3, "audio", "vorbis", "ger", channels=2),
    ))
    selection = select_tracks(TrackPolicy(subtitles=SubtitleMode.NONE), source)
    splices, _ = render_ffmpeg(
        selection, tmp_path / "f.mkv", tmp_path, "mp4", copy_audio=True
    )
    maps = splices["{maps}"]
    assert maps[maps.index("-c:a:0") + 1] == "aac"
    assert maps[maps.index("-b:a:0") + 1] == "512k"
    assert "-c:a:1" not in maps
    assert maps[maps.index("-c:a:2") + 1] == "flac"
    assert maps[maps.index("-c:a:3") + 1] == "eac3"
    assert any("re-encoded" in note for note in selection.notes)


def test_mp4_without_copy_leaves_audio_to_the_preset(tmp_path: Path) -> None:
    source = SourceTracks(audio=(Stream(0, "audio", "truehd", "eng", channels=8),))
    selection = select_tracks(TrackPolicy(subtitles=SubtitleMode.NONE), source)
    splices, _ = render_ffmpeg(selection, tmp_path / "f.mkv", tmp_path, "mp4")
    assert splices["{maps}"] == ["-map", "0:V:0", "-map", "0:a:0"]


def test_mp4_skips_bitmap_subtitles_with_a_hint(tmp_path: Path) -> None:
    selection = select_tracks(TrackPolicy(), FILM, container="mp4")
    assert [s.position for s in selection.subtitles] == [0, 1]
    assert any("archive-mkv-h265" in note for note in selection.notes)


def test_external_subtitles_become_tracks(tmp_path: Path) -> None:
    video = tmp_path / "Movie.mkv"
    video.write_bytes(b"")
    srt = "1\n00:00:01,000 --> 00:00:02,000\nПривет\n"
    (tmp_path / "Movie.rus.srt").write_bytes(srt.encode("cp1251"))
    (tmp_path / "Movie.eng.forced.ass").write_text("[Script Info]\n", encoding="utf-8")
    links = tmp_path / "links"
    links.mkdir()
    external = find_external_subtitles(video)
    selection = select_tracks(
        TrackPolicy(), SourceTracks(subtitles=(sub(0, "eng"),)), external, "mkv"
    )
    splices, _ = render_ffmpeg(
        selection, video, links, "mkv", copy_audio=True, extra_inputs=True
    )
    inputs = splices["{inputs}"]
    assert inputs.count("-i") == 2
    # Only the cp1251 .srt gets a charset hint, right before its own -i.
    hint = inputs.index("-sub_charenc")
    assert inputs[hint + 1 : hint + 3] == ["CP1251", "-i"]
    assert inputs[hint + 3].endswith(".srt") and inputs.count("-sub_charenc") == 1
    maps = splices["{maps}"]
    assert "1:s:0" in maps and "2:s:0" in maps
    srt_out = 1 + [e.format for e in selection.external].index("srt")
    ass_out = 1 + [e.format for e in selection.external].index("ssa")
    assert maps[maps.index(f"-c:s:{srt_out}") + 1] == "srt"
    assert maps[maps.index(f"-c:s:{ass_out}") + 1] == "ass"
    assert maps[maps.index(f"-disposition:s:{ass_out}") + 1] == "forced"
    assert "language=rus" in maps
    assert not selection.notes


def test_external_subtitles_need_inputs_placeholder(tmp_path: Path) -> None:
    video = tmp_path / "Movie.mkv"
    video.write_bytes(b"")
    (tmp_path / "Movie.rus.srt").write_text("", encoding="utf-8")
    selection = select_tracks(
        TrackPolicy(), SourceTracks(), find_external_subtitles(video), "mp4"
    )
    splices, _ = render_ffmpeg(selection, video, tmp_path, "mp4")
    assert splices["{inputs}"] == []
    assert any("does not embed" in note for note in selection.notes)


def test_drop_commentary_flag() -> None:
    policy = apply_track_flags(TrackPolicy(), _args("--drop-commentary"))
    assert policy.drop_commentary
    with pytest.raises(SystemExit):
        _args("--drop-commentary", "--keep-commentary")

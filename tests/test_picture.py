"""HDR and interlacing: extra filters appear only for files that need them."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from vidforge.picture import (
    HdrPolicy,
    Picture,
    ffmpeg_fix,
    handbrake_fix,
    picture_from_ffprobe,
)
from vidforge.presets.model import Substitutions, expand
from vidforge.presets.registry import BUILTIN_DIR, load_registry
from vidforge.probe import Prober

PLAIN = Picture(codec="h264", width=1920, height=1080, field_order="progressive",
                transfer="bt709")
HDR = Picture(codec="hevc", width=3840, height=2160, field_order="progressive",
              transfer="smpte2084", primaries="bt2020", matrix="bt2020nc",
              hdr10="master-display=X:max-cll=1000,400")
DVD = Picture(codec="mpeg2video", width=720, height=576, field_order="tb")

MASTERING = {
    "side_data_type": "Mastering display metadata",
    "red_x": "34000/50000", "red_y": "16000/50000",
    "green_x": "13250/50000", "green_y": "34500/50000",
    "blue_x": "7500/50000", "blue_y": "3000/50000",
    "white_point_x": "15635/50000", "white_point_y": "16450/50000",
    "min_luminance": "1/10000", "max_luminance": "10000000/10000",
}


@pytest.mark.parametrize("picture", [None, PLAIN])
@pytest.mark.parametrize("policy", list(HdrPolicy))
@pytest.mark.parametrize("fix", [handbrake_fix, ffmpeg_fix])
def test_ordinary_source_gets_nothing(picture, policy, fix) -> None:
    result = fix(picture, policy)
    assert result.filters == [] and result.notes == []
    assert result.deinterlace == result.tonemap == result.hdr10 == ""


def test_fire_hd_command_is_unchanged_for_ordinary_movies() -> None:
    """The proven Fire HD profile must not change for SDR progressive video."""
    preset = load_registry([BUILTIN_DIR]).get("firehd8-film-h265")
    values = Substitutions(
        Path("in.mkv"), Path("out.mp4"), Path("p"), Path("w"), 4,
        splices={"{audio}": ["--audio", "1"], "{subtitles}": [],
                 "{filters}": handbrake_fix(PLAIN, preset.hdr).filters},
    )
    assert expand(preset.passes[0].args, values) == [
        "-i", "in.mkv", "-o", "out.mp4", "-O", "--markers", "--crop", "auto",
        "--rate", "auto", "--vfr", "--maxWidth", "1280", "--maxHeight", "720",
        "--audio", "1", "-E", "av_aac", "--mixdown", "stereo", "--drc", "2.0",
        "-B", "160", "--encoder", "x265", "--quality", "25",
        "--encoder-preset", "medium", "--encoder-profile", "main",
        "--encoder-level", "4.1", "--encopts",
        "ref=4:bframes=3:keyint=240:vbv-maxrate=2500:vbv-bufsize=5000:"
        "pools=4:frame-threads=1",
    ]


def test_hdr_is_converted_or_kept() -> None:
    assert "tonemap=mobius" in handbrake_fix(HDR, HdrPolicy.SDR).filters[1]
    assert handbrake_fix(HDR, HdrPolicy.KEEP).filters == []
    assert "tonemap=mobius" in ffmpeg_fix(HDR, HdrPolicy.SDR).tonemap
    assert ffmpeg_fix(HDR, HdrPolicy.SDR).hdr10 == ""
    kept = ffmpeg_fix(HDR, HdrPolicy.KEEP)
    assert kept.tonemap == "" and kept.filters == []
    assert kept.hdr10.endswith(":master-display=X:max-cll=1000,400")


def test_interlaced_source_is_deinterlaced() -> None:
    assert handbrake_fix(DVD, HdrPolicy.SDR).filters == ["--comb-detect", "--decomb"]
    assert "deint=interlaced" in ffmpeg_fix(DVD, HdrPolicy.SDR).deinterlace
    # Without flags in the file every frame has to be processed.
    avi = Picture(codec="mpeg4", height=576, combed="bff")
    assert "parity=bff:deint=all" in ffmpeg_fix(avi, HdrPolicy.SDR).deinterlace


def test_comb_test_only_where_the_flag_is_missing() -> None:
    assert Picture(codec="mpeg4", height=576).needs_comb_test
    assert not PLAIN.needs_comb_test
    assert not DVD.needs_comb_test
    assert not Picture(codec="hevc", height=1080).needs_comb_test
    assert not Picture(codec="h264", height=2160).needs_comb_test


def test_hdr10_metadata_in_x265_syntax() -> None:
    light = {"side_data_type": "Content light level metadata",
             "max_content": 1000, "max_average": 400}
    picture = picture_from_ffprobe(
        {"color_transfer": "smpte2084"}, {"side_data_list": [MASTERING, light]}
    )
    assert picture.hdr10 == (
        "master-display=G(13250,34500)B(7500,3000)R(34000,16000)"
        "WP(15635,16450)L(10000000,1):max-cll=1000,400"
    )


def test_broken_metadata_is_ignored() -> None:
    broken = MASTERING | {"red_x": "1/0"}
    picture = picture_from_ffprobe({"side_data_list": [broken]})
    assert picture.hdr10 == ""


def test_dolby_vision_profile_5_is_reported() -> None:
    picture = picture_from_ffprobe(
        {"side_data_list": [{"dv_profile": 5}], "color_transfer": "unknown"}
    )
    assert picture.wrong_colours
    assert any("Dolby Vision" in n for n in handbrake_fix(picture, HdrPolicy.SDR).notes)
    other = picture_from_ffprobe({"side_data_list": [{"dv_profile": 8}]})
    assert not other.wrong_colours


@pytest.mark.parametrize(
    "preset_id",
    ["vhs-320p", "pocket-480p", "archive-720p-crf", "archive-mkv-h265"],
)
@pytest.mark.parametrize("source", [PLAIN, HDR, DVD, HDR.__class__(
    codec="mpeg2video", height=1080, field_order="tt", transfer="arib-std-b67")])
def test_filter_chains_have_no_stray_commas(preset_id: str, source) -> None:
    preset = load_registry([BUILTIN_DIR]).get(preset_id)
    fix = ffmpeg_fix(source, preset.hdr)
    values = Substitutions(
        Path("i"), Path("o"), Path("p"), Path("w"), 2,
        splices={"{filters}": fix.filters},
        inline={"deinterlace": fix.deinterlace, "tonemap": fix.tonemap,
                "hdr_metadata": fix.hdr10},
    )
    for spec in preset.passes:
        args = expand(spec.args, values)
        assert not any("{" in arg for arg in args)
        if "-vf" in args:
            chain = args[args.index("-vf") + 1]
            assert all(chain.split(",")), chain


@pytest.mark.skipif(
    not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="needs ffmpeg"
)
@pytest.mark.parametrize("combed", [True, False])
def test_combing_is_found_in_a_real_avi(tmp_path: Path, combed: bool) -> None:
    """AVI has no interlacing flag, so the frames themselves are examined."""
    video = tmp_path / "tape.avi"
    chain = "tinterlace=interleave_top,setfield=prog" if combed else "fps=25"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi",
         "-i", "mandelbrot=s=720x576:r=50", "-t", "4", "-vf", chain, "-r", "25",
         "-c:v", "mpeg4", "-q:v", "3", str(video)],
        check=True,
    )
    picture = Prober().picture(video)
    assert picture is not None and picture.is_interlaced is combed

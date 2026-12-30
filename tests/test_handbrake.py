"""HandBrake codec parameters are ported from the bash version verbatim.

Both the function itself and the preset files generated from it are
checked to make sure they have not drifted from the code.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from dev.generate_presets import RECIPES, SIZED_RECIPES, command_for
from dev.recipes import Codec, Content, Device, Speed, build_command
from vidforge.presets.registry import BUILTIN_DIR, load_registry
from vidforge.utils import expand_user_path, human_size, human_time


def cmd(**over):
    base = dict(
        device=Device.FIREHD8,
        content=Content.FILM,
        codec=Codec.H264,
        speed=Speed.MEDIUM,
    )
    base.update(over)
    return build_command(**base)


def test_firehd8_audio_chain() -> None:
    c = cmd()
    assert c[c.index("--mixdown") + 1] == "stereo"
    assert c[c.index("--drc") + 1] == "2.0"
    assert c[c.index("-B") + 1] == "160"
    assert c[c.index("--maxWidth") + 1] == "1280"
    assert c[c.index("--maxHeight") + 1] == "720"


def test_tv_passthrough() -> None:
    c = cmd(device=Device.TV)
    assert c[c.index("-E") + 1] == "copy"
    assert c[c.index("--audio-fallback") + 1] == "av_aac"
    assert c[c.index("-B") + 1] == "448"
    assert c[c.index("--maxHeight") + 1] == "1080"


def test_x264_encopts() -> None:
    c = cmd(codec=Codec.H264)
    encopts = c[c.index("--encopts") + 1]
    assert encopts.endswith("threads={threads}")
    assert "vbv-maxrate=2500" in encopts and "vbv-bufsize=5000" in encopts
    assert "ref=4:bframes=3:keyint=240" in encopts
    assert c[c.index("--quality") + 1] == "24"
    assert c[c.index("--encoder-level") + 1] == "4.0"


def test_x265_encopts() -> None:
    c = cmd(codec=Codec.H265)
    encopts = c[c.index("--encopts") + 1]
    assert "pools={threads}" in encopts and "frame-threads=1" in encopts
    assert c[c.index("--quality") + 1] == "25"
    assert c[c.index("--encoder-level") + 1] == "4.1"


def test_animation_tune_only_for_animation() -> None:
    assert "--encoder-tune" not in cmd(content=Content.FILM)
    c = cmd(content=Content.ANIM)
    assert c[c.index("--encoder-tune") + 1] == "animation"


def test_tracks_are_left_to_the_program() -> None:
    """The program chooses the tracks: the recipe holds only placeholders."""
    c = cmd()
    assert "{audio}" in c and "{subtitles}" in c
    assert "--audio" not in c and "--subtitle" not in c
    assert "--markers" in c


def test_burn_recipes_burn_full_subtitles() -> None:
    registry = load_registry([BUILTIN_DIR])
    for spec in RECIPES:
        preset = registry.get(spec.id)
        assert preset is not None
        assert preset.tracks.subtitles is spec.subtitles
        if spec.id.endswith("-burn"):
            assert preset.tracks.subtitles.value == "burn"


def test_threads_placeholder_is_present() -> None:
    """The preset file must contain {threads}, not a specific number."""
    assert "{threads}" in cmd()[cmd().index("--encopts") + 1]


# --------------------------------------------- presets versus code


@pytest.mark.parametrize("recipe", [r.id for r in (*RECIPES, *SIZED_RECIPES)])
def test_presets_match_build_command(recipe: str) -> None:
    """The generated file must match what the code builds."""
    spec = next(r for r in (*RECIPES, *SIZED_RECIPES) if r.id == recipe)
    # Without the binary name: the engine supplies it.
    expected = command_for(spec)[1:]

    preset = load_registry([BUILTIN_DIR]).get(recipe)
    assert preset is not None, f"preset {recipe} not found on disk"
    assert list(preset.passes[0].args) == expected, (
        f"{recipe} drifted from the code; regenerate with "
        "dev/generate_presets.py"
    )


def test_tv_has_room_for_busy_scenes() -> None:
    c = cmd(device=Device.TV)
    assert "vbv-maxrate=10000:vbv-bufsize=20000" in c[c.index("--encopts") + 1]
    c = cmd(device=Device.TV, codec=Codec.H265)
    assert "vbv-maxrate=8000:vbv-bufsize=16000" in c[c.index("--encopts") + 1]


@pytest.mark.parametrize(
    "line,percent",
    [
        ("Encoding: task 1 of 1, 50.00 %", 50.0),
        ("Encoding: task 1 of 2, 50.00 %", 22.5),
        ("Encoding: task 2 of 2, 50.00 %", 72.5),
        ("Encoding: task 2 of 2, 100.00 %", 100.0),
    ],
)
def test_two_pass_progress_never_goes_back(tmp_path, line, percent) -> None:
    import io

    from vidforge.handbrake import EncoderRun

    seen = []
    run = EncoderRun(["x"], tmp_path / "log", lambda *a: seen.append(a[0]))
    run._handle_line(line, io.StringIO(), 0.0, 1.0)
    assert seen == [pytest.approx(percent)]


def test_every_recipe_has_a_file() -> None:
    registry = load_registry([BUILTIN_DIR])
    for spec in RECIPES:
        assert spec.id in registry.ids, f"no file for {spec.id}"


def test_firehd8_presets_keep_validated_settings() -> None:
    """The Fire HD 8 profile, proven on a real library."""
    preset = load_registry([BUILTIN_DIR]).get("firehd8-anim-h265")
    assert preset is not None
    args = list(preset.passes[0].args)
    assert args[args.index("--maxWidth") + 1] == "1280"
    assert args[args.index("--drc") + 1] == "2.0"
    assert args[args.index("--mixdown") + 1] == "stereo"
    assert args[args.index("--quality") + 1] == "25"
    assert args[args.index("--encoder-tune") + 1] == "animation"
    assert preset.memory_per_job_mb == 1200


def test_human_helpers() -> None:
    assert human_size(0) == "0.00 B"
    assert human_size(1536) == "1.50 KB"
    assert human_time(3671) == "01:01:11"
    assert human_time(None) == "--:--"


def test_expand_user_path_unescapes_drag_and_drop() -> None:
    assert expand_user_path("'/mnt/My\\ Movies'") == Path("/mnt/My Movies")
    assert expand_user_path('  "/data/My Movies"  ') == Path("/data/My Movies")

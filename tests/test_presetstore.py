"""Tests for importing commands and managing the user's presets."""

from __future__ import annotations

import shlex
import shutil
import sys
from pathlib import Path

import pytest

from vidforge.cli import main
from vidforge.presets.check import check_preset
from vidforge.presets.importer import ImportFailed, parse_command
from vidforge.presets.model import Engine, Substitutions, expand
from vidforge.presets.registry import BUILTIN_DIR, load_registry, user_presets_dir
from vidforge.presets.store import (
    StoreError,
    add_command,
    copy_preset,
    delete_preset,
    edit_preset,
)

#: The options Twitch-Push was requested with.
TWITCH = (
    "-map 0:v:0 -map 0:a:0 -c:v libx264 -preset slow -profile:v high -level 4.1 "
    "-refs 4 -b:v 5600k -maxrate 5600k -minrate 5600k -bufsize 5600k "
    "-x264-params nal-hrd=cbr "
    '-vf "scale=1920:1080:force_original_aspect_ratio=decrease:flags=lanczos,'
    'pad=1920:1080:(ow-iw)/2:(oh-ih)/2,format=yuv420p,setsar=1" '
    "-r 25 -g 50 -keyint_min 50 -sc_threshold 0 -c:a aac -b:a 320k -ar 48000 -ac 2"
)
needs_ffmpeg = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="needs ffmpeg",
)


@pytest.fixture(autouse=True)
def own_folders(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.delenv("VIDFORGE_PRESETS", raising=False)


def use_editor(monkeypatch, tmp_path: Path, code: str) -> None:
    """An "editor" that runs a line of Python over the text of the file."""
    script = tmp_path / "editor.py"
    script.write_text(
        "import sys, pathlib\n"
        "path = pathlib.Path(sys.argv[1])\n"
        "text = path.read_text()\n"
        f"{code}\n"
        "path.write_text(text)\n"
    )
    monkeypatch.delenv("VISUAL", raising=False)
    monkeypatch.setenv("EDITOR", shlex.join([sys.executable, str(script)]))


# ----------------------------------------------------------------- twitch


def test_twitch_preset_is_the_requested_command(tmp_path: Path) -> None:
    preset = load_registry([BUILTIN_DIR]).get("twitch-push")
    values = Substitutions(
        input=Path("in.mkv"), output=Path("out.mkv"), passlog=tmp_path,
        workdir=tmp_path, threads=4,
    )
    args = expand(preset.passes[0].args, values)
    expected = shlex.split(f"-i in.mkv {TWITCH} out.mkv")
    # The only addition: a thread limit, so that parallel jobs share the CPU.
    expected[expected.index("nal-hrd=cbr")] = "nal-hrd=cbr:threads=4"
    assert args == expected


# ----------------------------------------------------------------- import


def test_bare_options_get_input_and_output() -> None:
    command = parse_command(TWITCH)
    assert command.engine is Engine.FFMPEG
    assert command.args == ["-i", "{input}", *shlex.split(TWITCH), "{output}"]
    assert command.container == "mkv" and not command.container_known


def test_full_command_keeps_only_codec_options() -> None:
    command = parse_command(
        'ffmpeg -hide_banner -y -i "My Movie.mkv" \\\n -c:v libx265 -crf 20 '
        "-an -loglevel error out.mp4"
    )
    assert command.args == [
        "-i", "{input}", "-c:v", "libx265", "-crf", "20", "-an", "{output}"
    ]
    assert command.container == "mp4" and command.container_known


@pytest.mark.parametrize(
    "text,container",
    [
        ("ffmpeg -i a.mkv -c copy -map_metadata -1 b.ts", "ts"),
        ("ffmpeg -i a.mkv -c:v libx264 -shortest b.mov", "mov"),
        ("ffmpeg -i a.mkv -c:v libx264 -some_new_flag b.mp4", "mp4"),
        ("ffmpeg -re -i a.mkv -c:v libx264 -f flv rtmp://host/app/KEY", "flv"),
        ("ffmpeg -i a.mkv -c:v libx264 -f matroska -", "mkv"),
        ('nice -n 19 ffmpeg -i "$f" -c:v libx264 "${f%.mkv}.mp4"', "mp4"),
    ],
)
def test_output_defines_the_container(text: str, container: str) -> None:
    command = parse_command(text)
    assert command.container == container
    assert command.args[-1] == "{output}"
    assert command.args.count("{output}") == 1
    assert "-f" not in command.args and "-re" not in command.args


def test_stream_key_is_not_stored() -> None:
    command = parse_command("ffmpeg -re -i a.mkv -c copy -f flv rtmp://h/app/KEY")
    assert "KEY" not in " ".join([*command.args, *command.notes])


def test_generated_input_is_not_taken_for_the_source() -> None:
    command = parse_command(
        "ffmpeg -f lavfi -i anullsrc -i movie.mkv -shortest out.mkv"
    )
    assert command.args == [
        "-f", "lavfi", "-i", "anullsrc", "-i", "{input}", "-shortest", "{output}"
    ]


def test_handbrake_command() -> None:
    command = parse_command(
        "HandBrakeCLI --input=a.mkv -o b.mp4 -e x264 -q 20 --optimize"
    )
    assert command.engine is Engine.HANDBRAKE
    assert command.args == [
        "-i", "{input}", "-o", "{output}", "-e", "x264", "-q", "20", "--optimize"
    ]
    assert command.container == "mp4"


@pytest.mark.parametrize(
    "text,message",
    [
        ("", "empty"),
        ("ffmpeg", "no options"),
        ("rm -rf /", "expected ffmpeg"),
        ('ffmpeg -i "a.mkv b.mp4', "could not read"),
        ("for f in *.mkv; do ffmpeg -i $f b.mp4; done", "one ffmpeg"),
        ("ffmpeg -i a.mkv b.mp4 && rm a.mkv", "one ffmpeg"),
        ("ffmpeg -i a.mkv -c:v libx264 b.mp4 c.mp4", "one output"),
        ("ffmpeg -i a.mkv -c:v libx264 -pass 1 b.mp4", "two-pass"),
        ("ffmpeg -i a.mkv -c copy -f hls out.m3u8", "cannot write"),
        ("ffmpeg -i a.mkv -crf", "no value"),
    ],
)
def test_unusable_commands_are_explained(text: str, message: str) -> None:
    with pytest.raises(ImportFailed, match=message):
        parse_command(text)


# ------------------------------------------------------------------ store


def test_added_preset_survives_the_round_trip() -> None:
    command = parse_command(TWITCH)
    added = add_command(
        load_registry(), 'My "best" \\ 配信', command, purpose="for tests"
    )
    loaded = load_registry().get(added.id)
    assert loaded.name == 'My "best" \\ 配信' and loaded.purpose == "for tests"
    assert list(loaded.passes[0].args) == command.args
    assert load_registry().grouped()[0][1] == [loaded]  # first in the menu


def test_names_ids_and_folders_do_not_clash() -> None:
    command = parse_command(TWITCH)
    first = add_command(load_registry(), "配信", command)
    second = add_command(load_registry(), "放送", command)
    assert first.id != second.id and first.suffix != second.suffix
    with pytest.raises(StoreError, match="already"):
        add_command(load_registry(), "配信", command)
    with pytest.raises(StoreError, match="taken"):
        add_command(load_registry(), "New", command, preset_id="twitch-push")


def test_every_builtin_can_be_copied() -> None:
    for index, preset in enumerate(load_registry([BUILTIN_DIR]).presets):
        copy = copy_preset(load_registry(), preset, f"Copy {index}")
        assert copy.passes == preset.passes and copy.tracks == preset.tracks
        assert copy.size == preset.size and copy.hdr == preset.hdr
        assert copy.suffix != preset.suffix
        assert not copy.group and not copy.hidden
        assert "GENERATED" not in copy.source.read_text(encoding="utf-8")


def test_editing_a_builtin_makes_an_override(tmp_path, monkeypatch) -> None:
    use_editor(monkeypatch, tmp_path, 'text = text.replace("5600k", "4500k")')
    shipped = (BUILTIN_DIR / "twitch-push.toml").read_text(encoding="utf-8")
    edited = edit_preset(load_registry(), "twitch-push", lambda problem: False)
    assert not edited.builtin and "4500k" in edited.passes[0].args
    assert (BUILTIN_DIR / "twitch-push.toml").read_text(encoding="utf-8") == shipped

    delete_preset(load_registry().get("twitch-push"))
    assert load_registry().get("twitch-push").builtin


def test_bad_edit_leaves_the_preset_alone(tmp_path, monkeypatch) -> None:
    added = add_command(load_registry(), "Mine", parse_command(TWITCH))
    before = added.source.read_text(encoding="utf-8")
    use_editor(monkeypatch, tmp_path, 'text = text.replace("{output}", "{outptu}")')
    problems = []
    with pytest.raises(StoreError, match="left as it was"):
        edit_preset(load_registry(), "mine", lambda p: bool(problems.append(p)))
    assert "outptu" in problems[0]
    assert added.source.read_text(encoding="utf-8") == before


def test_builtin_cannot_be_deleted() -> None:
    with pytest.raises(StoreError, match="built in"):
        delete_preset(load_registry().get("twitch-push"))
    assert (BUILTIN_DIR / "twitch-push.toml").exists()


# -------------------------------------------------------------------- CLI


def test_command_line_round_trip(capsys) -> None:
    assert main(
        ["presets", "add", "Night", "--command", TWITCH, "--no-test"]
    ) == 0
    assert (user_presets_dir() / "night.toml").exists()
    assert main(["presets", "copy", "night", "Night 2"]) == 0
    capsys.readouterr()
    assert main(["presets", "show", "night-2"]) == 0
    assert "nal-hrd=cbr" in capsys.readouterr().out
    # Without a terminal nothing is deleted unless --yes is given.
    assert main(["presets", "delete", "night"]) == 1
    assert main(["presets", "delete", "night", "--yes"]) == 0
    assert not (user_presets_dir() / "night.toml").exists()
    assert main(["presets", "delete", "twitch-push", "--yes"]) == 1


@needs_ffmpeg
def test_added_preset_is_ready_for_a_run(tmp_path: Path, capsys) -> None:
    library = tmp_path / "library"
    library.mkdir()
    (library / "movie.mkv").write_bytes(b"not really a movie")
    main(["presets", "add", "Night", "--command", TWITCH, "--no-test"])
    capsys.readouterr()
    assert main(["-i", str(library), "-p", "night", "--dry-run"]) == 0
    assert "movie_NIGHT.mkv" in capsys.readouterr().out.replace("\n", "")


def test_broken_file_can_be_deleted(tmp_path: Path) -> None:
    folder = user_presets_dir()
    folder.mkdir(parents=True)
    (folder / "broken.toml").write_text("= = =", encoding="utf-8")
    assert main(["presets", "delete", "broken", "--yes"]) == 0
    assert not (folder / "broken.toml").exists()


def test_ready_file_can_be_added(tmp_path: Path) -> None:
    ready = tmp_path / "ready.toml"
    ready.write_text(
        'id = "ready"\nname = "Ready"\nengine = "ffmpeg"\n'
        '[[pass]]\nargs = ["-i", "{input}", "{output}"]\n',
        encoding="utf-8",
    )
    assert main(["presets", "add", "--file", str(ready), "--no-test"]) == 0
    assert load_registry().get("ready") is not None
    assert main(["presets", "add", "--file", str(ready), "--no-test"]) == 1


# ------------------------------------------------------------ test encode


@needs_ffmpeg
def test_check_accepts_a_working_preset_and_explains_a_broken_one() -> None:
    good = add_command(
        load_registry(), "Good", parse_command("-c:v mpeg4 -c:a aac o.mp4")
    )
    assert check_preset(good).ok is True
    bad = add_command(
        load_registry(), "Bad", parse_command("-c:v no_such_encoder o.mp4")
    )
    result = check_preset(bad)
    assert result.ok is False and "no_such_encoder" in result.detail


@needs_ffmpeg
def test_check_gives_up_on_an_endless_command() -> None:
    endless = add_command(
        load_registry(), "Endless",
        parse_command("ffmpeg -stream_loop -1 -i a.mkv -c:v mpeg4 -an o.mp4"),
    )
    result = check_preset(endless, timeout=2)
    assert result.ok is False and "2 seconds" in result.detail

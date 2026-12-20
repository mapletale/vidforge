"""Track wizard: which file is shown and what the choice turns into."""

from __future__ import annotations

import io
from pathlib import Path

from rich.console import Console

from vidforge.presets.registry import BUILTIN_DIR, load_registry
from vidforge.tracks import SourceTracks, Stream, SubtitleMode
from vidforge.ui import trackwizard
from vidforge.ui.theme import VIDFORGE_THEME
from vidforge.ui.trackwizard import _spread, pick_sample


def _audio(n: int) -> tuple[Stream, ...]:
    return tuple(Stream(i, "audio", "ac3", "eng") for i in range(n))


def _subs(n: int) -> tuple[Stream, ...]:
    return tuple(Stream(i, "subtitle", "subrip", "eng") for i in range(n))


def test_richest_file_is_shown_and_mkv_wins_a_tie() -> None:
    avi = (Path("a.avi"), SourceTracks(_audio(1)), [])
    mp4 = (Path("b.mp4"), SourceTracks(_audio(2), _subs(1)), [])
    mkv = (Path("c.mkv"), SourceTracks(_audio(1), _subs(2)), [])
    assert pick_sample([avi, mp4, mkv])[0] == Path("c.mkv")
    assert pick_sample([avi])[0] == Path("a.avi")


def test_probe_spreads_over_the_folder() -> None:
    items = list(range(100))
    picked = _spread(items, 12)
    assert len(picked) == 12 and picked[0] == 0 and picked[-1] == 99
    assert _spread([1, 2], 12) == [1, 2]


def test_sample_without_subtitles_keeps_them_for_other_files(
    tmp_path: Path, monkeypatch
) -> None:
    files = [tmp_path / "x.avi", tmp_path / "y.avi"]

    class FakeProber:
        available = True

        def tracks(self, video: Path) -> SourceTracks:
            return SourceTracks(_audio(1))

    monkeypatch.setattr(trackwizard, "Prober", FakeProber)
    monkeypatch.setattr(trackwizard, "find_videos", lambda _: files)
    preset = load_registry([BUILTIN_DIR]).get("archive-mp4-h265")

    def ask(_question):
        raise AssertionError("nothing to ask for one audio track and no subs")

    console = Console(file=io.StringIO(), theme=VIDFORGE_THEME)
    policy = trackwizard.ask_tracks_from_files(console, preset, tmp_path, ask, None)
    assert policy is not None
    assert policy.subtitles is SubtitleMode.SOFT
    assert not policy.audio_picks and not policy.subtitle_picks
    assert not policy.drop_commentary


def test_all_tracks_keeps_every_track_without_touching_codecs() -> None:
    registry = load_registry([BUILTIN_DIR])
    for preset_id in ("firehd8-film-h265", "firehd8-anim-h265", "vhs-320p"):
        preset = registry.get(preset_id)
        policy = trackwizard.all_tracks_policy(preset.tracks)
        assert policy.subtitles is SubtitleMode.SOFT
        assert policy.audio_limit == 0 and not policy.drop_commentary
        assert not policy.audio_languages and not policy.subtitle_languages
        assert not policy.audio_picks and not policy.subtitle_picks


def test_all_tracks_on_a_burn_preset_still_burns() -> None:
    preset = load_registry([BUILTIN_DIR]).get("firehd8-film-h265-burn")
    policy = trackwizard.all_tracks_policy(preset.tracks)
    assert policy.subtitles is SubtitleMode.BURN
    assert policy.style == preset.tracks.style
    assert policy.audio_limit == 0

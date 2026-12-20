# vidforge

Batch re-encoding of a video library for a tablet or a TV on top of
`HandBrakeCLI` and `ffmpeg`. A Python rewrite of the bash script
`fire_hd_handbrake.sh` (profile 6.2) that keeps the codec parameters
**exactly the same**, with reworked file handling and audio and subtitle
track selection.

```
 _   _ _     _ ___
| | | (_) __| | __|__ _ _ __ _ ___
| |_| | |/ _` | _/ _ \ '_/ _` / -_)
 \___/|_|\__,_|_|\___/_| \__, \___|
                         |___/
```

## Installation

You need Python 3.10+, [pipx](https://pipx.pypa.io) and the external encoders:

```bash
sudo apt install pipx handbrake-cli ffmpeg   # ffprobe from ffmpeg verifies the result
pipx ensurepath                              # so that ~/.local/bin is in PATH
pipx install git+https://github.com/mapletale/vidforge.git
```

The repository is private, so git must be able to access it: either
`gh auth login` (sets up HTTPS), or an SSH key on GitHub and then
`pipx install git+ssh://git@github.com/mapletale/vidforge.git`.

From a local folder: `pipx install ./vidforge`.

Upgrade: `pipx install --force git+https://github.com/mapletale/vidforge.git`.
Uninstall: `pipx uninstall vidforge`.

HandBrakeCLI is needed only for HandBrake presets, ffmpeg for ffmpeg
presets. ffmpeg is also needed to burn subtitles in a custom colour (it
converts subtitles to ASS), so it is worth installing in any case.
Without `ffprobe` the program works, but it cannot choose tracks, and the
mode that replaces originals refuses to run.

## Usage

```bash
vidforge
```

Then the wizard: folder, preset, subtitles and languages, save mode,
night mode. After a summary and confirmation, the live progress dashboard
starts.

`Ctrl+C` stops the work: current files are aborted, their temporary files
are removed, originals are not affected. Finished files stay, and the
journal continues where it stopped on the next run. A second `Ctrl+C`
exits immediately. A dropped SSH session (SIGHUP) and SIGTERM work the same
way.

## Tracks and subtitles

**In the wizard**, after you pick a preset, the first question is
"All tracks" or "Selected tracks". All tracks (the default) takes every
audio track and every subtitle track of each file, with nothing analysed;
the preset's picture and sound settings stay as they are, and burning
presets still burn. Bitmap PGS/VobSub cannot be stored in MP4 and are
skipped with a warning.

With "Selected tracks" the program probes up to a
dozen files spread over the folder and shows the tracks of the richest one
(the most tracks, MKV first): language, format and the kind of subtitles,
text (SRT, ASS, external files) or bitmap (PGS, VobSub). All audio tracks
and all subtitles are ticked. Leave everything ticked and each file keeps
every track of its own, which is what you want for a folder of different
movies; untick something and the closest match (same language, format and
title) is looked up in each file instead. If the shown file has no
subtitles, other files still keep theirs. For burning text subtitles it
then asks for the colour (yellow by default), a font installed on the
system and the size.

Bitmap subtitles are pictures: they can be burned as is, but not recoloured
or given another font. If you want yellow text, put an `.srt` next to the
video (`Episode.rus.srt`) and it will be found automatically. `.srt` files
in a legacy cp1251 encoding are read without manual conversion.

**From the command line**, every audio track (commentary included) and
every subtitle track are taken by default, separately for each file.
Flags change that (`--drop-commentary` drops director's commentary):

```bash
# Russian audio first, English second; Russian subtitles as a track
vidforge -i ~/Videos/Movies -p tv-film-h264 --audio-lang rus,eng --sub-lang rus

# anime: Japanese audio, burn full English subtitles into the picture
# (Show.01.eng.ass next to the video or in Subs/ is found automatically)
vidforge -i ~/Videos/Anime -p firehd8-anim-h265 --audio-lang jpn --subs burn --sub-lang eng

# burn the first subtitle track in large yellow DejaVu Sans
vidforge -i ~/Videos/Friends -p firehd8-film-h265-burn --sub-track 1 \
         --sub-color yellow --sub-size large --sub-font "DejaVu Sans"

# first see the track numbers and what will be chosen, without encoding
vidforge -i ~/Videos/Movies -p vhs-320p --audio-lang rus --dry-run
```

`--audio-track 2,1` and `--sub-track 3` choose tracks by the numbers shown
by `--dry-run`. `--sub-color` accepts `yellow`, `white`, `cyan`, `green` and
`#RRGGBB`; `none` keeps the colour from the subtitles. `--sub-size` is
`small`, `medium`, `large` or a height in pixels for a 720p frame. The
built-in `-burn` presets burn in yellow by default.

`--subs` modes:

- `none`: no subtitles;
- `soft`: as tracks, toggled in the player. PGS does not fit into MP4 and
  is skipped (with a warning);
- `forced`: burn only forced captions for foreign-language scenes (this is
  how the `-burn` presets worked before 7.1);
- `burn`: burn one full track. Without `--sub-track`, an external
  `.srt`/`.ass` next to the movie wins over an embedded track, and a full
  track wins over a forced one.

More in [docs/PRESETS.md](docs/PRESETS.md#tracks).

## Presets

The encoding method is chosen with a single question: a flat list of
ready-made presets, each showing its engine. No nested device, codec and
speed toggles: everything that affects picture and sound lives in one
preset file.

```
? Encoding preset:
  > VHS 320p - maximum compression              [ffmpeg, 2 passes]
    Pocket 480p - very compact but watchable    [ffmpeg, 2 passes]
    Archive 720p - by quality (CRF)             [ffmpeg]
    Archive MKV - H.265, all tracks as is       [ffmpeg]
    Archive MP4 - H.265, all audio and text subtitles  [ffmpeg]
    Fire HD 8 · animation · H.265               [handbrake]
    Fire HD 8 · film · H.265                    [handbrake]
    TV 1080p · film · H.264                     [handbrake]
    ...
```

HandBrake presets are generated by `dev/generate_presets.py` from the bash
version recipes (`dev/recipes.py`), and a test checks that the files on
disk have not drifted from the code.

```bash
vidforge --list-presets          # what is available and where it lives
```

Your own preset is a copy of a built-in one in `~/.config/vidforge/presets/`.

Format, placeholders and examples are in [docs/PRESETS.md](docs/PRESETS.md).

## CPU load

The dashboard shows the current and average load. If the CPU is
underused, a suggestion with a specific number of jobs appears after the
run: apply it once with `--jobs N`, or permanently via the `cpu_per_job`
field of the preset.

The cause of underuse is almost always the same: small resolutions
parallelise poorly within one file, so you need more simultaneous jobs,
not more threads per job.

## Night mode

A limit never interrupts a file already started: it only forbids picking up
new ones. Unfinished work stays untouched, and on the next run the journal
skips finished files and continues where it stopped.

The wizard offers ready-made options (everything, until 07:00, 8 hours,
2 waves, 5 files) plus manual setup of any combination of them.

```bash
# three files and that's it
vidforge -i /media/plex02/Movies -p vhs-320p --files 3

# two waves of parallel jobs
vidforge -i /media/plex02/Movies -p vhs-320p --batches 2

# work at night, free the machine by seven in the morning
vidforge -i /media/plex02/Movies -p vhs-320p \
        --until 07:00 --nice 15 --idle-io --plain --yes
```

Ready-made systemd units are in [docs/systemd/](docs/systemd/). Without a
terminal the program switches to line-by-line output suitable for the
systemd journal on its own.

## Layout

```
src/vidforge/
├── constants.py      extensions, prefixes; the version comes from pyproject.toml
├── config.py         EncodeConfig + enums, output path computation
├── deps.py           checks for HandBrakeCLI / ffmpeg / ffprobe
├── planner.py        number of jobs and threads from CPU and RAM
├── probe.py          ffprobe: integrity, duration, track list
├── tracks.py         audio and subtitle selection, external .srt/.ass, burn style
├── subconv.py        converting text subtitles to a recoloured ASS
├── discovery.py      folder walk, work plan, conflict detection
├── journal.py        journal of finished files, run logs, run lock
├── process.py        starting and stopping child processes
├── handbrake.py      running HandBrakeCLI and parsing its progress
├── ffmpeg.py         ffmpeg engine, multi-pass encoding
├── engines.py        choosing the engine for a job
├── limits.py         per-run work limits (night mode)
├── worker.py         processing one file: temp -> verify -> replace
├── runner.py         thread pool, limits, signals
├── cli.py            command-line arguments and entry point
├── presets/
│   ├── model.py      preset model and validation
│   ├── registry.py   finding and loading .toml files
│   └── builtin/      bundled presets
└── ui/
    ├── theme.py      palette
    ├── wizard.py     questionary wizard
    ├── trackwizard.py  track selection based on the real files
    ├── dashboard.py  live rich dashboard
    ├── plain.py      line-by-line output for cron/systemd
    └── report.py     final report
dev/                  HandBrake preset recipes and their generator (not packaged)
tests/
```

## Changes compared to the bash version

Encoding parameters are untouched. Only file handling has changed:

| Before | Now |
| --- | --- |
| `rm` of the original **before** `mv` of the result | the result is verified and moved with `os.replace`, the original is deleted last |
| the result was never verified | `ffprobe`: a video track exists and the duration matches within ±2 % |
| `movie.mkv` and `movie.mp4` overwrote each other | name collisions are detected while planning, the second file is marked as a conflict |
| a `.donemark` next to every movie | a single JSONL journal in `~/.local/state/vidforge/` |
| `film.mkv.error.log` in the video folder | run logs in `~/.local/state/vidforge/runs/<date>/` |
| the log was deleted at the end along with all statistics | the log is kept, its path is shown in the report |
| `.encoding_*.mp4` from a crashed run were picked up as sources | temporary files are ignored while scanning and cleaned up on start |
| progress was only "files done" | progress by size + percentage within each file, fps and ETA from HandBrake |
| the counter could hang forever | waiting is based on task completion, not on a counter value |
| statistics broke on `awk -F' - '` | states are stored in objects instead of being parsed from text |

## Development

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
pytest
ruff check .
python3 dev/generate_presets.py   # after editing dev/recipes.py
```

The tests cover the places where data is easiest to lose: planning
(`tests/test_discovery.py`), file replacement (`tests/test_worker.py`),
building the codec command (`tests/test_handbrake.py`), preset parsing and
limit logic (`tests/test_presets.py`), track selection
(`tests/test_tracks.py`).

## Archive presets

`archive-mkv-h265` and `archive-mp4-h265` keep the original resolution and
re-encode only the picture (libx265 CRF 22, 10-bit). Everything else stays
as in the source:

| | MKV | MP4 |
| --- | --- | --- |
| Audio | every track copied | every track copied; TrueHD becomes E-AC-3 640k (AAC above 5.1), PCM becomes FLAC |
| Embedded subtitles | every track copied, PGS/VobSub included | text tracks as MP4 text; PGS/VobSub cannot be stored in MP4 and are skipped with a warning |
| External `.srt`/`.ass` | added as tracks (cp1251 becomes UTF-8) | added as tracks |
| Chapters, metadata | kept | kept |
| Fonts attached to the source | kept | not supported by MP4 |

For Blu-ray rips with PGS subtitles pick MKV. `--dry-run` shows which
tracks are copied, re-encoded or skipped for each file.

```bash
vidforge -i /media/plex02/Movies -p archive-mkv-h265 --dry-run
```

## What's new in 7.3.1

- The wizard first asks "All tracks" or "Selected tracks"; the file
  analysis runs only for "Selected tracks".

- The track wizard shows the file with the most tracks instead of the
  first one, and no longer turns subtitles off for every file when that
  file has none.
- The "different tracks" hint now says that with everything ticked each
  file keeps all of its own tracks.

## What's new in 7.3

- Archive presets `archive-mkv-h265` and `archive-mp4-h265`: H.265 at the
  original resolution with every track carried over.
- Every track is now the default: commentary is no longer dropped unless
  you ask for it (`--drop-commentary`, preset field `drop_commentary`).
- The wizard ticks every track; with everything ticked each file keeps all
  of its own tracks, even when files differ.
- ffmpeg presets can embed external `.srt`/`.ass` as tracks (`{inputs}`).

## What's new in 7.2

- The wizard shows the real tracks from the files and lets you pick them
  from a list.
- Burning text subtitles with a custom colour, font and size
  (`--sub-color`, `--sub-font`, `--sub-size`, the `subtitle_style` field).
- Choosing tracks by number: `--audio-track`, `--sub-track`.
- External `.srt` files in cp1251 are read correctly.
- The whole interface is in English.

## What's new in 7.1

- Installs with pipx straight from the repository, command `vidforge`.
- Audio and subtitle selection by language, dropping commentary,
  external `.srt`/`.ass`, `none` / `soft` / `forced` / `burn` modes,
  `--dry-run`.
- `-burn` presets now burn the full subtitle track; the old behaviour
  (forced captions only) is `--subs forced`.
- ffmpeg presets no longer take audio "at random": VHS 320p and Pocket 480p
  keep one track (by `--audio-lang` or the default track), Archive 720p
  keeps all. Text subtitles are carried over as tracks.
- HandBrake presets keep chapters (`--markers`).
- `--for 2h30` and `--for 1.5h` are parsed correctly (previously 32 and 6 hours).
- `--jobs` together with the wizard recomputes threads per job.
- Two runs on the same folder no longer interfere with each other.
- ffmpeg presets do not require HandBrakeCLI.

# vidforge

Batch re-encoding of a video library for a tablet or a TV on top of
`HandBrakeCLI` and `ffmpeg`. A Python rewrite of the bash script
`fire_hd_handbrake.sh` (profile 6.2) with reworked file handling, track
selection, and presets with a file size known in advance.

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

### Which one do I need?

| I want | Preset | Result |
| --- | --- | --- |
| Movies for a TV | `movie-1080p-4gb` | about 4 GB each, 1080p H.265, every track |
| Movies for a TV, less space | `movie-1080p-2gb` | about 2 GB each |
| 4K movies with HDR for a 4K HDR TV | `movie-4k-12gb` | about 12 GB each, HDR kept |
| TV series for a TV | `series-1080p` | 1.2 GB per hour: 45 min = 920 MB |
| Movies for a tablet or phone | `movie-720p-1gb` | about 1 GB each, 720p, stereo |
| TV series for a tablet or phone | `series-720p` | 500 MB per hour: 45 min = 375 MB |
| Constant quality for Fire HD 8 | `firehd8-film-h265`, `firehd8-anim-h265` | the size depends on the movie |
| Constant quality for a TV, MP4 | `tv-film-h264`, `tv-film-h265` | the size depends on the movie |
| Subtitles drawn into the picture | `firehd8-film-h265-burn`, `tv-film-h264-burn` | cannot be turned off |
| Streaming to Twitch | `twitch-push` | 1080p25 at a constant 5600 kbit/s, 2.7 GB per hour |
| Shrink an archive, lose nothing | `archive-mkv-h265` | original resolution, every track |
| The smallest file possible | `pocket-480p`, `vhs-320p` | 160 or 50 MB per hour |

The wizard shows the same list in sections, each line with its purpose;
`vidforge --list-presets` prints it with the ids.

### File size known in advance

`movie-*` presets aim at a size per movie, `series-*` at a size per hour, so
that a season has even quality. The video bitrate is computed for each file:
the size minus audio and subtitles, divided by the duration, then two passes.

- The size is never padded: a source smaller than the target stays smaller, and
  a short clip does not grow to 4 GB.
- A very long movie or a dozen dubs may not fit. The picture then keeps a
  watchable minimum, the file comes out larger, and `--dry-run` says so.
  `--audio-lang rus,eng` leaves more room for the picture.
- On the TV presets AC-3, E-AC-3, AAC and MP3 are copied; DTS, TrueHD and FLAC
  become E-AC-3. To keep them as is, use `archive-mkv-h265`.
- They need ffprobe and HandBrake 1.7 or newer (older versions encode in one
  pass: the size is right, the quality lower).

`--dry-run` shows the expected size of every file. For another size, copy a
preset and change one number, see [docs/PRESETS.md](docs/PRESETS.md#file-size).

### HDR, old DVDs and TV recordings

Every built-in preset looks at the source and adds a filter only when the file
needs one. An ordinary movie is encoded exactly as before.

- **HDR** (HDR10, HLG) becomes SDR, otherwise it looks grey and washed out.
  `movie-4k-12gb` and the archive presets keep HDR.
- **Interlaced** video (DVD, TV recordings) is deinterlaced. AVI files do not
  say whether they are interlaced, so a few hundred frames are examined.
- **Dolby Vision profile 5** (some web releases) cannot be converted with the
  right colours: there is a warning, and with `--replace` the file is left alone.

### Where they come from

HandBrake presets are generated by `dev/generate_presets.py` from the bash
version recipes (`dev/recipes.py`), and a test checks that the files on
disk have not drifted from the code.

```bash
vidforge --list-presets          # ids, names and what each one is for
```

### Your own presets

The last line of the preset menu, or `vidforge presets`, opens a menu to add,
copy, edit and delete presets. To add one, paste a ready ffmpeg or HandBrakeCLI
command, whole or only its options:

```bash
vidforge presets add "My stream" --command '-c:v libx264 -b:v 4500k -c:a aac -b:a 160k'
vidforge presets copy twitch-push "Twitch 720p"   # a copy to change
vidforge presets edit twitch-720p                 # opens $EDITOR, checks the result
vidforge presets show twitch-720p                 # the command it runs
vidforge presets test twitch-720p                 # encodes two generated seconds
vidforge presets delete twitch-720p
```

Codec options are kept as typed; file names are replaced for every file. A new
or edited preset is tried out right away, and one that does not parse is never
saved over a working one. Editing a built-in preset saves your version, which is
used instead; delete it to get the original back. Everything is kept in
`~/.config/vidforge/presets/` and survives upgrades.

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

## When an original is deleted

Only with `--replace` (or "In place" in the wizard), and only when all of this
is true:

- the encoder finished without an error;
- ffprobe reads the result, its duration matches, and every chosen audio track
  is there;
- the result is smaller than the original. If not, the original stays, and the
  next run does not try again (`--allow-larger` turns this off);
- the original has not changed while it was being encoded;
- the result has been written to the disk and moved into place.

With a `movie-*` or `series-*` preset a file already within the target size is
not encoded at all: that would only lose quality. Everything left alone is
listed as skipped, with the reason in the run log.

MP4 cannot hold bitmap subtitles (PGS, VobSub). A file that would lose them is
left alone too: use an MKV preset, or say what to do with them, `--subs burn` or
`--subs none`. The same goes for a preset with fixed tracks, such as
`twitch-push` or an imported command: a file with more audio or subtitle tracks
than it keeps is never replaced.

## Layout

```
src/vidforge/
├── constants.py      extensions, prefixes; the version comes from pyproject.toml
├── config.py         EncodeConfig + enums, output path computation
├── deps.py           checks for HandBrakeCLI / ffmpeg / ffprobe
├── planner.py        number of jobs and threads from CPU and RAM
├── probe.py          ffprobe: integrity, duration, track list
├── picture.py        HDR and interlacing: which filters a source needs
├── sizing.py         bitrate for a file size known in advance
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
├── presetcli.py      the `vidforge presets` commands
├── presets/
│   ├── model.py      preset model and validation
│   ├── registry.py   finding and loading .toml files
│   ├── importer.py   an ffmpeg / HandBrakeCLI command -> preset arguments
│   ├── store.py      adding, copying, editing and deleting user presets
│   ├── check.py      test encode of a preset
│   └── builtin/      bundled presets
└── ui/
    ├── theme.py      palette
    ├── prompts.py    the look of questions, cancelling
    ├── wizard.py     questionary wizard
    ├── presetmenu.py preset management menu
    ├── trackwizard.py  track selection based on the real files
    ├── dashboard.py  live rich dashboard
    ├── plain.py      line-by-line output for cron/systemd
    └── report.py     final report
dev/                  HandBrake preset recipes and their generator (not packaged)
tests/
```

## Changes compared to the bash version

Fire HD 8 encoding parameters are untouched for ordinary SDR video (TV presets
got a higher peak bitrate in 7.4). File handling has changed:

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
limit logic (`tests/test_presets.py`), importing and managing presets
(`tests/test_presetstore.py`), track selection
(`tests/test_tracks.py`), target sizes (`tests/test_sizing.py`), HDR and
interlacing (`tests/test_picture.py`).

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

## What's new in 7.5

- `twitch-push`: constant bitrate files ready for streaming to Twitch.
- Presets are managed in the program: paste an ffmpeg or HandBrakeCLI command,
  copy, edit, delete, try out. In the wizard or with `vidforge presets`.
- `--replace` keeps the original when a preset with fixed tracks would drop some
  of its audio or subtitle tracks.

## What's new in 7.4

- Presets with a file size known in advance: `movie-1080p-4gb`,
  `movie-1080p-2gb`, `movie-4k-12gb`, `series-1080p`, `movie-720p-1gb`,
  `series-720p`.
- The preset menu is split into sections, every line says what the preset is
  for. Old ids keep working.
- HDR becomes SDR and interlaced video is deinterlaced, only where needed.
- `tv-*` presets: the peak bitrate is raised from 2500 to 10000 (H.264) and
  8000 kbit/s (H.265), so dark and busy scenes no longer fall apart. Files with
  such scenes are larger.
- `--replace` keeps the original when the result is not smaller, lacks an audio
  track, would lose bitmap subtitles, or the original changed meanwhile.
- Archive presets keep HDR10 metadata.
- A second run on a parent folder no longer deletes temporary files of a run
  that is still working.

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

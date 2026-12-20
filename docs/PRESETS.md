# Presets

A preset is a `.toml` file that describes an encoding command. The program
finds presets on its own and offers them in the menu.

## Where they live

| Path | Purpose |
| --- | --- |
| `src/vidforge/presets/builtin/*.toml` | shipped with the program |
| `~/.config/vidforge/presets/*.toml` | yours; override built-ins by `id` |
| `$VIDFORGE_PRESETS` | extra folders, separated by `:` |

To see what was found: `vidforge --list-presets`

## Minimal example

```toml
id = "my-tiny"                    # lowercase latin letters, digits, . - _
name = "My tiny format"           # shown in the menu
description = "What it is and when to use it"

engine = "ffmpeg"                 # ffmpeg | handbrake
suffix = "TINY"                   # movie.mkv -> movie_TINY.mp4
container = "mp4"
memory_per_job_mb = 700           # affects the number of parallel jobs
order = 50                        # lower means higher in the menu

[[pass]]
args = ["-i", "{input}", "-c:v", "libx265", "-crf", "30", "{output}"]
```

## Multiple passes

Each `[[pass]]` is a separate run. A pass with `analysis = true` only
collects statistics and must not write to `{output}`; the last pass cannot
be `analysis`. `weight` sets the relative cost of a pass, which is used to
compute the overall percentage.

```toml
[[pass]]
label = "analysis"
analysis = true
weight = 0.7
args = ["-i", "{input}", "-x265-params", "pass=1:stats={passlog}",
        "-an", "-f", "null", "{null}"]

[[pass]]
label = "encoding"
args = ["-i", "{input}", "-x265-params", "pass=2:stats={passlog}", "{output}"]
```

## Placeholders

| Placeholder | Value |
| --- | --- |
| `{input}` | the source file |
| `{output}` | the result (a temporary file, renamed after verification) |
| `{passlog}` | statistics file, one per job, removed automatically |
| `{workdir}` | the job's temporary folder |
| `{threads}` | computed number of threads per job |
| `{null}` | `/dev/null` |
| `{audio}` | selected audio tracks (HandBrake), as a separate argument |
| `{subtitles}` | selected subtitles (HandBrake), as a separate argument |
| `{inputs}` | external subtitle files as extra `-i` inputs (ffmpeg), right after `"-i", "{input}"` |
| `{maps}` | `-map` and per-track codecs for video, audio and subtitles (ffmpeg), as a separate argument |
| `{burn}` | tail of the `-vf` chain for burning subtitles (ffmpeg), usually empty |

`{audio}`, `{subtitles}`, `{inputs}` and `{maps}` must be separate list
items: they expand into several arguments or disappear entirely. `{inputs}`
has to come before any output option (ffmpeg would read those as options of
the extra input). Put `{maps}` after the generic codec options such as
`"-c:a", "copy"`: it may add per-track overrides (`-c:a:1 eac3` for a TrueHD
track in MP4), and in ffmpeg the later option wins. `{burn}` is appended to
the end of the filters: `"-vf", "scale=320:-2{burn}"`.

Arguments are passed to the process as a list, without a shell: spaces,
quotes and non-ASCII characters in paths need no escaping.

## Tracks

The program decides which tracks to take using `ffprobe`; the preset only
sets the defaults. The `--audio-lang`, `--sub-lang`, `--subs`,
`--drop-commentary`, `--keep-commentary`, `--no-external-subs` flags and the
wizard override them. By default every track of each file is taken.

```toml
subtitles = "soft"                # none | soft | forced | burn
audio_languages = ["rus", "eng"]  # in order; [] means all tracks
subtitle_languages = ["rus"]      # [] means any
audio_limit = 1                   # how many audio tracks to keep; 0 means all
drop_commentary = false           # true drops director's commentary
external_subtitles = true         # look for Movie.rus.srt / .ass next to it and in Subs/
# Styling of burned text subtitles; without this line they look as in the
# subtitles themselves. size: small | medium | large | pixels for a 720p frame.
subtitle_style = { color = "yellow", font = "DejaVu Sans", size = "medium" }
```

Languages are understood in any form: `ru`, `rus`, `russian`.

Burn styling works like this: text subtitles (embedded SRT/ASS or an
external file) are converted to ASS by ffmpeg, their styles are recoloured,
and that file is burned in: by HandBrake via `--ssa-burn`, by ffmpeg with the
`subtitles` filter. Subtitles that came from SRT get a new colour, font, size
and outline; a real styled ASS gets only a new colour and font, while sizes
and positions stay as the author made them. Bitmap PGS/VobSub subtitles are
burned as is.

Selection only works if `args` contain `{audio}`/`{subtitles}` (HandBrake)
or `{maps}` (ffmpeg). An old preset without them keeps working as before,
but track flags have no effect on it, and the program warns about that.

Subtitle modes:

| Mode | HandBrake | ffmpeg |
| --- | --- | --- |
| `none` | no subtitles | no subtitles |
| `soft` | as tracks; PGS is skipped in MP4 (kept in MKV); external .srt/.ass are added as tracks | MP4: text tracks as `mov_text`, PGS skipped; MKV: every track copied; external files are embedded if the preset has `{inputs}` |
| `forced` | burns forced captions (Foreign Audio Search) | not supported |
| `burn` | burns one full track: an external file wins over an embedded one, full wins over forced | the same for text tracks; does not burn PGS |

`vidforge --dry-run` shows which tracks will be chosen in each file and
warns when the requested language is missing.

## What is added automatically

`-hide_banner -nostdin -nostats -progress pipe:1 -y` is prepended to
`ffmpeg`. Progress is computed from `out_time` relative to the source
duration, so without `ffprobe` the per-file progress bar does not work.

For `handbrake` presets only the binary name is added.

## Parallelism

Two fields control how many files run at the same time:

```toml
memory_per_job_mb = 700   # memory appetite
cpu_per_job = 2           # how many cores a job actually uses
```

The number of jobs is `min(memory / memory_per_job_mb, cores / cpu_per_job)`.

`cpu_per_job` is an estimate, not a limit. The encoder parallelises work
within a frame, so the smaller the resolution, the fewer cores it can use:
a 320x180 frame has only three CTU rows, and there is nothing to spend more
than two or three threads on. Setting `4` for such presets leaves the machine
underused, hence `cpu_per_job = 2` for `vhs-320p` and `4` for the 720p and
1080p presets.

If the average CPU load turns out low after a run, the program suggests a
specific number in the final report. For a one-off run with another value:
`--jobs N`.

`{threads}` is the number of cores divided by the number of simultaneous
jobs. If the preset does not limit the encoder (`pools={threads}` for x265,
`threads={threads}` for x264/HandBrake), every job tries to use all cores
and they get in each other's way. Built-in presets have the limit set.

## Validation

A broken preset does not abort the run: it is skipped with a message and the
others keep working. Errors are also shown in `--list-presets`.

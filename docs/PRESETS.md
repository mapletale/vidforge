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

## Managing presets

`vidforge presets` opens a menu; the same is available as commands: `list`,
`add`, `copy`, `edit`, `show`, `test`, `delete` (`vidforge presets add --help`).
There is no need to write a file by hand.

`add` takes an ffmpeg or HandBrakeCLI command and turns it into a preset:

- the source and the result become `{input}` and `{output}`. With only options
  given, they are added;
- the container comes from the output name or `-f`, otherwise MKV; `--container`
  overrides it;
- `-y`, `-loglevel`, `-re` and a stream address are dropped, everything else is
  kept as typed. An extra input, such as a logo, is used for every file: give
  its full path;
- loops, pipes, several outputs and two-pass commands are refused.

The tracks of such a preset are fixed by the command. To choose tracks by
language, replace the `-map` options with `{maps}`; for HDR and interlaced
sources add the placeholders [below](#hdr-and-interlacing). `-threads {threads}`
keeps parallel jobs from competing for the CPU.

`edit` uses `$VISUAL` or `$EDITOR`; a graphical editor has to wait until the file
is closed, for example `EDITOR="code --wait"`. `add --file preset.toml` takes a
preset from another computer.

## Minimal example

```toml
id = "my-tiny"                    # lowercase latin letters, digits, . - _
name = "My tiny format"           # shown in the menu
group = "My presets"              # menu section, "Your presets" by default
purpose = "for the kitchen tablet" # one short line next to the name
description = "What it is and when to use it"

engine = "ffmpeg"                 # ffmpeg | handbrake
suffix = "TINY"                   # movie.mkv -> movie_TINY.mp4
container = "mp4"
memory_per_job_mb = 700           # affects the number of parallel jobs
order = 50                        # lower means higher in the menu

[[pass]]
args = ["-i", "{input}", "-c:v", "libx265", "-crf", "30", "{output}"]
```

`hidden = true` keeps a preset out of the wizard; `-p id` still works.

## File size

With a `[size]` table the video bitrate is computed for each file and put in
place of `{video_kbps}`:

```toml
[size]
movie_mb = 3072          # the whole file, 3 GB; or mb_per_hour = 1500
min_video_kbps = 1000    # a long movie outgrows the size rather than fall apart
max_video_kbps = 12000   # a short clip does not need more
audio_kbps = 160         # per track, if args encode audio with a fixed bitrate
```

Without `audio_kbps` (HandBrake presets only) the program itself adds `-E`,
`-B` and `--mixdown` after `{audio}`: compact tracks are copied, the rest become
E-AC-3, 5.1 at `surround_kbps` (448 by default).

The easiest way to get another size is to copy `movie-1080p-4gb.toml` and change
`id`, `name`, `suffix` and `movie_mb`.

## Streaming to Twitch

`twitch-push` writes files that already are what Twitch expects, so streaming
them takes no CPU:

```bash
ffmpeg -re -i Movie_TWITCH.mkv -c copy -f flv rtmp://live.twitch.tv/app/STREAM_KEY
```

It takes the first audio track. For another one, copy the preset and change
`0:a:0` to `0:a:1` for the second track, and so on.

## HDR and interlacing

`hdr = "sdr"` (default) converts HDR sources to SDR, `hdr = "keep"` leaves them.
The filters go where the template has these placeholders, and are empty for an
ordinary source:

| Placeholder | HandBrake | ffmpeg |
| --- | --- | --- |
| `{filters}` | `--comb-detect --decomb`, `--colorspace ...` | a complete `-vf ...`; only for templates without their own `-vf` |
| `{deinterlace}` | - | start of a `-vf` chain: `"{deinterlace}scale=1280:-2{tonemap}{burn}"` |
| `{tonemap}` | - | after scaling, before `{burn}` |
| `{hdr_metadata}` | - | end of `-x265-params`: HDR10 metadata when HDR is kept |

A preset without them works as before and leaves the picture alone.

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
| `{video_kbps}` | video bitrate computed from the `[size]` table |
| `{filters}`, `{deinterlace}`, `{tonemap}`, `{hdr_metadata}` | see [HDR and interlacing](#hdr-and-interlacing) |
| `{burn}` | tail of the `-vf` chain for burning subtitles (ffmpeg), usually empty |

`{audio}`, `{subtitles}`, `{inputs}`, `{maps}` and `{filters}` must be separate list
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

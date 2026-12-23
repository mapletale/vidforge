"""Entry point: argument parsing, wizard, plan, run, report."""

from __future__ import annotations

import argparse
import sys

from .constants import APP_NAME, APP_VERSION
from .deps import check_dependencies
from .tracks import (
    SubtitleMode,
    SubtitleStyle,
    TrackPick,
    TrackPolicy,
    parse_color,
    parse_languages,
    parse_size,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=APP_NAME,
        description="Batch video re-encoding (HandBrake / ffmpeg).",
        epilog="Without arguments, the interactive wizard starts.",
    )
    parser.add_argument("--version", action="version", version=APP_VERSION)

    what = parser.add_argument_group("what to process")
    what.add_argument("-i", "--input", metavar="DIR", help="folder with videos")
    what.add_argument("-p", "--preset", metavar="ID", help="preset id")
    what.add_argument(
        "--list-presets", action="store_true", help="list presets and exit"
    )
    what.add_argument(
        "--replace",
        action="store_true",
        help="encode in place, deleting the originals (an original is kept "
        "when the result is not smaller)",
    )
    what.add_argument(
        "--allow-larger",
        action="store_true",
        help="with --replace: replace even when the result is not smaller",
    )

    tracks = parser.add_argument_group(
        "tracks (default: as set in the preset)"
    )
    tracks.add_argument(
        "--audio-lang",
        metavar="LANGS",
        help="audio languages in order of preference, e.g. rus,eng; all = every track",
    )
    tracks.add_argument(
        "--sub-lang",
        metavar="LANGS",
        help="subtitle languages in order, e.g. rus; all = any",
    )
    tracks.add_argument(
        "--subs",
        choices=[mode.value for mode in SubtitleMode],
        help="subtitles: none = drop, soft = as tracks, forced = burn only "
        "forced captions, burn = burn a full track (an external .srt/.ass "
        "next to the movie wins over an embedded one)",
    )
    tracks.add_argument(
        "--audio-track",
        metavar="N[,M]",
        help="specific audio tracks by number, as shown by --dry-run",
    )
    tracks.add_argument(
        "--sub-track",
        metavar="N[,M]",
        help="specific subtitle tracks by number, as shown by --dry-run "
        "(burn takes the first one)",
    )
    tracks.add_argument(
        "--sub-color",
        metavar="COLOR",
        help="colour of burned text subtitles: yellow, white, cyan, "
        "green or #RRGGBB; none = as in the subtitles themselves",
    )
    tracks.add_argument(
        "--sub-font", metavar="FONT", help="burn font, e.g. \"DejaVu Sans\""
    )
    tracks.add_argument(
        "--sub-size",
        metavar="SIZE",
        help="burn size: small, medium, large or pixels for a 720p frame",
    )
    commentary = tracks.add_mutually_exclusive_group()
    commentary.add_argument(
        "--drop-commentary",
        action="store_true",
        help="drop commentary tracks (by default every track is kept)",
    )
    commentary.add_argument(
        "--keep-commentary",
        action="store_true",
        help="keep commentary tracks even if the preset drops them",
    )
    tracks.add_argument(
        "--no-external-subs",
        action="store_true",
        help="do not look for .srt/.ass next to the video",
    )
    tracks.add_argument(
        "--dry-run",
        action="store_true",
        help="show the plan and the chosen tracks without encoding anything",
    )

    limits = parser.add_argument_group("night mode")
    limits.add_argument("--batches", type=int, metavar="N", help="at most N waves")
    limits.add_argument("--files", type=int, metavar="N", help="at most N files")
    limits.add_argument(
        "--until", metavar="HH:MM", help="do not start new files after this time"
    )
    limits.add_argument(
        "--for", dest="for_", metavar="6h30m", help="work no longer than this"
    )

    how = parser.add_argument_group("how to run")
    how.add_argument("-j", "--jobs", type=int, metavar="N", help="parallel jobs")
    how.add_argument(
        "--nice", type=int, default=0, metavar="N", help="lower the priority (0-19)"
    )
    how.add_argument(
        "--idle-io", action="store_true", help="idle disk priority (ionice -c3)"
    )
    how.add_argument(
        "-y", "--yes", action="store_true", help="do not ask for confirmation"
    )
    how.add_argument(
        "--plain",
        action="store_true",
        help="line-by-line output instead of the live dashboard (for cron/systemd)",
    )
    return parser


def apply_track_flags(policy: TrackPolicy, args) -> TrackPolicy:
    """Command-line flags on top of the policy from the preset or the wizard."""
    from dataclasses import replace

    changes: dict = {}
    if args.audio_lang is not None:
        changes["audio_languages"] = parse_languages(args.audio_lang)
    if args.sub_lang is not None:
        changes["subtitle_languages"] = parse_languages(args.sub_lang)
    if args.subs:
        changes["subtitles"] = SubtitleMode(args.subs)
    if args.keep_commentary:
        changes["drop_commentary"] = False
    if args.drop_commentary:
        changes["drop_commentary"] = True
    if args.no_external_subs:
        changes["external_subtitles"] = False
    if args.audio_track:
        changes["audio_picks"] = _positions("audio", args.audio_track)
    if args.sub_track:
        changes["subtitle_picks"] = _positions("subtitle", args.sub_track)
    if args.sub_color is not None and args.sub_color.strip().lower() == "none":
        changes["style"] = None
    elif args.sub_color or args.sub_font or args.sub_size:
        base = policy.style or SubtitleStyle()
        changes["style"] = SubtitleStyle(
            color=parse_color(args.sub_color) if args.sub_color else base.color,
            font=args.sub_font.strip() if args.sub_font else base.font,
            size=parse_size(args.sub_size) if args.sub_size else base.size,
        )
    return replace(policy, **changes) if changes else policy


def _positions(kind: str, raw: str) -> tuple[TrackPick, ...]:
    """'2,1' -> tracks #2 and #1 (numbered from one, as --dry-run shows)."""
    picks = []
    for part in raw.replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        if not part.isdigit() or int(part) < 1:
            raise ValueError(f"track number must be a number from 1: {part!r}")
        picks.append(TrackPick(kind, position=int(part) - 1))
    return tuple(picks)


def _track_flags_given(args) -> bool:
    return any(
        (args.audio_lang is not None, args.sub_lang is not None, args.subs,
         args.keep_commentary, args.drop_commentary, args.no_external_subs,
         args.audio_track, args.sub_track, args.sub_color, args.sub_font, args.sub_size)
    )


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:  # errors in colours, sizes and track numbers are reported right away
        apply_track_flags(TrackPolicy(), args)
    except ValueError as error:
        print(f"Error in track flags: {error}", file=sys.stderr)
        return 2

    from rich.console import Console
    from rich.table import Table

    from .config import EncodeConfig, SaveMode
    from .cpustat import suggest_jobs
    from .discovery import build_plan, cleanup_stale
    from .journal import Journal, RunLog
    from .limits import WorkLimit, parse_clock, parse_duration
    from .planner import plan_parallelism
    from .presets.registry import ensure_user_dir, load_registry
    from .probe import Prober
    from .runner import Runner
    from .ui.dashboard import Dashboard
    from .ui.plain import PlainReporter
    from .ui.report import render_report
    from .ui.theme import VIDFORGE_THEME
    from .ui.wizard import (
        Cancelled,
        build_config,
        confirm_start,
        show_banner,
        show_conflicts,
        summary_panel,
    )
    from .utils import expand_user_path, free_space, human_size

    console = Console(theme=VIDFORGE_THEME, highlight=False)
    registry = load_registry()

    # ---- preset list -------------------------------------------------
    if args.list_presets:
        for title, presets in registry.grouped():
            table = Table(
                title=title, title_justify="left", border_style="panel.border"
            )
            table.add_column("id", style="key", no_wrap=True)
            table.add_column("name", style="value")
            table.add_column("what it is for")
            for preset in presets:
                purpose = preset.purpose
                if not preset.builtin:
                    purpose = f"{purpose} [muted]({preset.source})[/muted]".strip()
                table.add_row(preset.id, preset.name, purpose)
            console.print(table)
        console.print(f"[muted]Put your own presets in {ensure_user_dir()}[/muted]")
        for error in registry.errors:
            console.print(f"[err]Broken preset:[/err] {error}")
        return 0

    interactive = sys.stdin.isatty() and sys.stdout.isatty()
    plain = args.plain or not interactive

    if not plain:
        console.clear()
        show_banner(console)

    # ---- dependencies ------------------------------------------------
    report = check_dependencies()
    for name in report.missing_optional:
        hint = report.hints[name]
        console.print(f"[warn]Missing {name}.[/warn] [muted]{hint}[/muted]")
    for error in registry.errors:
        console.print(f"[warn]Preset skipped:[/warn] {error}")

    # ---- configuration -----------------------------------------------
    if args.input:
        input_dir = expand_user_path(args.input)
        if not input_dir.is_dir():
            console.print(f"[err]Folder not found:[/err] {input_dir}")
            return 1

        if not args.preset:
            console.print(
                "[err]--input also requires --preset.[/err] List: --list-presets"
            )
            return 1
        preset = registry.get(args.preset)
        if preset is None:
            console.print(
                f"[err]No preset with id {args.preset!r}.[/err] "
                "List: --list-presets"
            )
            return 1

        try:
            limit = WorkLimit(
                files=args.files,
                batches=args.batches,
                until=parse_clock(args.until) if args.until else None,
                duration=parse_duration(args.for_) if args.for_ else None,
            )
        except ValueError as error:
            console.print(f"[err]Error in limit:[/err] {error}")
            return 1

        parallel = plan_parallelism(
            memory_per_job_mb=preset.memory_per_job_mb,
            cpu_per_job=preset.cpu_per_job,
            jobs_override=args.jobs,
        )
        config = EncodeConfig(
            input_dir=input_dir.resolve(),
            preset=preset,
            save_mode=SaveMode.REPLACE if args.replace else SaveMode.SEPARATE,
            jobs=parallel.jobs,
            threads_per_job=parallel.threads_per_job,
            limit=limit,
            nice=args.nice,
            idle_io=args.idle_io,
            allow_larger=args.allow_larger,
            track_policy=apply_track_flags(preset.tracks, args),
        )
    else:
        if not interactive:
            console.print(
                "[err]No terminal for the wizard.[/err] "
                "Pass --input and --preset."
            )
            return 1
        try:
            config = build_config(console, registry)
        except (Cancelled, KeyboardInterrupt):
            console.print("[muted]Cancelled.[/muted]")
            return 0
        config = replace_runtime_flags(config, args)

    engine_report = check_dependencies((config.preset.engine.binary,))
    if not engine_report.ok:
        for name in engine_report.missing_required:
            console.print(
                f"[err]Required tool not found:[/err] {name}\n"
                f"[muted]{engine_report.hints[name]}[/muted]"
            )
        return 1
    if config.preset.size is not None and not report.has_ffprobe:
        console.print(
            "[err]This preset requires ffprobe:[/err] the bitrate for the "
            "target size is computed from the duration."
        )
        return 1
    if config.replace and not report.has_ffprobe:
        console.print(
            "[err]Replacing originals requires ffprobe:[/err] without it "
            "the result's duration cannot be checked before deletion."
        )
        return 1

    if _track_flags_given(args) and not config.preset.supports_tracks:
        console.print(
            f"[warn]Preset {config.preset.id} does not support track selection[/warn] "
            "[muted](its args have no {audio}/{subtitles}/{maps}), so the "
            "track flags have no effect.[/muted]"
        )

    # Two runs on the same folder would delete each other's temporary files.
    from .journal import RunLock

    lock = RunLock.acquire(config.output_dir)
    if lock is None:
        console.print(
            f"[err]Another {APP_NAME} run is already working on {config.output_dir}"
            ".[/err]"
        )
        return 1

    # ---- plan --------------------------------------------------------
    journal = Journal()
    prober = Prober()
    plan = build_plan(config, journal, prober)

    if not plan.tasks:
        console.print("[err]No video files found in the chosen folder.[/err]")
        return 1

    if not plain:
        show_conflicts(console, plan)

    if args.dry_run:
        if plan.pending:
            show_dry_run(console, config, plan, prober)
        else:
            console.print("[ok]Everything is already processed, nothing to do.[/ok]")
        return 0

    if not config.replace:
        try:
            config.output_dir.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            console.print(f"[err]Could not create the output folder:[/err] {error}")
            return 1

    free_bytes = free_space(config.output_dir)
    if not plain:
        console.print(summary_panel(config, plan, free_bytes))

    if not plan.pending:
        console.print("[ok]Everything is already processed, nothing to do.[/ok]")
        return 0

    estimated_need = int(plan.pending_input_size * 0.6)
    if free_bytes and free_bytes < estimated_need:
        console.print(
            f"[warn]Low disk space:[/warn] {human_size(free_bytes)} free, "
            f"about {human_size(estimated_need)} expected to be needed."
        )

    if not args.yes:
        try:
            if not confirm_start():
                console.print("[muted]Cancelled.[/muted]")
                return 0
        except KeyboardInterrupt:
            return 0

    if plan.stale_temp_files:
        removed = cleanup_stale(plan.stale_temp_files)
        console.print(f"[muted]Removed unfinished files: {removed}[/muted]")

    # ---- work --------------------------------------------------------
    run_log = RunLog()
    run_log.write(f"Run {APP_NAME}: {config.profile_id}")
    run_log.write(f"Source: {config.input_dir}")
    run_log.write(f"Destination: {config.output_dir}")

    reporter = (
        PlainReporter(console, config, plan)
        if plain
        else Dashboard(console, config, plan)
    )
    runner = Runner(config, plan, reporter, journal, run_log, prober)
    if not config.limit.unlimited:
        reporter.limit_status = runner.gate.status

    try:
        elapsed = runner.run()
    except KeyboardInterrupt:
        console.print("\n[warn]Interrupted by user.[/warn]")
        elapsed = 0.0

    utilisation = reporter.cpu.snapshot()
    advice = ""
    if utilisation.known and not args.jobs:
        parallel_now = plan_parallelism(
            memory_per_job_mb=config.preset.memory_per_job_mb,
            cpu_per_job=config.preset.cpu_per_job,
        )
        memory_cap = max(1, parallel_now.memory_mb // max(
            config.preset.memory_per_job_mb, 1
        ))
        proposed = suggest_jobs(
            utilisation.average, config.jobs, parallel_now.cores, memory_cap
        )
        if proposed:
            advice = (
                f"[warn]The CPU is not fully loaded "
                f"({utilisation.average:.0f}%).[/warn]\n"
                f"[muted]Small resolutions parallelise poorly within "
                f"one file: what helps is not more threads but more "
                f"simultaneous jobs.\nTry: [/muted]"
                f"[value]--jobs {proposed}[/value]"
                f"[muted] (now {config.jobs}).[/muted]"
            )
            run_log.write(
                f"Average CPU load {utilisation.average:.0f}%, "
                f"advice: --jobs {proposed}"
            )

    render_report(console, plan, elapsed, run_log, utilisation, advice)
    run_log.write("Finished")

    failed = sum(1 for task in plan.tasks if task.state.value == "failed")
    return 1 if failed else 0


def replace_runtime_flags(config, args):
    """Priority, job and track flags also work together with the wizard."""
    from dataclasses import replace

    from .planner import plan_parallelism

    changes = {}
    if args.nice:
        changes["nice"] = args.nice
    if args.idle_io:
        changes["idle_io"] = True
    if args.allow_larger:
        changes["allow_larger"] = True
    if args.jobs:
        # Threads per job are recomputed for the new number of jobs,
        # otherwise the CPU would be overloaded.
        parallel = plan_parallelism(
            memory_per_job_mb=config.preset.memory_per_job_mb,
            cpu_per_job=config.preset.cpu_per_job,
            jobs_override=max(1, args.jobs),
        )
        changes["jobs"] = parallel.jobs
        changes["threads_per_job"] = parallel.threads_per_job
    if _track_flags_given(args):
        changes["track_policy"] = apply_track_flags(config.tracks, args)
    return replace(config, **changes) if changes else config


def show_dry_run(console, config, plan, prober) -> None:
    """What will be done with each file, without encoding."""
    import tempfile
    from pathlib import Path

    from rich.markup import escape

    from .worker import CannotEncode, plan_encode, reason_to_keep, select_for

    console.print(
        f"[brand]Dry run[/brand] · {config.preset.name} · "
        f"files to process: {len(plan.pending)}"
    )
    if config.preset.supports_tracks:
        console.print(f"[muted]Policy: {config.tracks.describe()}[/muted]")
    for task in plan.pending:
        console.print(f"\n[value]{escape(str(task.source))}[/value]")
        console.print(f"  [muted]→ {escape(str(task.target))}[/muted]")
        selection = select_for(config, prober, task.source)
        if selection is None:
            console.print("  [muted]tracks are fixed in the preset itself[/muted]")
        with tempfile.TemporaryDirectory(prefix="vidforge-dry-") as linkdir:
            try:
                encode = plan_encode(
                    config, prober, task.source, Path(linkdir), selection
                )
            except CannotEncode as error:
                console.print(f"  [err]{escape(str(error))}[/err]")
                continue
        keep = reason_to_keep(config, encode, task.size)
        if keep:
            console.print(f"  [warn]{escape(keep)}[/warn]")
            continue
        for line in encode.lines:
            style = "warn" if line.startswith("!") else "muted"
            console.print(f"  [{style}]{escape(line)}[/{style}]")


if __name__ == "__main__":
    raise SystemExit(main())

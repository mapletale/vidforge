"""A test encode: does the encoder accept the preset at all?

Two generated seconds go through the same code as a real file, so a typo in
an option shows up right away and not in the middle of a night run.
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path

from ..config import EncodeConfig, SaveMode
from ..discovery import Task, TaskState
from ..journal import Journal, RunLog
from ..probe import Prober
from ..worker import Transcoder, WorkerContext
from .model import Preset

TIMEOUT_SEC = 90


@dataclass(frozen=True, slots=True)
class CheckResult:
    #: None: the check could not be made.
    ok: bool | None
    detail: str = ""


def _make_sample(path: Path) -> bool:
    command = [
        "ffmpeg", "-v", "error", "-nostdin", "-y",
        "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=25:duration=2",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=2",
        "-c:v", "mpeg4", "-q:v", "3", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-ac", "2", str(path),
    ]
    try:
        subprocess.run(command, check=True, capture_output=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return False
    return True


def _last_lines(folder: Path, count: int = 6) -> str:
    """The end of the encoder log, where it says what it did not like."""
    logs = sorted(folder.rglob("0*.log"))
    if not logs:
        return ""
    lines = logs[-1].read_text(encoding="utf-8", errors="replace").splitlines()
    useful = [
        line
        for line in lines
        if line.strip() and str(folder) not in line and "exit code" not in line
    ]
    return "\n".join(useful[-count:])


def check_preset(preset: Preset, timeout: float = TIMEOUT_SEC) -> CheckResult:
    for binary in ("ffmpeg", preset.engine.binary):
        if shutil.which(binary) is None:
            return CheckResult(None, f"{binary} is not installed")

    with tempfile.TemporaryDirectory(prefix="vidforge-check-") as folder:
        root = Path(folder)
        source = root / "in" / "sample.mkv"
        source.parent.mkdir()
        if not _make_sample(source):
            return CheckResult(None, "ffmpeg could not generate a sample")
        config = EncodeConfig(
            input_dir=source.parent,
            preset=preset,
            save_mode=SaveMode.SEPARATE,
            jobs=1,
            threads_per_job=2,
        )
        transcoder = Transcoder(
            WorkerContext(
                config=config,
                journal=Journal(root / "journal.jsonl"),
                run_log=RunLog(root / "runs"),
                prober=Prober(),
                cancel_event=threading.Event(),
            )
        )
        task = Task(
            source=source,
            target=root / "out" / config.target_name(source),
            size=source.stat().st_size,
        )
        # Something like -stream_loop -1 would never end by itself.
        timer = threading.Timer(timeout, transcoder.cancel_all)
        timer.start()
        try:
            transcoder.process(task)
        except KeyboardInterrupt:
            transcoder.cancel_all()
            raise
        finally:
            timer.cancel()
        if task.state is TaskState.SUCCESS:
            return CheckResult(True)
        if task.state is TaskState.CANCELLED:
            return CheckResult(False, f"no result after {timeout:.0f} seconds")
        reason = task.reason.split(", log:")[0]  # the log is deleted right away
        return CheckResult(False, f"{reason}\n{_last_lines(root)}".strip())

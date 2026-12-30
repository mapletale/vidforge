"""Journal: state of processed files and run logs.

Nothing is written next to the videos: no marker or `.log` files.
Everything lives in the XDG state directory, so the library stays clean
and information about past runs survives restarts.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .constants import APP_NAME


def state_dir() -> Path:
    base = os.environ.get("XDG_STATE_HOME")
    root = Path(base) if base else Path.home() / ".local" / "state"
    path = root / APP_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


@dataclass(frozen=True, slots=True)
class Fingerprint:
    """File fingerprint: path + size + mtime."""

    path: str
    size: int
    mtime: int

    @classmethod
    def of(cls, path: Path) -> Fingerprint | None:
        try:
            stat = path.stat()
        except OSError:
            return None
        return cls(str(path.resolve()), stat.st_size, int(stat.st_mtime))

    def as_dict(self) -> dict:
        return {"path": self.path, "size": self.size, "mtime": self.mtime}


class Journal:
    """JSONL journal of files we have already produced.

    The key is the absolute output path. A matching size and mtime means
    the file has not been touched since, so it does not need re-encoding.
    This replaces the `.donemark` files of the bash version.
    """

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or (state_dir() / "produced.jsonl")
        self._lock = threading.Lock()
        self._index: dict[str, dict] = {}
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            with self.path.open("r", encoding="utf-8") as handle:
                for line in handle:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        record = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    key = record.get("path")
                    if key:
                        self._index[key] = record
        except OSError:
            self._index = {}

    def was_produced(self, path: Path, profile_id: str | None = None) -> bool:
        fingerprint = Fingerprint.of(path)
        if fingerprint is None:
            return False
        record = self._index.get(fingerprint.path)
        if record is None or record.get("kept"):
            return False
        if not self._unchanged(record, fingerprint):
            return False
        return profile_id is None or record.get("profile") == profile_id

    def was_kept(self, path: Path, profile_id: str) -> bool:
        """An original this preset could not make smaller: do not try again."""
        fingerprint = Fingerprint.of(path)
        if fingerprint is None:
            return False
        record = self._index.get(fingerprint.path)
        return (
            record is not None
            and bool(record.get("kept"))
            and record.get("profile") == profile_id
            and self._unchanged(record, fingerprint)
        )

    @staticmethod
    def _unchanged(record: dict, fingerprint: Fingerprint) -> bool:
        return (
            record.get("size") == fingerprint.size
            and abs(record.get("mtime", 0) - fingerprint.mtime) <= 2
        )

    def record(self, path: Path, profile_id: str, source_size: int) -> None:
        self._store(path, {"profile": profile_id, "source_size": source_size})

    def record_kept(self, path: Path, profile_id: str) -> None:
        self._store(path, {"profile": profile_id, "kept": True})

    def _store(self, path: Path, details: dict) -> None:
        fingerprint = Fingerprint.of(path)
        if fingerprint is None:
            return
        record = fingerprint.as_dict() | details | {"ts": int(time.time())}
        with self._lock:
            self._index[fingerprint.path] = record
            try:
                with self.path.open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps(record, ensure_ascii=False) + "\n")
                    handle.flush()
                    os.fsync(handle.fileno())
            except OSError:
                pass

    def forget(self, path: Path) -> None:
        with self._lock:
            self._index.pop(str(path.resolve()), None)


class RunLog:
    """Directory of one run: a shared log + a separate HandBrake log per file."""

    def __init__(self, root: Path | None = None) -> None:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        self.dir = (root or (state_dir() / "runs")) / stamp
        self.dir.mkdir(parents=True, exist_ok=True)
        self.summary_path = self.dir / "run.log"
        self._lock = threading.Lock()
        self._counter = 0

    def write(self, message: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        with self._lock:
            try:
                with self.summary_path.open("a", encoding="utf-8") as handle:
                    handle.write(f"{stamp} {message}\n")
            except OSError:
                pass

    def encoder_log_path(self, source: Path) -> Path:
        """Unique log name, so equal names in different folders do not clash."""
        with self._lock:
            self._counter += 1
            index = self._counter
        safe = "".join(
            char if char.isalnum() or char in "-_." else "_"
            for char in source.name
        )[:80]
        return self.dir / f"{index:04d}_{safe}.log"


class RunLock:
    """Prevents two runs from working on the same output directory.

    Otherwise the second run would delete the first run's temporary files
    on start as "unfinished". The lock is released automatically when the
    process exits, even if it crashes.
    """

    def __init__(self, handle) -> None:
        self._handle = handle

    @classmethod
    def acquire(cls, output_dir: Path) -> RunLock | None:
        try:
            import fcntl
        except ImportError:  # pragma: no cover - not POSIX
            return cls(None)
        key = hashlib.sha1(str(output_dir.resolve()).encode("utf-8")).hexdigest()[:16]
        locks = state_dir() / "locks"
        locks.mkdir(parents=True, exist_ok=True)
        handle = (locks / f"{key}.lock").open("a+", encoding="utf-8")
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            return None
        handle.seek(0)
        handle.truncate()
        handle.write(f"{os.getpid()} {output_dir}\n")
        handle.flush()
        return cls(handle)

    def release(self) -> None:
        if self._handle is not None:
            self._handle.close()
            self._handle = None

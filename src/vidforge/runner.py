"""Orchestration: worker pool, run limits, Ctrl+C handling."""

from __future__ import annotations

import signal
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from time import monotonic

from .config import EncodeConfig
from .discovery import Plan, Task, TaskState
from .journal import Journal, RunLog
from .limits import LimitGate
from .probe import Prober
from .worker import Transcoder, WorkerContext


class Runner:
    def __init__(
        self,
        config: EncodeConfig,
        plan: Plan,
        dashboard,
        journal: Journal,
        run_log: RunLog,
        prober: Prober,
    ) -> None:
        self.config = config
        self.plan = plan
        self.dashboard = dashboard
        self.run_log = run_log
        self.cancel_event = threading.Event()
        self.gate = LimitGate(config.limit, config.jobs)
        self.transcoder = Transcoder(
            WorkerContext(
                config=config,
                journal=journal,
                run_log=run_log,
                prober=prober,
                cancel_event=self.cancel_event,
            )
        )
        self._interrupts = 0
        self._limit_announced = False

    # ------------------------------------------------------------------

    def _handle_sigint(self, signum, frame) -> None:  # noqa: ARG002
        self._interrupts += 1
        if self._interrupts == 1:
            # Flag first: a worker must see the cancel before it can commit.
            self.cancel_event.set()
            self.dashboard.note(
                "[warn]Stopping: current files are aborted, originals stay "
                "untouched. Press Ctrl+C again to exit immediately.[/warn]"
            )
            self.run_log.write("INTERRUPTED by Ctrl+C")
            threading.Thread(
                target=self.transcoder.cancel_all, daemon=True
            ).start()
        else:
            raise KeyboardInterrupt

    def _handle_terminate(self, signum, frame) -> None:  # noqa: ARG002
        """SIGHUP (lost SSH/terminal) and SIGTERM: stop encoders, then exit."""
        self.cancel_event.set()
        self.run_log.write(f"INTERRUPTED by signal {signum}")
        self.transcoder.cancel_all()
        raise KeyboardInterrupt

    def _run_one(self, task: Task) -> Task:
        # The limit is checked before a file starts and never interrupts
        # an encode already in progress.
        allowed, reason = self.gate.take()
        if not allowed:
            task.state = TaskState.DEFERRED
            task.reason = reason
            if not self._limit_announced:
                self._limit_announced = True
                self.dashboard.note(
                    f"[warn]Stopped by limit: {reason}. "
                    "The rest is left for the next run.[/warn]"
                )
                self.run_log.write(f"LIMIT     {reason}")
            self.dashboard.on_finish(task)
            return task

        self.dashboard.on_start(task)
        try:
            return self.transcoder.process(task, self.dashboard.on_progress)
        except Exception as error:  # noqa: BLE001 - a worker must not crash the pool
            task.state = TaskState.FAILED
            task.reason = f"internal error: {error!r}"
            self.run_log.write(f"EXCEPTION {task.source} - {error!r}")
            return task
        finally:
            if task.state is TaskState.SKIPPED and not task.encoded:
                # Otherwise a few small movies would use up "3 files a night"
                # every night, and the rest would never get their turn.
                self.gate.give_back()
            self.dashboard.on_finish(task)

    # ------------------------------------------------------------------

    def run(self) -> float:
        pending = self.plan.pending
        started = monotonic()
        if not pending:
            return 0.0

        if not self.config.limit.unlimited:
            self.run_log.write(
                f"Run limit: {self.config.limit.describe(self.config.jobs)}"
            )

        previous_handler = None
        previous_other: dict[int, object] = {}
        try:
            previous_handler = signal.getsignal(signal.SIGINT)
            signal.signal(signal.SIGINT, self._handle_sigint)
            for sig in (signal.SIGHUP, signal.SIGTERM):
                previous_other[sig] = signal.getsignal(sig)
                signal.signal(sig, self._handle_terminate)
        except ValueError:
            previous_handler = None  # not the main thread: signals unavailable

        self.dashboard.begin()
        try:
            with ThreadPoolExecutor(
                max_workers=self.config.jobs, thread_name_prefix="encode"
            ) as pool:
                futures: list[Future[Task]] = [
                    pool.submit(self._run_one, task) for task in pending
                ]
                for future in futures:
                    future.result()
        except KeyboardInterrupt:
            self.cancel_event.set()
            self.transcoder.cancel_all()
            raise
        finally:
            self.dashboard.finish()
            if previous_handler is not None:
                signal.signal(signal.SIGINT, previous_handler)
            for sig, handler in previous_other.items():
                signal.signal(sig, handler)

        return monotonic() - started

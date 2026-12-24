"""Background threads that take slow work off the recorder's sampling tick.

A tick reads the car, and while it sends an alert or rebuilds drives no position is
written and no arrival at the garage is seen. That work is handed to a Lane instead:
one thread doing its jobs in the order they were given.
"""

from __future__ import annotations

import logging
import queue
import threading

LOG = logging.getLogger("carcommand.workers")


def steps(log: logging.Logger, *jobs) -> None:
    """Run each (label, function, *args) in turn; one that fails is logged and the rest still run."""
    for label, fn, *args in jobs:
        try:
            fn(*args)
        except Exception as err:  # noqa: BLE001
            log.warning("%s: %s", label, err)


class Lane:
    """One thread and its queue. Until start(), and after stop(), submit() runs the job at once on the
    caller's thread, so nothing handed over is ever dropped for want of a thread."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.jobs: queue.Queue = queue.Queue()
        self.waiting: dict = {}  # key -> the newest job given under it, not yet begun
        self.lock = threading.Lock()
        self.thread: threading.Thread | None = None

    def start(self) -> None:
        with self.lock:
            if self.thread is None:
                self.thread = threading.Thread(target=self._run, name=self.name, daemon=True)
                self.thread.start()

    def submit(self, fn, *args, key=None) -> None:
        """Queue a job. With a `key`, a job still waiting under it is replaced by this one, so work
        that takes longer than the gap between two ticks does not pile up."""
        with self.lock:
            if self.thread is not None:
                if key is None:
                    self.jobs.put((None, (fn, args)))
                else:
                    if key not in self.waiting:
                        self.jobs.put((key, None))
                    self.waiting[key] = (fn, args)
                return
        steps(LOG, (self.name, fn, *args))

    def _run(self) -> None:
        while (item := self.jobs.get()) is not None:
            key, job = item
            if key is not None:
                with self.lock:
                    job = self.waiting.pop(key, None)
            if job:
                steps(LOG, (self.name, job[0], *job[1]))

    def stop(self, timeout: float, finish: bool = True) -> None:
        """Wait up to `timeout` seconds for the thread. `finish` does every job already queued first;
        without it they are dropped, for work the next start does again."""
        with self.lock:
            thread, self.thread = self.thread, None
            if thread is None:
                return
            if not finish:
                self.waiting.clear()
                while not self.jobs.empty():
                    self.jobs.get_nowait()
            self.jobs.put(None)
        thread.join(timeout)
        if thread.is_alive():
            LOG.warning("%s: still working at shutdown", self.name)

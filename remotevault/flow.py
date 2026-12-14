"""Keeping terminal I/O off the UI thread, in both directions.

InputWriter: keystrokes and pastes are written by a background thread. Writing to a
program that isn't reading (a busy shell, a full SSH window, a stalled serial line)
can block, and the window must never freeze while that happens.

OutputGate: a reader thread may only have a few chunks of output waiting for the UI.
Without a limit, `cat` of a huge file queues the whole file in memory and the window
stays sluggish for minutes. With it, the program is slowed down to the speed the
terminal can draw (the same backpressure a normal terminal applies), and Ctrl+C
takes effect right away.
"""
from __future__ import annotations

import queue
import threading
from typing import Callable

from PySide6.QtCore import QObject, Slot


class InputWriter:
    """Runs writes, in order, on a background thread."""

    def __init__(self, write: Callable[[bytes], object], name: str = "input-writer"):
        self._write = write
        self._q: queue.SimpleQueue = queue.SimpleQueue()
        self._closed = False
        threading.Thread(target=self._run, name=name, daemon=True).start()

    def send(self, data: bytes) -> None:
        if data and not self._closed:
            self._q.put(data)

    def call(self, fn: Callable[[], object]) -> None:
        """Run fn on the writer thread, after any input queued before it (e.g. a serial break)."""
        if not self._closed:
            self._q.put(fn)

    def close(self) -> None:
        """Drop input that hasn't been written yet and stop the thread."""
        self._closed = True
        self._q.put(None)

    def _run(self) -> None:
        while True:
            item = self._q.get()
            if item is None or self._closed:
                return
            try:
                if callable(item):
                    item()
                else:
                    self._write(item)
            except Exception:  # noqa: BLE001 - the session's reader reports a dead connection
                pass


class OutputGate(QObject):
    """Limits how many output chunks a reader thread can have queued for the UI.

    The reader calls wait_turn() before emitting each chunk. Connect the session's
    data signal to done() *before* any other receiver; Qt then runs done() on the UI
    thread as each chunk is delivered, which lets the reader send the next one.
    """

    def __init__(self, max_pending: int = 2):
        super().__init__()
        self._sem = threading.Semaphore(max_pending)
        self._closed = threading.Event()

    def wait_turn(self) -> bool:
        """Reader thread: block until the UI has room. False once the session is closing."""
        while not self._closed.is_set():
            if self._sem.acquire(timeout=0.25):
                return True
        return False

    @Slot(bytes)
    def done(self, _data: bytes = b"") -> None:
        self._sem.release()

    def close(self) -> None:
        """Unblock the reader for good (the session is closing)."""
        self._closed.set()

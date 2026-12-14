"""Local shell on a pseudo-terminal, for macOS and Linux.

Same interface as conpty.PseudoConsoleProcess (the Windows version): read() blocks until
output is available and returns b"" once the shell is gone; write/resize/terminate may be
called from any thread.
"""
from __future__ import annotations

import fcntl
import os
import pty
import select
import signal
import struct
import termios
import threading
import time

from .platform_utils import child_environment


class PseudoConsoleProcess:
    def __init__(self, argv: list[str], cols: int = 80, rows: int = 24, cwd: str | None = None):
        if not argv:
            raise ValueError("no command")
        self._closed = False
        self._fd_closed = False
        self._lock = threading.Lock()
        self._exit_code: int | None = None
        env = child_environment()
        env.setdefault("TERM", "xterm-256color")
        env.setdefault("COLORTERM", "truecolor")
        env.setdefault("LANG", "en_US.UTF-8")
        env.pop("PROMPT_COMMAND", None)  # may be set for a different terminal

        pid, fd = pty.fork()  # the child gets the slave as its controlling terminal
        if pid == 0:
            # child: only tiny, exec-or-exit code may run here
            try:
                if cwd:
                    try:
                        os.chdir(cwd)
                    except OSError:
                        pass
                os.execvpe(argv[0], argv, env)
            except OSError as e:
                os.write(2, f"could not start {argv[0]}: {e}\n".encode())
            os._exit(127)

        self.pid = pid
        self._fd = fd
        # non-blocking, so a write never waits inside os.write (see write())
        fcntl.fcntl(fd, fcntl.F_SETFL, fcntl.fcntl(fd, fcntl.F_GETFL) | os.O_NONBLOCK)
        self.resize(cols, rows)

    # ------------------------------------------------------------------ io
    def read(self, n: int = 65536) -> bytes:
        """Block until output is available. Returns b"" once the shell has gone away."""
        while True:
            if self._closed:
                return b""
            try:
                r, _, _ = select.select([self._fd], [], [], 0.5)
            except (OSError, ValueError):
                return b""
            if not r:
                continue
            try:
                data = os.read(self._fd, n)
            except BlockingIOError:
                continue
            except OSError:  # EIO on Linux when the last slave handle closes
                return b""
            return data  # b"" on macOS at end of file

    def write(self, data: bytes) -> None:
        """Write everything, waiting while the program isn't reading. Gives up once closed.

        Waits with select() instead of a blocking write and without holding the lock, so
        close_console() is never stuck behind a write to a program that stopped reading.
        """
        view = memoryview(data)
        while view:
            if self._closed or self._fd_closed:
                return
            try:
                _, w, _ = select.select([], [self._fd], [], 0.25)
                if not w:
                    continue
                with self._lock:
                    if self._closed or self._fd_closed:
                        return
                    done = os.write(self._fd, view[:4096])  # at most a pipe-buffer's worth
            except BlockingIOError:
                continue
            except (OSError, ValueError):
                return
            view = view[done:]

    def resize(self, cols: int, rows: int) -> None:
        with self._lock:
            if self._closed or self._fd_closed:
                return
            try:
                fcntl.ioctl(self._fd, termios.TIOCSWINSZ, struct.pack("HHHH", max(rows, 2), max(cols, 2), 0, 0))
            except OSError:
                pass

    # ------------------------------------------------------------ lifetime
    def terminate(self) -> None:
        """Ask the shell to quit (hang-up, like closing a terminal window); force it after a while."""
        if self._exit_code is not None:
            return
        try:
            os.kill(self.pid, signal.SIGHUP)
        except OSError:
            return

        def force():
            time.sleep(3)
            if self._exit_code is None:
                try:
                    os.killpg(self.pid, signal.SIGKILL)
                except OSError:
                    pass

        threading.Thread(target=force, name="shell-kill", daemon=True).start()

    def wait(self) -> int:
        """Block until the shell exits; returns its exit code."""
        if self._exit_code is not None:
            return self._exit_code
        try:
            _, status = os.waitpid(self.pid, 0)
        except ChildProcessError:
            status = 0
        self._exit_code = os.waitstatus_to_exitcode(status) if hasattr(os, "waitstatus_to_exitcode") \
            else (status >> 8)
        return self._exit_code

    def close_console(self) -> None:
        """Stop accepting input; read() returns b"" shortly after."""
        with self._lock:
            self._closed = True

    def close_output(self) -> None:
        # under the lock, so a write can't use the fd number after it's closed (and reused)
        with self._lock:
            if self._fd_closed:
                return
            self._fd_closed = True
            try:
                os.close(self._fd)
            except OSError:
                pass

    def close(self) -> None:
        self.terminate()
        if self._exit_code is None:
            self.wait()
        self.close_console()
        self.close_output()

"""Minimal Windows pseudo-console (ConPTY) wrapper using ctypes.

ConPTY (Windows 10 1809+) is what Windows Terminal uses: the shell runs on a
hidden console, and we exchange VT-encoded text with it over two pipes. That
lets cmd.exe and PowerShell run inside our own terminal widget with no extra
packages.
"""
from __future__ import annotations

import ctypes
import sys
import threading
from ctypes import wintypes

from .platform_utils import child_environment

IS_WINDOWS = sys.platform == "win32"

if IS_WINDOWS:
    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)

    HPCON = wintypes.HANDLE
    EXTENDED_STARTUPINFO_PRESENT = 0x00080000
    CREATE_UNICODE_ENVIRONMENT = 0x00000400
    PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE = 0x00020016
    STARTF_USESTDHANDLES = 0x00000100
    INFINITE = 0xFFFFFFFF
    WAIT_OBJECT_0 = 0
    ERROR_BROKEN_PIPE = 109

    class COORD(ctypes.Structure):
        _fields_ = [("X", wintypes.SHORT), ("Y", wintypes.SHORT)]

    class STARTUPINFOW(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR), ("lpDesktop", wintypes.LPWSTR),
            ("lpTitle", wintypes.LPWSTR), ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
            ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD),
            ("dwXCountChars", wintypes.DWORD), ("dwYCountChars", wintypes.DWORD),
            ("dwFillAttribute", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
            ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD),
            ("lpReserved2", ctypes.c_void_p), ("hStdInput", wintypes.HANDLE),
            ("hStdOutput", wintypes.HANDLE), ("hStdError", wintypes.HANDLE),
        ]

    class STARTUPINFOEXW(ctypes.Structure):
        _fields_ = [("StartupInfo", STARTUPINFOW), ("lpAttributeList", ctypes.c_void_p)]

    class PROCESS_INFORMATION(ctypes.Structure):
        _fields_ = [("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
                    ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD)]

    def _fn(name, res, *args):
        f = getattr(_k32, name)
        f.restype, f.argtypes = res, list(args)
        return f

    _CreatePipe = _fn("CreatePipe", wintypes.BOOL, ctypes.POINTER(wintypes.HANDLE),
                      ctypes.POINTER(wintypes.HANDLE), ctypes.c_void_p, wintypes.DWORD)
    _CreatePseudoConsole = _fn("CreatePseudoConsole", ctypes.c_long, COORD, wintypes.HANDLE,
                               wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(HPCON))
    _ResizePseudoConsole = _fn("ResizePseudoConsole", ctypes.c_long, HPCON, COORD)
    _ClosePseudoConsole = _fn("ClosePseudoConsole", None, HPCON)
    _InitAttrList = _fn("InitializeProcThreadAttributeList", wintypes.BOOL, ctypes.c_void_p,
                        wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.c_size_t))
    _UpdateAttr = _fn("UpdateProcThreadAttribute", wintypes.BOOL, ctypes.c_void_p, wintypes.DWORD,
                      ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p,
                      ctypes.c_void_p)
    _DeleteAttrList = _fn("DeleteProcThreadAttributeList", None, ctypes.c_void_p)
    _CreateProcessW = _fn("CreateProcessW", wintypes.BOOL, wintypes.LPCWSTR, wintypes.LPWSTR,
                          ctypes.c_void_p, ctypes.c_void_p, wintypes.BOOL, wintypes.DWORD,
                          ctypes.c_void_p, wintypes.LPCWSTR, ctypes.c_void_p,
                          ctypes.POINTER(PROCESS_INFORMATION))
    _ReadFile = _fn("ReadFile", wintypes.BOOL, wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
                    ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p)
    _WriteFile = _fn("WriteFile", wintypes.BOOL, wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
                     ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p)
    _WaitForSingleObject = _fn("WaitForSingleObject", wintypes.DWORD, wintypes.HANDLE, wintypes.DWORD)
    _GetExitCodeProcess = _fn("GetExitCodeProcess", wintypes.BOOL, wintypes.HANDLE,
                              ctypes.POINTER(wintypes.DWORD))
    _TerminateProcess = _fn("TerminateProcess", wintypes.BOOL, wintypes.HANDLE, wintypes.UINT)
    _CloseHandle = _fn("CloseHandle", wintypes.BOOL, wintypes.HANDLE)


def _environment_block() -> ctypes.Array:
    """The shell's environment: ours without the variables a PyInstaller build sets for
    itself (they could confuse other PyInstaller-built programs started from the shell).
    UTF-16, sorted by name, each entry ending in a NUL and the block in another NUL."""
    env = child_environment()
    block = "".join(f"{k}={v}\0" for k, v in sorted(env.items(), key=lambda kv: kv[0].upper())) + "\0"
    return ctypes.create_string_buffer(block.encode("utf-16-le"))


def _check(ok, what):
    if not ok:
        raise OSError(ctypes.get_last_error(), f"{what} failed")


class PseudoConsoleProcess:
    """A process attached to a new pseudo console. Read/write are blocking."""

    def __init__(self, cmdline: str, cols: int = 80, rows: int = 24, cwd: str | None = None):
        if not IS_WINDOWS:
            raise RuntimeError("Local terminals use Windows ConPTY and are only available on Windows.")
        self._hpc = HPCON()
        self._in_write = wintypes.HANDLE()   # we write keystrokes here
        self._out_read = wintypes.HANDLE()   # we read console output here
        self._proc = None
        self._closed = False
        self._in_lock = threading.Lock()   # input pipe and the closed flag
        self._hpc_lock = threading.Lock()  # pseudo console handle (resize vs close)
        self._proc_lock = threading.Lock()  # process handle (terminate vs wait)
        pty_in, pty_out = wintypes.HANDLE(), wintypes.HANDLE()
        _check(_CreatePipe(ctypes.byref(pty_in), ctypes.byref(self._in_write), None, 0), "CreatePipe")
        _check(_CreatePipe(ctypes.byref(self._out_read), ctypes.byref(pty_out), None, 0), "CreatePipe")
        try:
            hr = _CreatePseudoConsole(COORD(max(cols, 2), max(rows, 2)), pty_in, pty_out, 0,
                                      ctypes.byref(self._hpc))
            if hr != 0:
                raise OSError(hr, "CreatePseudoConsole failed (needs Windows 10 version 1809 or newer)")
        finally:
            # the pseudo console holds its own copies of its ends of the pipes
            _CloseHandle(pty_in)
            _CloseHandle(pty_out)

        size = ctypes.c_size_t()
        _InitAttrList(None, 1, 0, ctypes.byref(size))
        attr_buf = ctypes.create_string_buffer(size.value)
        _check(_InitAttrList(attr_buf, 1, 0, ctypes.byref(size)), "InitializeProcThreadAttributeList")
        try:
            _check(_UpdateAttr(attr_buf, 0, PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE, self._hpc,
                               ctypes.sizeof(HPCON), None, None), "UpdateProcThreadAttribute")
            si = STARTUPINFOEXW()
            si.StartupInfo.cb = ctypes.sizeof(STARTUPINFOEXW)
            # explicit null std handles: the child must use the pseudo console, never ours
            si.StartupInfo.dwFlags = STARTF_USESTDHANDLES
            si.lpAttributeList = ctypes.cast(attr_buf, ctypes.c_void_p)
            pi = PROCESS_INFORMATION()
            cmd_buf = ctypes.create_unicode_buffer(cmdline)
            env_block = _environment_block()
            _check(_CreateProcessW(None, cmd_buf, None, None, False,
                                   EXTENDED_STARTUPINFO_PRESENT | CREATE_UNICODE_ENVIRONMENT,
                                   ctypes.cast(env_block, ctypes.c_void_p), cwd, ctypes.byref(si),
                                   ctypes.byref(pi)), "CreateProcess")
            _CloseHandle(pi.hThread)
            self._proc = pi.hProcess
            self.pid = pi.dwProcessId
        except Exception:
            self.close()
            raise
        finally:
            _DeleteAttrList(attr_buf)

    # ------------------------------------------------------------------ io
    def read(self, n: int = 65536) -> bytes:
        """Block until output is available. Returns b"" once the console is closed."""
        buf = ctypes.create_string_buffer(n)
        got = wintypes.DWORD()
        if not _ReadFile(self._out_read, buf, n, ctypes.byref(got), None):
            return b""
        return buf.raw[:got.value]

    def write(self, data: bytes) -> None:
        if not data:
            return
        with self._in_lock:
            if self._closed or not self._in_write:
                return
            done = wintypes.DWORD()
            _WriteFile(self._in_write, data, len(data), ctypes.byref(done), None)

    def resize(self, cols: int, rows: int) -> None:
        # under the lock, so the handle can't be closed (and freed) while it's in use
        with self._hpc_lock:
            if self._hpc:
                _ResizePseudoConsole(self._hpc, COORD(max(cols, 2), max(rows, 2)))

    # ------------------------------------------------------------ lifetime
    # Each handle is closed by the thread that uses it, so no handle is closed
    # while another thread is blocked on it:
    #   reader thread : read() until b"", then close_output()
    #   waiter thread : wait() (closes the process handle), then close_console()
    #   UI thread     : terminate() to end the shell early
    def terminate(self) -> None:
        with self._proc_lock:  # wait() can't close the handle meanwhile
            proc = self._proc
            if proc and _WaitForSingleObject(proc, 0) != WAIT_OBJECT_0:
                _TerminateProcess(proc, 1)

    def wait(self) -> int:
        """Block until the shell exits; returns its exit code."""
        proc = self._proc
        if not proc:
            return -1
        _WaitForSingleObject(proc, INFINITE)  # (the handle stays open until below)
        code = wintypes.DWORD()
        with self._proc_lock:
            _GetExitCodeProcess(proc, ctypes.byref(code))
            self._proc = None
            _CloseHandle(proc)
        return code.value

    def close_console(self) -> None:
        """Close the pseudo console; pending output drains and read() then returns b""."""
        with self._in_lock:
            if self._closed:
                return
            self._closed = True
        with self._hpc_lock:
            hpc, self._hpc = self._hpc, HPCON()
        if hpc:
            _ClosePseudoConsole(hpc)  # outside the lock: it can wait for output to drain
        with self._in_lock:
            if self._in_write:
                _CloseHandle(self._in_write)
                self._in_write = wintypes.HANDLE()

    def close_output(self) -> None:
        if self._out_read:
            _CloseHandle(self._out_read)
            self._out_read = wintypes.HANDLE()

    def close(self) -> None:
        """Release everything (only for a process that never started a reader)."""
        self.terminate()
        if self._proc:
            self.wait()
        self.close_console()
        self.close_output()

"""Checking for a newer Nexus on GitHub, and updating to it.

Nexus is built from a git checkout (build.bat / build.sh), so the check uses that checkout:
the build records which commit it was made from and where the checkout is
(build_info.json, written by Nexus.spec). Checking runs `git fetch` there and compares with
the main branch on GitHub. That uses the same git sign-in you clone and pull with, so it
works for a private repository and needs no token or hard-coded address.

Updating closes Nexus and runs update.bat / update.sh from the checkout in a window you can
watch: git pull, then the usual build script, then Nexus opens again.
"""
from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field

from .platform_utils import IS_FROZEN, IS_MAC, IS_WINDOWS, child_environment

REMOTE, BRANCH = "origin", "main"
HERE = os.path.dirname(os.path.abspath(__file__))


@dataclass
class UpdateStatus:
    state: str  # "available", "current" or "error"
    message: str = ""
    commits: list[str] = field(default_factory=list)  # subjects of the new commits, newest first
    count: int = 0


def build_info() -> dict:
    """{'commit', 'repo_dir', 'built', 'source'}: what this copy of Nexus was built from."""
    if IS_FROZEN:
        try:
            with open(os.path.join(HERE, "build_info.json"), encoding="utf-8") as f:
                info = json.load(f)
        except (OSError, ValueError):
            info = {}
        info["source"] = False
        return info
    repo = os.path.dirname(HERE)  # running from the checkout itself (run.bat / run.sh)
    r = _git(repo, "rev-parse", "HEAD", timeout=10)
    return {"commit": r.stdout.strip() if r and r.returncode == 0 else "", "repo_dir": repo,
            "built": "", "source": True}


def version_text() -> str:
    info = build_info()
    commit = (info.get("commit") or "")[:7] or "unknown"
    if info.get("source"):
        return f"{commit} (running from source)"
    built = (info.get("built") or "").replace("T", " ")[:16]
    return f"{commit}, built {built}" if built else commit


# ------------------------------------------------------------------------- git
def _git_exe() -> str | None:
    exe = shutil.which("git")
    if exe:
        return exe
    # apps opened from the Finder / Start menu may not have the shell's full PATH
    for cand in (["/opt/homebrew/bin/git", "/usr/local/bin/git", "/usr/bin/git"] if not IS_WINDOWS else
                 [os.path.expandvars(r"%ProgramFiles%\Git\cmd\git.exe"),
                  os.path.expandvars(r"%LOCALAPPDATA%\Programs\Git\cmd\git.exe")]):
        if os.path.isfile(cand):
            return cand
    return None


def _git(repo: str, *args: str, timeout: float = 60):
    exe = _git_exe()
    if exe is None:
        return None
    env = child_environment()
    env["GIT_TERMINAL_PROMPT"] = "0"  # never stop to ask for a password: fail instead
    env["GCM_INTERACTIVE"] = "never"  # Git Credential Manager: no sign-in window from a background check
    flags = subprocess.CREATE_NO_WINDOW if IS_WINDOWS else 0
    try:
        return subprocess.run([exe, "-C", repo, *args], capture_output=True, text=True, timeout=timeout,
                              stdin=subprocess.DEVNULL, env=env, creationflags=flags)
    except (OSError, subprocess.SubprocessError):
        return None


def _git_error(text: str) -> str:
    """The line of git's error output that says what went wrong."""
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    for ln in lines:
        if ln.lower().startswith(("fatal:", "error:")):
            return ln.split(":", 1)[1].strip()
    return lines[-1] if lines else "no details"


def check() -> UpdateStatus:
    """Compare this copy with the main branch on GitHub. Slow (network): call it off the UI thread."""
    info = build_info()
    repo, built = info.get("repo_dir") or "", info.get("commit") or ""
    if not repo or not os.path.isdir(os.path.join(repo, ".git")):
        return UpdateStatus("error", "Can't find the Nexus source folder this copy was built from"
                            + (f" ({repo})" if repo else "") + ". If you moved or deleted it, clone the "
                            "repository again and run the build script once; updates work from then on.")
    if _git_exe() is None:
        return UpdateStatus("error", "Git isn't installed (or can't be found), so Nexus can't check for updates.")
    if not built:
        return UpdateStatus("error", "This copy of Nexus doesn't know which version it is (it was built "
                            "before update checks were added, or without git). Update it once by hand: "
                            "git pull, then run the build script.")
    r = _git(repo, "fetch", "--quiet", "--no-tags", REMOTE, BRANCH)
    if r is None or r.returncode != 0:
        why = "timed out" if r is None else _git_error(r.stderr)
        return UpdateStatus("error", f"Couldn't reach GitHub to check for updates ({why}).")
    r = _git(repo, "rev-parse", "FETCH_HEAD", timeout=10)
    remote = r.stdout.strip() if r and r.returncode == 0 else ""
    if not remote:
        return UpdateStatus("error", "Couldn't read the latest version from GitHub.")
    if remote == built:
        return UpdateStatus("current")
    r = _git(repo, "merge-base", "--is-ancestor", remote, built, timeout=10)
    if r is not None and r.returncode == 0:
        return UpdateStatus("current")  # this build already includes everything on main
    r = _git(repo, "log", "--format=%s", "-n", "15", f"{built}..{remote}", timeout=10)
    commits = r.stdout.splitlines() if r and r.returncode == 0 else []
    r = _git(repo, "rev-list", "--count", f"{built}..{remote}", timeout=10)
    count = int(r.stdout.strip()) if r and r.returncode == 0 and r.stdout.strip().isdigit() else len(commits)
    return UpdateStatus("available", commits=commits, count=count)


# ---------------------------------------------------------------------- update
def can_update_automatically() -> bool:
    """Installed builds update themselves; a copy run from source is updated with git pull."""
    return IS_FROZEN and (IS_WINDOWS or IS_MAC or _linux_terminal() is not None)


def _linux_terminal() -> list[str] | None:
    for name, args in (("x-terminal-emulator", ["-e"]), ("gnome-terminal", ["--"]), ("konsole", ["-e"]),
                       ("xfce4-terminal", ["-x"]), ("xterm", ["-e"])):
        exe = shutil.which(name)
        if exe:
            return [exe, *args]
    return None


def start_update() -> None:
    """Open a window that waits for Nexus to quit, then updates and reopens it. Call just
    before quitting. Raises OSError (with a message) if it can't be started."""
    repo = build_info().get("repo_dir") or ""
    script = os.path.join(repo, "update.bat" if IS_WINDOWS else "update.sh")
    if not os.path.isfile(script):
        raise OSError(f"The update script is missing from the source folder ({script}).")
    env = child_environment()
    if IS_WINDOWS:
        # cmd reads a batch file while it runs, and git pull may replace update.bat: run a copy
        tmp = os.path.join(tempfile.gettempdir(), "nexus-update.bat")
        shutil.copyfile(script, tmp)
        subprocess.Popen(["cmd.exe", "/c", tmp, repo], cwd=repo, env=env,
                         creationflags=subprocess.CREATE_NEW_CONSOLE | subprocess.CREATE_NEW_PROCESS_GROUP)
    elif IS_MAC:
        # a .command file opens in Terminal, which shows the progress
        fd, tmp = tempfile.mkstemp(prefix="nexus-update-", suffix=".command")
        with os.fdopen(fd, "w") as f:
            f.write(f"#!/bin/bash\nexec /bin/bash {shlex.quote(script)}\n")
        os.chmod(tmp, 0o755)
        subprocess.Popen(["/usr/bin/open", "-a", "Terminal", tmp], env=env)
    else:
        term = _linux_terminal()
        if term is None:
            raise OSError("No terminal program was found to run the update in.")
        subprocess.Popen([*term, "/bin/bash", script], cwd=repo, env=env, start_new_session=True)


def manual_steps() -> str:
    repo = build_info().get("repo_dir") or "the Nexus source folder"
    build = "build.bat" if IS_WINDOWS else "./build.sh"
    if IS_FROZEN:
        return f"In {repo}, run:\n  git pull\n  {build}"
    return f"In {repo}, run:\n  git pull\nthen restart Nexus." + ("" if IS_WINDOWS else
                                                                  " (Run ./setup.sh first if requirements changed.)")


if __name__ == "__main__":  # python -m remotevault.updates : check from the command line
    print(version_text())
    s = check()
    print(s.state, s.message, s.count, *s.commits, sep="\n")
    sys.exit(0)

"""Checking for a newer Nexus on GitHub, and updating to it.

Two kinds of build:
- Release builds (downloaded from the GitHub Releases page, built by
  .github/workflows/release.yml): the check compares this version with the latest release,
  and updating opens the download page.
- Builds made on your own computer from a git checkout (the rest of this note).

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
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field

from .platform_utils import IS_FROZEN, IS_MAC, IS_WINDOWS, child_environment

REMOTE, BRANCH = "origin", "main"
DEFAULT_REPO = "zallen971/Nexus"  # where release builds look for newer releases
HERE = os.path.dirname(os.path.abspath(__file__))


@dataclass
class UpdateStatus:
    state: str  # "available", "current" or "error"
    message: str = ""
    commits: list[str] = field(default_factory=list)  # subjects of the new commits, newest first
    count: int = 0
    version: str = ""  # release builds: the newer release's tag
    url: str = ""      # release builds: its download page


def build_info() -> dict:
    """{'commit', 'repo_dir', 'built', 'source'} (plus 'release' and 'repo' for release
    builds): what this copy of Nexus was built from."""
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


def is_release() -> bool:
    """Downloaded from GitHub Releases (rather than built from a checkout on this computer)."""
    return bool(build_info().get("release"))


def releases_page(info: dict | None = None) -> str:
    repo = (info or build_info()).get("repo") or DEFAULT_REPO
    return f"https://github.com/{repo}/releases/latest"


def release_install_hint() -> str:
    """How a downloaded installer updates this copy, for this OS."""
    if IS_WINDOWS:
        return ("Get the Setup file for your PC (x64, or ARM64 for a Surface or other Snapdragon PC); "
                "running it updates Nexus in place. Your vault and settings aren't touched.")
    if IS_MAC:
        return ("Open the .dmg and drag Nexus onto Applications, replacing the old copy. "
                "Your vault and settings aren't touched.")
    return ("Get the .deb and open it (or run sudo apt install ./ followed by its file name); "
            "it updates Nexus in place. Your vault and settings aren't touched.")


def version_text() -> str:
    info = build_info()
    commit = (info.get("commit") or "")[:7] or "unknown"
    if info.get("release"):
        return f"{info['release']} ({commit})"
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


def _version_key(tag: str) -> tuple:
    """'v1.10.2' -> (1, 10, 2), so versions compare as numbers. Anything after the numbers
    (like '-beta') sorts before the plain version."""
    m = re.match(r"v?(\d+(?:\.\d+)*)(.*)", tag.strip())
    if not m:
        return ()
    nums = tuple(int(n) for n in m.group(1).split("."))
    nums += (0,) * (4 - len(nums))
    return nums + ((0,) if m.group(2) else (1,))


def _fetch_json(url: str, timeout: float = 20) -> dict:
    """GET a GitHub API URL. On a Mac, curl is used: it trusts the system's certificates,
    which a bundled Python can't find there. Raises OSError with a short reason."""
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "Nexus-update-check"}
    if IS_MAC and os.path.exists("/usr/bin/curl"):
        try:
            r = subprocess.run(["/usr/bin/curl", "-sS", "-L", "--max-time", str(int(timeout)), "-w", "\n%{http_code}",
                                *sum((["-H", f"{k}: {v}"] for k, v in headers.items()), []), url],
                               capture_output=True, text=True, timeout=timeout + 5, stdin=subprocess.DEVNULL,
                               env=child_environment())
        except (OSError, subprocess.SubprocessError) as e:
            raise OSError(str(e)) from e
        if r.returncode != 0:
            raise OSError((r.stderr.strip().splitlines() or ["curl failed"])[-1])
        body, _, code = r.stdout.rpartition("\n")
        if code != "200":
            raise OSError(f"HTTP {code}")
        return json.loads(body)
    import urllib.error
    import urllib.request
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise OSError(f"HTTP {e.code}") from e
    except (urllib.error.URLError, TimeoutError, ValueError) as e:
        raise OSError(str(getattr(e, "reason", e))) from e


def _check_release(info: dict) -> UpdateStatus:
    """Release builds: compare this version with the latest release on GitHub."""
    mine = info.get("release") or ""
    try:
        latest = _fetch_json(f"https://api.github.com/repos/{info.get('repo') or DEFAULT_REPO}/releases/latest")
    except OSError as e:
        if "HTTP 404" in str(e):
            return UpdateStatus("current")  # no published release yet (or only drafts)
        return UpdateStatus("error", f"Couldn't reach GitHub to check for updates ({e}).")
    tag = str(latest.get("tag_name") or "")
    if not tag or not _version_key(tag) or _version_key(tag) <= _version_key(mine):
        return UpdateStatus("current")
    notes = [ln.strip().lstrip("-*• ").strip() for ln in str(latest.get("body") or "").splitlines()]
    notes = [ln for ln in notes if ln and not ln.startswith("#")]
    return UpdateStatus("available", commits=notes[:15], count=0, version=tag,
                        url=str(latest.get("html_url") or releases_page(info)))


def check() -> UpdateStatus:
    """Compare this copy with GitHub: the latest release for release builds, otherwise the
    main branch. Slow (network): call it off the UI thread."""
    info = build_info()
    if info.get("release"):
        return _check_release(info)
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
    """Builds made from a checkout update themselves; a copy run from source is updated with
    git pull, and a release build by downloading the new release."""
    if is_release():
        return False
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
    info = build_info()
    if info.get("release"):
        return f"download the new installer from {releases_page(info)} and run it. " + release_install_hint()
    repo = info.get("repo_dir") or "the Nexus source folder"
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

"""Optional git bookkeeping for the journal directory.

Auto-detected, never `git init`. Only a journal directory that is the *top level*
of its own repository is committed to: a journal that merely sits inside some
other repo (e.g. ./data/journal under the tally source tree, gitignored) is left alone.
"""

from __future__ import annotations

import subprocess
from pathlib import Path


class GitError(RuntimeError):
    pass


def _git(directory: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(directory), *args], capture_output=True, text=True)


def is_repo(directory: Path) -> bool:
    """True only when `directory` is itself the root of a git work tree."""
    proc = _git(directory, "rev-parse", "--show-toplevel")
    if proc.returncode != 0:
        return False
    try:
        return Path(proc.stdout.strip()).resolve() == directory.resolve()
    except OSError:
        return False


def last_commit(directory: Path) -> dict[str, str] | None:
    """{'sha', 'date', 'message'} of HEAD when `directory` is a journal repo, else None. Read-only."""
    if not is_repo(directory):
        return None
    proc = _git(directory, "log", "-1", "--format=%H%x1f%cI%x1f%s")
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    sha, date, message = (proc.stdout.strip().split("\x1f", 2) + ["", ""])[:3]
    return {"sha": sha, "date": date, "message": message}


def commit_all(directory: Path, message: str) -> str | None:
    """Stage everything under `directory` and commit. Returns the sha, or None if nothing changed."""
    from .journal_lock import LOCK_FILES

    # Books written between #179 and #188 tracked .tally.lock; untrack it (the file itself stays and stays locked).
    _git(directory, "rm", "--cached", "-q", "--ignore-unmatch", "--", *LOCK_FILES)
    add = _git(directory, "add", "-A", "--", ".", *(f":(exclude){name}" for name in LOCK_FILES))
    if add.returncode != 0:
        raise GitError(add.stderr.strip() or "git add failed")
    proc = _git(directory, "-c", "user.name=tally", "-c", "user.email=tally@localhost", "commit", "-q", "-m", message)
    if proc.returncode != 0:
        if "nothing to commit" in (proc.stdout + proc.stderr):
            return None
        raise GitError(proc.stderr.strip() or proc.stdout.strip() or "git commit failed")
    sha = _git(directory, "rev-parse", "HEAD")
    return sha.stdout.strip() or None

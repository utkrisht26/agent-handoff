from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_MAX_UNTRACKED_BYTES = 200 * 1024 * 1024
_IDENTITY = {
    f"GIT_{role}_{key}": value
    for role in ("AUTHOR", "COMMITTER")
    for key, value in (("NAME", "agent-handoff"), ("EMAIL", "agent-handoff@localhost"))
}


class GitError(Exception):
    pass


def _git(cwd: Path, *args: str, env: dict[str, str] | None = None) -> str:
    try:
        done = subprocess.run(
            ["git", *args],
            cwd=cwd,
            env={**os.environ, **(env or {})},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            creationflags=NO_WINDOW,
        )
    except OSError as err:
        raise GitError(str(err)) from err
    if done.returncode:
        raise GitError(done.stderr.decode("utf-8", "replace").strip() or f"git {args[0]} failed")
    return done.stdout.decode("utf-8", "replace")


def repo_root(cwd: Path) -> Path | None:
    """Root of the repository holding `cwd`, or None outside one."""
    try:
        return Path(_git(cwd, "rev-parse", "--show-toplevel").rstrip("\r\n")).resolve()
    except GitError:
        return None


def snapshot(root: Path) -> str:
    """Records the working tree, uncommitted and untracked files included, as a commit that no branch
    points to. Uses a temporary index, so the user's own staging area is left alone."""
    size = 0
    for name in _git(root, "ls-files", "-o", "--exclude-standard", "-z").split("\0"):
        try:
            size += (root / name).lstat().st_size if name else 0
        except OSError:
            continue
    if size > _MAX_UNTRACKED_BYTES:
        raise GitError("untracked files are over 200 MB")
    with tempfile.TemporaryDirectory(prefix="agent-handoff-") as folder:
        index = Path(folder, "index")
        real_index = root / _git(root, "rev-parse", "--git-path", "index").rstrip("\r\n")
        if real_index.exists():
            shutil.copyfile(real_index, index)
        env = {"GIT_INDEX_FILE": str(index), **_IDENTITY}
        _git(root, "add", "-A", env=env)
        tree = _git(root, "write-tree", env=env).strip()
        return _git(root, "commit-tree", tree, "-m", "agent-handoff snapshot", env=env).strip()


def changed_between(root: Path, before: str, after: str) -> list[str]:
    parts = _git(root, "diff", "--name-status", "--no-renames", "-z", before, after).split("\0")
    labels = {"A": "added", "M": "modified", "D": "deleted"}
    return [f"{labels.get(kind, 'changed')} {name}" for kind, name in zip(parts[::2], parts[1::2], strict=False)]

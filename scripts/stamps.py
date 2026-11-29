"""Stamps of passed gate stages, so a stage whose inputs did not change is skipped.

Used by runner.py. A stage that declares its inputs gets a key: a hash over its
name, its command, the tools it runs, the Python running the gate, and the
working-tree content of every file its inputs match plus the files that
configure every stage (GLOBAL_INPUTS: the lockfile, pyproject.toml, the gate
scripts themselves). A stamp named by that key is written after the stage
passed; while it exists, the same stage on the same content is not run again.
A stage without declared inputs always runs.

- **The working tree, not the index.** Inputs are matched against the files git
  sees -- tracked and untracked, not ignored -- read from disk, so a new file
  inside a glob counts, an unstaged edit counts, and a file moved between
  globs changes both keys. A literal path (no wildcard) is read even when git
  ignores it, and a missing one counts as missing.
- **Written only after success, and only if nothing moved.** The key is
  computed again after the stage passed; a file edited while it ran leaves no
  stamp. A failed stage never has one, so it runs until it passes.
- **Safe for several sessions in one checkout.** A stamp is an empty file named
  by its key, created by an atomic rename; there is no shared state to update,
  only files that are there or not. Two sessions writing the same stamp write
  the same name.
- **Off where it cannot help or cannot be trusted:** outside a git work tree,
  under CI (a fresh runner has none), and for `just check --full`.

The store is `.gate_cache/` at the root, ignored by its own `.gitignore`, and
pruned of stamps unused for STALE_DAYS. Deleting it is always safe.
"""

import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterable, Sequence
from glob import translate
from pathlib import Path

from common import PROJECT_ROOT

# Raised when what a key covers changes, so every older stamp stops matching.
KEY_VERSION = "1"

# What configures every stage, part of every key: the Python environment's
# lock and settings, and the gate's own scripts (check.py, runner.py, this
# file, project_checks.py and what they import from scripts/).
GLOBAL_INPUTS = ("pyproject.toml", "uv.lock", ".python-version", "scripts/*.py")

STORE = PROJECT_ROOT / ".gate_cache"
STAMPS = STORE / "stamps"
STALE_DAYS = 14

WILDCARD = re.compile(r"[*?\[]")


def enabled(full: bool, ci: bool) -> str | None:
    """Why stamps are off for this run, or None when they are on."""
    if full:
        return "--full"
    if ci:
        return "CI"
    probe = subprocess.run(
        ["git", "-C", str(PROJECT_ROOT), "rev-parse", "--is-inside-work-tree"],
        capture_output=True,
        text=True,
        check=False,
    )
    if probe.stdout.strip() != "true":
        return "not a git work tree"
    return None


class Tree:
    """The files git sees in the working tree, each hashed at most once per state."""

    def __init__(self) -> None:
        self._digests: dict[str, tuple[tuple[int, int, int], str]] = {}
        self.paths: list[str] = []
        self.refresh()

    def refresh(self) -> None:
        """Read the file list again: tracked and untracked, not ignored."""
        listed = subprocess.run(
            [
                "git",
                "-C",
                str(PROJECT_ROOT),
                "ls-files",
                "-z",
                "--cached",
                "--others",
                "--exclude-standard",
            ],
            capture_output=True,
            check=True,
        ).stdout.decode("utf-8", "surrogateescape")
        self.paths = sorted({path for path in listed.split("\0") if path})

    def match(self, patterns: Iterable[str]) -> list[str]:
        """The paths the patterns match; a literal path is taken as it is."""
        found: set[str] = set()
        globs: list[re.Pattern[str]] = []
        for pattern in patterns:
            if WILDCARD.search(pattern):
                globs.append(re.compile(translate(pattern, recursive=True, include_hidden=True)))
            else:
                found.add(pattern)
        if globs:
            found.update(path for path in self.paths if any(g.match(path) for g in globs))
        return sorted(found)

    def digest(self, path: str) -> str:
        """The content hash of one file, recomputed only when its stat changed."""
        full = PROJECT_ROOT / path
        try:
            info = full.stat()
        except FileNotFoundError:
            return "missing"
        if not full.is_file():
            return "not-a-file"
        signature = (info.st_mtime_ns, info.st_size, info.st_ino)
        cached = self._digests.get(path)
        if cached and cached[0] == signature:
            return cached[1]
        value = hashlib.blake2b(full.read_bytes(), digest_size=16).hexdigest()
        self._digests[path] = (signature, value)
        return value


def tool_identity(tool: str) -> str:
    """Where a tool resolves to and which build it is: a Homebrew upgrade changes it."""
    found = shutil.which(tool)
    if found is None:
        return f"{tool}=absent"
    real = Path(found).resolve()
    info = real.stat()
    return f"{tool}={real}:{info.st_size}:{info.st_mtime_ns}"


def key(tree: Tree, label: str, identity: str, inputs: Sequence[str], tools: Sequence[str]) -> str:
    """The key of one stage on the tree as it is now."""
    h = hashlib.blake2b(digest_size=20)
    for part in (KEY_VERSION, label, identity, sys.version):
        h.update(part.encode() + b"\0")
    for tool in sorted(tools):
        h.update(tool_identity(tool).encode() + b"\0")
    for path in tree.match([*inputs, *GLOBAL_INPUTS]):
        h.update(f"{path}\0{tree.digest(path)}\0".encode("utf-8", "surrogateescape"))
    return h.hexdigest()


def passed_before(stamp: str) -> bool:
    """True when this key passed before; a hit keeps its stamp from being pruned."""
    path = STAMPS / stamp
    try:
        os.utime(path)
    except FileNotFoundError:
        return False
    return True


def record(stamp: str) -> None:
    """Write the stamp of a passed stage, atomically."""
    STAMPS.mkdir(parents=True, exist_ok=True)
    ignore = STORE / ".gitignore"
    if not ignore.exists():
        _atomic_write(ignore, "# The gate's stamps (scripts/stamps.py); safe to delete.\n*\n")
    _atomic_write(STAMPS / stamp, "")


def prune() -> None:
    """Remove stamps no run has used for STALE_DAYS."""
    if not STAMPS.is_dir():
        return
    cutoff = time.time() - STALE_DAYS * 86_400
    for path in STAMPS.iterdir():
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink()
        except FileNotFoundError:
            continue  # another session pruned it first


def _atomic_write(path: Path, text: str) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
    Path(tmp).replace(path)

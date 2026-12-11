"""Shared utilities for developer scripts."""

import subprocess
import sys
import tomllib
from pathlib import Path

# The repository root, resolved from this file's location. Every script imports
# it from here rather than recomputing it: parents[1] is correct only while the
# script sits directly in scripts/, and eight copies of that assumption is eight
# places to fix when one of them moves.
PROJECT_ROOT = Path(__file__).resolve().parents[1]


class Colors:
    """ANSI color codes for terminal output."""

    HEADER = "\033[95m"
    OKBLUE = "\033[94m"
    OKCYAN = "\033[96m"
    OKGREEN = "\033[92m"
    WARNING = "\033[93m"
    FAIL = "\033[91m"
    ENDC = "\033[0m"
    BOLD = "\033[1m"
    UNDERLINE = "\033[4m"


def print_header(msg: str) -> None:
    """Print a bold header message."""
    print(f"\n{Colors.HEADER}{Colors.BOLD}{msg}{Colors.ENDC}")


def print_step(msg: str) -> None:
    """Print a step indicator message."""
    print(f"\n{Colors.OKCYAN}→ {msg}{Colors.ENDC}")


def print_success(msg: str) -> None:
    """Print a success message."""
    print(f"{Colors.OKGREEN}✅ {msg}{Colors.ENDC}")


def print_warning(msg: str) -> None:
    """Print a warning message."""
    print(f"{Colors.WARNING}⚠️  {msg}{Colors.ENDC}")


def print_error(msg: str) -> None:
    """Print an error message to stderr."""
    print(f"{Colors.FAIL}❌ {msg}{Colors.ENDC}", file=sys.stderr)


def run_command(
    command: list[str],
    cwd: Path | str | None = None,
    check: bool = True,
    env: dict[str, str] | None = None,
    capture_output: bool = False,
) -> subprocess.CompletedProcess[str]:
    """Run a subprocess command safely."""
    cmd_str = " ".join(command)
    try:
        result = subprocess.run(
            command,
            cwd=cwd,
            check=check,
            env=env,
            text=True,
            capture_output=capture_output,
        )
        return result
    except subprocess.CalledProcessError as e:
        print_error(f"Command failed with exit code {e.returncode}: {cmd_str}")
        if e.stderr:
            print_error(e.stderr.strip())
        if check:
            sys.exit(e.returncode)
        raise e
    except FileNotFoundError:
        print_error(f"Command not found in PATH: {command[0]}")
        if check:
            sys.exit(1)
        raise


def fmt_duration(seconds: float) -> str:
    """Format seconds into a human-readable string (e.g. '1.2s' or '2m 3.4s')."""
    if seconds < 60:
        return f"{seconds:.1f}s"
    minutes = int(seconds // 60)
    secs = seconds % 60
    return f"{minutes}m {secs:.1f}s"


def workspace_members() -> list[Path]:
    """The directories of this uv workspace's Python members, in POSIX order.

    Reads ``[tool.uv.workspace]`` (``members`` minus ``exclude``) from the
    root ``pyproject.toml`` so a monorepo with members outside ``packages/``
    (such as ``services/*``) is discovered everywhere: ``scripts/tiers.py``
    for its test directories and ``scripts/check.py`` for ``ty`` and docs
    checks. Matches ``uv``'s own rule: a matched directory without a
    ``pyproject.toml`` is not a Python workspace member. Falls back to
    ``packages/*`` where no ``[tool.uv.workspace]`` table is declared.
    """
    pyproject = PROJECT_ROOT / "pyproject.toml"
    if pyproject.is_file():
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        workspace = data.get("tool", {}).get("uv", {}).get("workspace")
        if isinstance(workspace, dict):
            raw_members = workspace.get("members")
            if isinstance(raw_members, list):
                member_patterns = [
                    m.rstrip("/") for m in raw_members if isinstance(m, str) and m.strip()
                ]
                raw_exclude = workspace.get("exclude", [])
                exclude_patterns = (
                    [e.rstrip("/") for e in raw_exclude if isinstance(e, str) and e.strip()]
                    if isinstance(raw_exclude, list)
                    else []
                )
                excluded = {
                    path.resolve()
                    for pattern in exclude_patterns
                    for path in PROJECT_ROOT.glob(pattern)
                }
                seen: dict[Path, Path] = {}
                for pattern in member_patterns:
                    for path in PROJECT_ROOT.glob(pattern):
                        if not path.is_dir() or not (path / "pyproject.toml").is_file():
                            continue
                        resolved = path.resolve()
                        if resolved not in excluded and resolved not in seen:
                            seen[resolved] = path
                return sorted(
                    seen.values(),
                    key=lambda p: p.relative_to(PROJECT_ROOT).as_posix(),
                )
    return sorted(
        (path for path in PROJECT_ROOT.glob("packages/*") if path.is_dir()),
        key=lambda p: p.relative_to(PROJECT_ROOT).as_posix(),
    )

"""The Rust and web stacks a repository may carry beside its Python.

Called by: just test-unit, just test-int, just test-system (``test <tier>``);
imported by check.py, fix.py and setup.py.

Detected, never asked. This file is the template's and is copied verbatim, so
it cannot read an answer; and a project that adds a crate or a web app later
gets the stages, the fixes and the test tiers without an edit here:

- **Rust** is a ``Cargo.toml`` at the repository root -- one package or a
  Cargo workspace (``crates/*``). Its toolchain is pinned in
  ``rust-toolchain.toml``, which the template renders for ``include_rust``.
- **Web** is a ``package.json`` at the root or, failing that, in ``web/`` --
  the first one found is the package; a root ``package.json`` that drives a
  pnpm workspace delegates to its members itself. It runs through pnpm, at the
  release ``packageManager`` in that ``package.json`` names, and only the
  scripts it defines.

The test tiers, one line each, the same as the docs state them:

    unit         cargo test --lib --bins          pnpm run test:unit
    integration  cargo test --test '*' and --doc  --
    system       --                               pnpm run test:e2e

A tier with nothing to run passes, like pytest's exit 5 in the recipes: a crate
without an integration test, a package without the script.
"""

import json
import shutil
import subprocess
import sys
from pathlib import Path

from common import PROJECT_ROOT, print_header

CARGO_TOML = PROJECT_ROOT / "Cargo.toml"
RUST_TOOLCHAIN = PROJECT_ROOT / "rust-toolchain.toml"
WEB_CANDIDATES = (PROJECT_ROOT, PROJECT_ROOT / "web")

# Which cargo target kinds a tier runs. A cdylib is a library too (a maturin
# binding), but rustdoc cannot run doc tests against one, so --doc needs a
# library kind that links into a test.
LIB_KINDS = {"lib", "rlib", "dylib", "cdylib", "staticlib", "proc-macro"}
DOCTEST_KINDS = {"lib", "rlib", "dylib", "proc-macro"}

# The package.json script a tier runs, if the package defines it.
WEB_TIER_SCRIPT = {"unit": "test:unit", "system": "test:e2e"}

TIERS = ("unit", "int", "system")


def has_rust() -> bool:
    """True when the repository root carries a Cargo package or workspace."""
    return CARGO_TOML.is_file()


def web_dir() -> Path | None:
    """The web package's directory: the root, else web/, else None."""
    for candidate in WEB_CANDIDATES:
        if (candidate / "package.json").is_file():
            return candidate
    return None


def web_manifest(directory: Path) -> dict[str, object]:
    """The parsed package.json in directory; an unreadable one reads as empty."""
    try:
        text = (directory / "package.json").read_text(encoding="utf-8")
        data = json.loads(text)
    except ValueError:  # json.JSONDecodeError, a UnicodeDecodeError
        return {}
    return data if isinstance(data, dict) else {}


def web_scripts(directory: Path) -> dict[str, str]:
    """The scripts the package.json in directory defines."""
    scripts = web_manifest(directory).get("scripts")
    if not isinstance(scripts, dict):
        return {}
    return {str(name): str(body) for name, body in scripts.items()}


def web_label(directory: Path) -> str:
    """The web package's path as the messages print it: '.' or 'web'."""
    return str(directory.relative_to(PROJECT_ROOT)) if directory != PROJECT_ROOT else "."


def pnpm(directory: Path, *args: str) -> list[str]:
    """A pnpm command run in the web package's directory."""
    return ["pnpm", "--dir", str(directory), *args]


def web_problems(directory: Path) -> list[str]:
    """What keeps the web package's scripts from running, each with its fix.

    Cheap file checks only, so check.py can decide before it builds its stage
    list whether the script stages can run at all.
    """
    problems: list[str] = []
    label = web_label(directory)
    manager = web_manifest(directory).get("packageManager")
    if not (isinstance(manager, str) and manager.startswith("pnpm@")):
        problems.append(
            f'{label}/package.json names no "packageManager": "pnpm@<version>" -- '
            "CI installs pnpm at that release, and the lockfile was written with it"
        )
    if shutil.which("pnpm") is None:
        problems.append(
            "pnpm is not on PATH -- install: brew install pnpm "
            "(in a hook: PATH=$PATH:/home/linuxbrew/.linuxbrew/bin)"
        )
    if not (directory / "node_modules").is_dir():
        problems.append(f"{label}/node_modules is missing -- run: just setup")
    return problems


def cargo_target_kinds() -> set[str]:
    """Every target kind across the Cargo workspace's own packages."""
    result = subprocess.run(
        ["cargo", "metadata", "--no-deps", "--format-version", "1", "--locked"],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        print(result.stderr, end="")
        sys.exit(result.returncode)
    metadata = json.loads(result.stdout)
    return {
        kind
        for package in metadata.get("packages", [])
        for target in package.get("targets", [])
        for kind in target.get("kind", [])
    }


def rust_tier_commands(tier: str) -> list[list[str]]:
    """The cargo test commands of a tier; empty when the workspace has none."""
    if not has_rust():
        return []
    if shutil.which("cargo") is None:
        print("cargo is not on PATH -- install rustup, which reads the pin")
        sys.exit(1)
    base = ["cargo", "test", "--workspace", "--locked"]
    kinds = cargo_target_kinds()
    if tier == "unit":
        selectors = [
            *(["--lib"] if kinds & LIB_KINDS else []),
            *(["--bins"] if "bin" in kinds else []),
        ]
        return [base + selectors] if selectors else []
    if tier == "int":
        commands = []
        if "test" in kinds:
            commands.append([*base, "--test", "*"])
        if kinds & DOCTEST_KINDS:
            commands.append([*base, "--doc"])
        return commands
    return []


def run_tier(tier: str) -> None:
    """Run the Rust and web part of one test tier; exit non-zero on a failure."""
    commands = [(cmd, PROJECT_ROOT) for cmd in rust_tier_commands(tier)]
    directory = web_dir()
    script = WEB_TIER_SCRIPT.get(tier)
    if directory is not None and script and script in web_scripts(directory):
        problems = web_problems(directory)
        if problems:
            print("the web package cannot run its tests:")
            for problem in problems:
                print(f"  {problem}")
            sys.exit(1)
        commands.append((pnpm(directory, "run", script), PROJECT_ROOT))
    if not commands:
        return
    print_header(f"Rust and web tests ({tier})")
    for cmd, cwd in commands:
        print(f"$ {' '.join(cmd)}")
        result = subprocess.run(cmd, cwd=cwd, check=False)
        if result.returncode != 0:
            sys.exit(result.returncode)


def main() -> None:
    if len(sys.argv) != 3 or sys.argv[1] != "test" or sys.argv[2] not in TIERS:
        print(f"usage: stacks.py test {{{'|'.join(TIERS)}}}")
        sys.exit(2)
    run_tier(sys.argv[2])


if __name__ == "__main__":
    main()

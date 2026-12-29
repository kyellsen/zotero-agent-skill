"""Project setup script. Called by: just setup"""

import shutil
import subprocess
import sys

from stacks import has_rust, pnpm, web_dir, web_label

from common import PROJECT_ROOT

# Tools that have to exist before `uv sync` can do anything useful. Checked up
# front rather than letting the first subprocess fail on its own: that route
# reports one missing tool per run, so a fresh machine needs as many attempts as
# it is missing tools.
PREREQUISITES: list[tuple[str, str, str]] = [
    ("git", "Git", "https://git-scm.com/downloads"),
    ("just", "just", "https://just.systems/man/en/installation.html"),
    ("uv", "uv", "https://docs.astral.sh/uv/getting-started/installation/"),
    ("gitleaks", "gitleaks", "https://github.com/gitleaks/gitleaks#installing"),
]

# The Rust and web toolchains, only where the repository carries that stack
# (scripts/stacks.py detects it, as the gate does). uv sync builds a maturin
# member through cargo, and the web dependencies install through pnpm.
if has_rust():
    PREREQUISITES.append(("cargo", "Rust (cargo)", "https://www.rust-lang.org/tools/install"))
if web_dir() is not None:
    PREREQUISITES += [
        ("node", "Node.js", "https://nodejs.org/en/download"),
        ("pnpm", "pnpm", "https://pnpm.io/installation"),
    ]

# What to type, per platform -- a URL alone still means reading an install page.
# A table rather than a branch per tool: adding one is a dict entry, not code.
INSTALL_HINTS: dict[str, dict[str, str]] = {
    "git": {
        "Fedora": "sudo dnf install git",
        "Ubuntu/Debian": "sudo apt install git",
        "Windows": "winget install --id Git.Git -e",
        "macOS": "brew install git",
    },
    "just": {
        "Fedora": "sudo dnf install just",
        "Ubuntu/Debian": "sudo apt install just",
        "Windows": "winget install just",
        "macOS": "brew install just",
    },
    "uv": {
        "Linux": "curl -LsSf https://astral.sh/uv/install.sh | sh",
        "Windows": 'powershell -c "irm https://astral.sh/uv/install.ps1 | iex"',
        "macOS": "brew install uv",
    },
    # The gate's "Secrets" stage shells out to it.
    "gitleaks": {
        "Linux": "brew install gitleaks",
        "Windows": "winget install Gitleaks.Gitleaks",
        "macOS": "brew install gitleaks",
    },
    "cargo": {
        "Linux": "brew install rustup   (keg-only: link it or put its bin on PATH; Homebrew's rust ignores rust-toolchain.toml)",
        "Windows": "winget install Rustlang.Rustup",
        "macOS": "brew install rustup",
    },
    "node": {
        "Linux": "brew install node   (the release in .node-version)",
        "Windows": "winget install OpenJS.NodeJS",
        "macOS": "brew install node",
    },
    "pnpm": {
        "Linux": "brew install pnpm",
        "Windows": "winget install pnpm.pnpm",
        "macOS": "brew install pnpm",
    },
}


def install_web_dependencies() -> None:
    """Install the web package's dependencies from its lockfile, if there is one.

    --frozen-lockfile installs what pnpm-lock.yaml says or fails, the way
    `uv sync` follows uv.lock. A package without a lockfile yet gets a plain
    install, which writes one to commit.
    """
    directory = web_dir()
    if directory is None:
        return
    label = web_label(directory)
    if (directory / "pnpm-lock.yaml").is_file():
        subprocess.run(
            pnpm(directory, "install", "--frozen-lockfile"), check=True, cwd=PROJECT_ROOT
        )
        print(f"✅ Web dependencies installed ({label}/node_modules)")
    else:
        subprocess.run(pnpm(directory, "install"), check=True, cwd=PROJECT_ROOT)
        print(f"⚠️  {label}/pnpm-lock.yaml was written -- commit it")


def check_prerequisites() -> None:
    """Exit with install instructions if a required command is not on PATH."""
    missing = [entry for entry in PREREQUISITES if shutil.which(entry[0]) is None]
    if not missing:
        print("✅ All system prerequisites found")
        return

    print("Missing system prerequisites:\n")
    for cmd, name, url in missing:
        print(f"  ❌ {name} not found — see {url}")
        for platform, command in INSTALL_HINTS.get(cmd, {}).items():
            print(f"       {platform:<16} {command}")

    print("\nInstall the missing tools and re-run: just setup")
    sys.exit(1)


def main() -> None:
    # 0. Check system prerequisites
    check_prerequisites()

    # 1. Install dependencies
    subprocess.run(["uv", "sync"], check=True, cwd=PROJECT_ROOT)
    print("✅ Dependencies installed")
    install_web_dependencies()

    # A library or an app generates nothing of its own: no workspace to create.

    print("✅ Setup complete")


if __name__ == "__main__":
    main()

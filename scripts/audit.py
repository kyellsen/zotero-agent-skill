"""Known vulnerabilities in the locked dependencies. Called by: just audit

Each stack is asked with its own tool, over its lockfile:

    Python   uv audit                       uv.lock          asks OSV
    Rust     cargo deny check advisories    Cargo.lock       RustSec's database
    Web      pnpm audit                     pnpm-lock.yaml   asks the npm registry

Not a stage of `just check`, on purpose: an advisory is published on a day of
its own, so a commit that changed nothing would fail for it, and the hook would
need the network. The workflow audit.yml runs this once a week instead.

Every stack is asked, also after one failed, and the exit code is 1 when any
of them reported something or could not be asked.

This file is the template's and is overwritten by every template update.
"""

import shutil
import subprocess
import sys

from stacks import has_rust, pnpm, web_dir, web_label

from common import PROJECT_ROOT, print_header


def audits() -> list[tuple[str, list[str], str]]:
    """What to ask: a label, the command, and how to install its tool."""
    found: list[tuple[str, list[str], str]] = []
    if (PROJECT_ROOT / "uv.lock").is_file():
        # The preview flag only silences uv's note that the command is young.
        # --frozen: the lock as it is committed, whatever pyproject.toml says.
        command = ["uv", "audit", "--preview-features", "audit-command", "--frozen"]
        found.append(("Python (uv.lock)", command, "brew install uv"))
    if has_rust() and (PROJECT_ROOT / "Cargo.lock").is_file():
        # A deny.toml in the repository is read, its ignored advisories too.
        command = ["cargo", "deny", "check", "advisories"]
        found.append(("Rust (Cargo.lock)", command, "brew install cargo-deny"))
    directory = web_dir()
    if directory is not None and (directory / "pnpm-lock.yaml").is_file():
        label = f"Web ({web_label(directory)}/pnpm-lock.yaml)"
        found.append((label, pnpm(directory, "audit"), "brew install pnpm"))
    return found


def main() -> int:
    """Run every audit and say which of them need attention."""
    failed: list[str] = []
    asked = audits()
    for label, command, install in asked:
        print_header(label)
        # `cargo deny` is the executable cargo-deny, which cargo looks up.
        tools = [command[0], *(["cargo-deny"] if command[:2] == ["cargo", "deny"] else [])]
        missing = [tool for tool in tools if shutil.which(tool) is None]
        if missing:
            print(f"{missing[0]} not on PATH -- install: {install}")
            failed.append(label)
            continue
        sys.stdout.flush()  # the header before the tool's own output, in a log too
        if subprocess.run(command, cwd=PROJECT_ROOT).returncode != 0:
            failed.append(label)
    print()
    if failed:
        print(f"❌ look at: {', '.join(failed)}")
        print("  A fixed release: raise the dependency and lock again. None yet, or not")
        print("  reachable from this code: list its id under `ignore`, with the reason, in")
        print("  pyproject.toml [tool.uv.audit], deny.toml [advisories] or")
        print("  pnpm-workspace.yaml audit:")
        return 1
    print(
        f"✅ no known vulnerability: {', '.join(label for label, _, _ in asked) or 'no lockfile'}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())

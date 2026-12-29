"""The static quality gate, using the pipeline engine. Called by: just check

    just check           every stage, concurrently by group, skipping a stage
                         whose declared inputs are unchanged since it passed
    just check --full    every stage, no stamp read (what `just ci` runs)

Static only — no tests run here. The tiers are composed in the justfile
(`ci: (check "--full") test-all`), because a CI mode here meant the script carried a second
copy of the tier list, and the copy that drifts is the one nobody reads.

This file is the template's and is overwritten by every template update. What
only this project has to check lives in scripts/project_checks.py beside it,
which the template renders once and never touches again -- see the hook below.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from dataclasses import replace
from glob import translate
from pathlib import Path
from types import ModuleType
from urllib.parse import unquote

from stacks import (
    CARGO_TOML,
    RUST_TOOLCHAIN,
    has_rust,
    pnpm,
    web_dir,
    web_label,
    web_problems,
    web_scripts,
)

from common import PROJECT_ROOT, workspace_members
from runner import Stage, run_gate, work

# The project's own stages, read from scripts/project_checks.py when it is
# there. Every name is optional: STAGES run right after "Docs Integrity",
# and one of them named "Docs Integrity" replaces the template's; TYPE_TARGETS
# replaces ty's default of src/, TYPST_HANDWRITTEN_EXTRA adds hand-written
# Typst outside the three default locations. STAGE_GROUPS and STAGE_INPUTS,
# keyed by a stage's name, set the group it runs in (default "project") and
# the files it reads (default: none declared, so it always runs) -- for a
# template stage too. ALWAYS_RUN, which older project_checks.py files still
# carry, is no longer read: every stage runs.
try:
    import project_checks as _project_checks

    project: ModuleType | None = _project_checks
except ImportError:  # generated before the hook existed, or deliberately absent
    project = None

SRC = PROJECT_ROOT / "src"
# A monorepo has no src/ of its own: each member of its uv workspace carries
# one, <member>/src/ (discovered from [tool.uv.workspace] in pyproject.toml).
MEMBER_SRCS = [member / "src" for member in workspace_members() if (member / "src").is_dir()]
PUBLICATION = PROJECT_ROOT / "publication"
GITHUB = PROJECT_ROOT / ".github"

PROJECT_STAGES: list[tuple[str, Callable[[], int | None]] | Stage] = list(
    getattr(project, "STAGES", [])
)
STAGE_GROUPS: dict[str, str] = dict(getattr(project, "STAGE_GROUPS", {}))
STAGE_INPUTS: dict[str, list[str]] = dict(getattr(project, "STAGE_INPUTS", {}))

# What the template's stages read, for their stamps (runner.py, stamps.py).
# Generous on purpose: a file listed here that a stage does not read costs a
# re-run, a file it reads that is missing here costs a wrong skip. The lock,
# pyproject.toml and scripts/*.py are part of every key already. A stage
# without inputs -- the cheap ones, and the guards a skip must never pass --
# always runs.
PYTHON_INPUTS = (
    "**/*.py",
    "**/*.pyi",
    "**/pyproject.toml",
    "**/ruff.toml",
    "**/.ruff.toml",
    "**/ty.toml",
    "**/.gitignore",
)
RUST_INPUTS = (
    "**/*.rs",
    "**/Cargo.toml",
    "Cargo.lock",
    "rust-toolchain.toml",
    "**/rustfmt.toml",
    "**/.rustfmt.toml",
    "**/clippy.toml",
    "**/.clippy.toml",
    ".cargo/config.toml",
    ".cargo/config",
)
# A project_checks.py rendered before ty names its targets MYPY_TARGETS, and
# that file is never updated, so the old name still counts. Without either, ty
# checks src/, or every workspace member's src/ where there is no root src/.
TYPE_TARGETS: list[Path] = list(
    getattr(project, "TYPE_TARGETS", None)
    or getattr(project, "MYPY_TARGETS", None)
    or ([SRC] if SRC.is_dir() or not MEMBER_SRCS else MEMBER_SRCS)
)

# The hand-written Typst. Anything a freeze step generates, and anything an
# overlay vendors into publication/lib, is deliberately not listed here.
TYPST_HANDWRITTEN: list[Path] = [
    PUBLICATION / "main.typ",
    PUBLICATION / "config.typ",
    PUBLICATION / "chapters",
    *getattr(project, "TYPST_HANDWRITTEN_EXTRA", []),
]

# What the "Docs Integrity" stage reads: docs/ and the root's own current-state
# documents. LOGBOOK.md is left out on purpose -- an incident keeps the paths it
# had on its date.
DOCS = PROJECT_ROOT / "docs"
ADR_DIR = DOCS / "adr"
ROOT_DOCS = ("README.md", "AGENTS.md", "ARCHITECTURE.md", "VISION.md", "ROADMAP.md")

# A Markdown link or image without a title, up to an optional #anchor. A target
# with a scheme (https:, mailto:) is not ours to resolve.
MD_LINK = re.compile(r"\]\(([^)#\s]+)(?:#[^)\s]*)?\)")
URL_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
# Where links are not read from: fenced code.
FENCE = re.compile(r"^[ \t]*(```|~~~).*?^[ \t]*\1", re.MULTILINE | re.DOTALL)
# An ADR's **Amends:** edge runs to the next bold label in its header block.
AMENDS = re.compile(r"\*\*Amends:\*\*(.*?)(?=\*\*[A-Z][\w ]*:\*\*|\Z)", re.DOTALL)
ADR_NAME = re.compile(r"adr-[a-z0-9-]+\.md")

# AGENTS.md is the one file Claude Code, Codex and Antigravity all read by
# themselves. Antigravity cuts a rule file at 24,000 bytes and drops the rest;
# past 12,000 a file holds more than what applies in this repository.
AGENTS_MD_LIMIT = 24_000
AGENTS_MD_WARN = 12_000
# Either of these makes Claude Code read it instead of AGENTS.md.
CLAUDE_MD = ("CLAUDE.md", ".claude/CLAUDE.md")
# The files of a retired rule layer, the canon: before v8.0.0 a project carried
# a copy of the house rules (`AGENTS.canon.md`, with its profile list
# `.agents-canon`). Since then the rules live outside the project, so a copy
# that is still here is one nobody updates.
RETIRED_CANON = ("AGENTS.canon.md", ".agents-canon")


def check_agent_files() -> None:
    """Fail if an agent would read the wrong file, or only part of the right one.

    - No CLAUDE.md: where one exists, Claude Code reads it instead of AGENTS.md.
    - No AGENTS.canon.md or .agents-canon: files of a retired rule layer that
      projects from before v8.0.0 still carry.
    - AGENTS.md at most 24,000 bytes, where Antigravity cuts it, with a warning
      above 12,000, where it starts to carry more than what applies here.
    - In a git repository, .tmp/ is gitignored: that is where scratch goes.
    """
    problems: list[str] = []
    for name in CLAUDE_MD:
        if (PROJECT_ROOT / name).exists():
            problems.append(
                f"{name} hides AGENTS.md from Claude Code -- "
                "move what it says into AGENTS.md and delete it"
            )
    for name in RETIRED_CANON:
        if (PROJECT_ROOT / name).exists():
            problems.append(
                f"{name} belongs to a retired rule layer (the canon) and can be deleted"
            )
    agents = PROJECT_ROOT / "AGENTS.md"
    if not agents.is_file():
        problems.append("AGENTS.md is missing -- it is the one file every agent reads by itself")
    else:
        size = agents.stat().st_size
        if size > AGENTS_MD_LIMIT:
            problems.append(
                f"AGENTS.md is {size} bytes and Antigravity stops reading at "
                f"{AGENTS_MD_LIMIT} -- shorten it"
            )
        elif size > AGENTS_MD_WARN:
            print(
                f"warning: AGENTS.md is {size} bytes -- "
                f"keep it to what applies here, under {AGENTS_MD_WARN}"
            )
    if (PROJECT_ROOT / ".git").exists():
        ignored = subprocess.run(
            ["git", "-C", str(PROJECT_ROOT), "check-ignore", "-q", ".tmp/x"], check=False
        )
        if ignored.returncode != 0:
            problems.append(".tmp/ is not gitignored -- add '.tmp/' to .gitignore")
    if problems:
        print("agent files:")
        for problem in problems:
            print(f"  {problem}")
        sys.exit(1)


# Templates that changed their name, old -> new. A project whose _src_path still
# ends in the old name gets the exact edit while a symlink keeps the old path
# working, and the same edit as its failure once the symlink is gone.
RENAMED_TEMPLATES = {"copier_dev_project": "copier_repo"}


def check_copier_source() -> None:
    """Fail if an answers file points at a missing template or at no release tag.

    `_src_path` records the local path of the template repository, so that a
    template and a project generated from it can be edited in the same sitting
    without a `git push` in between. The price of that choice is exactly one
    failure mode: moving or renaming a template repository breaks every project
    built from it.

    Checking it here turns that into a named file and a path at gate time,
    instead of a `Local template must be a directory.` abort weeks later in the
    middle of a `copier update`. The fix is a `sed` over the answers files,
    and for a template in RENAMED_TEMPLATES the stage prints the exact one.

    `_commit` must name a release tag. `copier update` pointed at an untagged
    template state records a pseudo-version there that the next update cannot
    resolve, and the project's update lineage is broken from then on. Untagged
    template work is tried with the template's `just probe` instead.

    Remote sources are left alone -- they are valid, just not the default. So
    is a local source whose parent directory does not exist either: that is
    another person's machine, where nobody runs `copier update` on this
    project, and their gate must not fail for it.
    Skipped outside a git repository: copier refuses to update there at all, so
    the recorded source is inert. That is the throwaway `just probe` case.

    Skipped in CI for the same reason. The recorded path is a directory on the
    developer's machine and is never checked out on a runner, so the check can
    only ever fail there -- and since `ci` is `check test-all`, a failing gate
    means the runner reaches no test at all.
    """
    if not (PROJECT_ROOT / ".git").exists() or os.environ.get("CI"):
        return

    remote_prefixes = ("git@", "git+", "http://", "https://", "ssh://", "gh:", "gl:")
    missing = []
    untagged = []
    renamed: list[tuple[str, str, str]] = []  # (answers file, old source, new source)
    for path in sorted(PROJECT_ROOT.glob(".copier-answers*.yml")):
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith("_commit:"):
                ref = line.removeprefix("_commit:").strip()
                if not re.fullmatch(r"v?\d+\.\d+\.\d+((a|b|rc)\d+)?", ref):
                    untagged.append(f"{path.name}: {ref}")
                continue
            if not line.startswith("_src_path:"):
                continue
            src = line.removeprefix("_src_path:").strip()
            if src.startswith(remote_prefixes):
                continue
            template = Path(src).expanduser()
            new_name = RENAMED_TEMPLATES.get(template.name)
            if new_name and template.parent.is_dir():
                new_src = src.rstrip("/").removesuffix(template.name) + new_name
                renamed.append((path.name, src, new_src))
                continue
            if not template.is_dir() and template.parent.is_dir():
                missing.append(f"{path.name}: {src}")

    if renamed:
        print("the template was renamed -- point _src_path at its new name:")
        for name, old, new in renamed:
            print(f"  {name}: {old} -> {new}")
        for old_name in sorted({Path(old).expanduser().name for _, old, _ in renamed}):
            print(
                f"  fix: sed -i 's|/{old_name}$|/{RENAMED_TEMPLATES[old_name]}|' "
                ".copier-answers*.yml"
            )
        gone = [old for _, old, _ in renamed if not Path(old).expanduser().is_dir()]
        if gone:
            sys.exit(1)
        print("  (a warning while the old path still resolves; the gate fails once it does not)")
    if missing:
        print("template source is gone -- the repository moved or was renamed:")
        for entry in missing:
            print(f"  {entry}")
        print("  fix: sed -i 's|<old>|<new>|' .copier-answers*.yml")
        sys.exit(1)
    if untagged:
        print("_commit is not a release tag -- copier update ran against an untagged template:")
        for entry in untagged:
            print(f"  {entry}")
        print("  fix: git restore the update; tag the template or try it with 'just probe'")
        sys.exit(1)


# A licence file under any of the names GitHub and the packaging tools look for.
LICENSE_NAMES = ("LICENSE*", "LICENCE*", "COPYING*")


def check_license_file() -> None:
    """Fail on a licence file that exists but says nothing.

    A placeholder LICENSE -- empty, or whitespace only -- reads as "licensed"
    in a file listing and grants nothing: one project carried a one-byte
    LICENSE for months. Either it holds the licence text or it is deleted;
    no file at all means all rights reserved, which is a legitimate choice.
    """
    empty = sorted(
        path.name
        for pattern in LICENSE_NAMES
        for path in PROJECT_ROOT.glob(pattern)
        if path.is_file() and not path.read_text(encoding="utf-8", errors="replace").strip()
    )
    if empty:
        print("a licence file without a licence in it:")
        for name in empty:
            print(f"  {name}")
        print("  fix: put the licence text in it, or delete it ('git rm LICENSE') for none;")
        print("  the canonical MIT or Apache-2.0 text comes from a fresh render of the")
        print("  template with --data license=MIT (or Apache-2.0)")
        sys.exit(1)


# An e-mail address belongs in few repositories -- infrastructure that manages
# mailboxes, a page with a contact on it -- and there it is a decision. So every
# one in a file git reads needs an approval in scripts/project_checks.py, each
# with its reason: MAIL_ADDRESSES for an address or every address of a domain
# ("*@domain"), MAIL_ADDRESS_PATHS for files that are full of them by nature.
# The stage knows no address of its own, so it is the same check in CI and on
# anybody's machine.
# A local part never begins right behind a backslash: in `"...\n@pytest.mark"`
# the `n` belongs to the escape, and in `"...\nname@domain"` the address is
# `name@domain`.
MAIL_PATTERN = re.compile(
    r"(?<!\\)[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}"
)
# A configure-style placeholder (`@VERSION@`, `@PROJECT_NAME@`) is taken out of
# the line before it is read, so its closing `@` is nobody's address. Its name
# holds no dot, so it never swallows the domain of a real address beside it.
MAIL_PLACEHOLDER = re.compile(r"@[A-Za-z_][A-Za-z0-9_]*@")
# Nobody's mailbox: the domains RFC 2606 and RFC 6761 reserve for examples, a
# host on the local network (`pi@host.local`), and GitHub's commit addresses.
MAIL_RESERVED_DOMAINS = (
    "example.com",
    "example.org",
    "example.net",
    "example",
    "invalid",
    "test",
    "localhost",
    "local",
    "users.noreply.github.com",
)
# `git@github.com:owner/repo` is a remote, and no-reply senders take no mail.
MAIL_NO_MAILBOX = frozenset({"git", "noreply", "no-reply"})
# `logo@2x.png` has the shape of an address and is a file.
MAIL_FILE_SUFFIXES = frozenset(
    {"png", "jpg", "jpeg", "webp", "gif", "avif", "svg", "ico", "pdf", "css", "js", "ts", "json"}
)
MAIL_SKIP_DIRS = frozenset(
    {
        ".git",
        ".venv",
        "node_modules",
        "_workspace",
        ".tmp",
        ".gate_cache",
        ".ruff_cache",
        ".pytest_cache",
        ".mypy_cache",
        "dist",
        ".astro",
        "target",
    }
)
MAIL_SKIP_FILES = frozenset({"uv.lock", "Cargo.lock", "pnpm-lock.yaml"})
MAIL_MAX_BYTES = 2_000_000
MAIL_ADDRESSES: dict[str, str] = dict(getattr(project, "MAIL_ADDRESSES", {}))
MAIL_ADDRESS_PATHS: dict[str, str] = dict(getattr(project, "MAIL_ADDRESS_PATHS", {}))


def _mail_files() -> list[str]:
    """Return the files a commit could carry: tracked, or new and not ignored."""
    listed = subprocess.run(
        ["git", "-C", str(PROJECT_ROOT), "ls-files", "-z", "-co", "--exclude-standard"],
        capture_output=True,
        check=False,
    )
    if listed.returncode == 0:
        return sorted(name for name in listed.stdout.decode().split("\0") if name)
    # No repository yet: everything but the caches.
    names: list[str] = []
    for root, dirs, files in os.walk(PROJECT_ROOT):
        dirs[:] = [d for d in dirs if d not in MAIL_SKIP_DIRS]
        names += [(Path(root) / name).relative_to(PROJECT_ROOT).as_posix() for name in files]
    return sorted(names)


def _is_mailbox(address: str) -> bool:
    """Tell an address somebody reads from what merely has the shape of one."""
    local, _, domain = address.rpartition("@")
    if local in MAIL_NO_MAILBOX or domain.rsplit(".", 1)[-1] in MAIL_FILE_SUFFIXES:
        return False
    return not any(domain == d or domain.endswith(f".{d}") for d in MAIL_RESERVED_DOMAINS)


def check_mail_addresses() -> None:
    """Fail on an e-mail address the project has not approved."""
    unreasoned = sorted(
        entry
        for entry, reason in (MAIL_ADDRESSES | MAIL_ADDRESS_PATHS).items()
        if not reason.strip()
    )
    approved = {entry.lower() for entry in MAIL_ADDRESSES}
    approved_paths = [
        re.compile(translate(g, recursive=True, include_hidden=True)) for g in MAIL_ADDRESS_PATHS
    ]
    findings: list[str] = []
    for rel in _mail_files():
        path = PROJECT_ROOT / rel
        if path.name in MAIL_SKIP_FILES or any(pattern.match(rel) for pattern in approved_paths):
            continue
        try:
            if not path.is_file() or path.stat().st_size > MAIL_MAX_BYTES:
                continue
            raw = path.read_bytes()
        except OSError:
            continue
        if b"\x00" in raw[:8192]:
            continue
        for lineno, line in enumerate(raw.decode("utf-8", errors="ignore").splitlines(), start=1):
            for match in MAIL_PATTERN.finditer(MAIL_PLACEHOLDER.sub(" ", line)):
                address = match.group().lower()
                if not _is_mailbox(address):
                    continue
                if address in approved or f"*@{address.rpartition('@')[2]}" in approved:
                    continue
                findings.append(f"{rel}:{lineno}: {address}")
    if not findings and not unreasoned:
        return
    if findings:
        print("e-mail addresses nobody approved:")
        for finding in findings:
            print(f"  {finding}")
        print("  fix: take the address out. Where it belongs in the repository, approve it")
        print("  in scripts/project_checks.py, with the reason as the value:")
        print('    MAIL_ADDRESSES = {"name@domain": "why", "*@domain": "why"}')
        print('    MAIL_ADDRESS_PATHS = {"inventory/**": "why"}   # files full of them')
    if unreasoned:
        print("approvals without a reason in scripts/project_checks.py:")
        for entry in unreasoned:
            print(f"  {entry}")
    sys.exit(1)


# The rules the Secrets stage scans with: gitleaks' own, less the one that
# takes any long value beside the word "key" or "token" for a secret. Over the
# house's repositories (2026-12-29) that rule reported 299 lines, and none of
# the 75 read one by one was a secret: citation keys, checksums, test values.
# What stays knows a provider's format (GitHub, AWS, a private key ...) and
# reported nothing there; the price is that a password in a plain variable
# passes. A .gitleaks.toml in the repository replaces this.
SECRETS_CONFIG = """
[extend]
useDefault = true
disabledRules = ["generic-api-key"]
"""


def check_secrets() -> None:
    """Fail on a key or token in a file a commit could carry (gitleaks).

    gitleaks reads a directory whole, .venv, node_modules and the .env that is
    meant to hold keys included, and takes no list of files. So the files git
    tracks or would add are copied to a scratch directory and it reads that.
    A finding is printed without its value: the transcript is a file too.

    gitleaks is a standalone binary, not a uv dependency, so a missing one is
    an environment problem and says so, as with typstyle.
    """
    if shutil.which("gitleaks") is None:
        print("gitleaks not on PATH -- cannot look for keys and tokens")
        print("  install: brew install gitleaks")
        print("  in a hook: PATH=$PATH:/home/linuxbrew/.linuxbrew/bin")
        sys.exit(1)

    env = dict(os.environ)
    if not (PROJECT_ROOT / ".gitleaks.toml").is_file():
        env["GITLEAKS_CONFIG_TOML"] = SECRETS_CONFIG
    with tempfile.TemporaryDirectory(prefix="gate-secrets-") as scratch:
        for rel in _mail_files():
            source = PROJECT_ROOT / rel
            # A link's target is a file of its own, or none of this repository.
            if source.is_symlink() or not source.is_file():
                continue
            if source.stat().st_size > MAIL_MAX_BYTES:
                continue
            target = Path(scratch) / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
        report = Path(scratch).with_suffix(".json")
        command = ["gitleaks", "dir", ".", "--no-banner", "--redact", "--log-level=error"]
        command += ["--report-format=json", f"--report-path={report}"]
        try:
            result = subprocess.run(
                command,
                cwd=scratch,
                env=env,
            )
            findings = json.loads(report.read_text(encoding="utf-8")) if report.is_file() else []
        finally:
            report.unlink(missing_ok=True)
    if result.returncode == 0:
        return
    if findings:
        print("keys or tokens in files a commit would carry:")
        for finding in findings:
            print(f"  {finding['File']}:{finding['StartLine']}: {finding['RuleID']}")
        print("  fix: take the value out, and revoke it if it was ever committed or pushed.")
        print("  A value that is no secret: the comment gitleaks:allow on its line, or a line")
        print("  <file>:<rule>:<line> in .gitleaksignore, with the reason above it.")
    sys.exit(1)


def _adr_header(path: Path) -> str:
    """Return the quoted lines directly under an ADR's title: status, date, edges."""
    header: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines()[1:]:
        if line.startswith(">"):
            header.append(line)
        elif line.strip() or header:
            break
    return "\n".join(header)


def check_docs() -> None:
    """Fail on structural documentation drift.

    Documentation keeps one owner per topic, links instead of copies and a
    status line on whatever is not built yet. Four consequences of that are
    checkable without understanding prose:

    - every relative link in docs/ and in the root's own documents resolves;
    - every ADR (docs/adr/adr-<slug>.md) carries a **Status:** line in the
      quoted header block under its title, and docs/index.md lists it where
      that file exists;
    - every **Amends:** edge names an ADR that mentions its amender -- one
      edge, written from both ends;
    - no code under src/ (or a workspace member's src/) cites a superseded ADR.

    This stage proves structure, not truth: whether a document still says what
    the code does stays a reader's job. A project with a documentation
    lifecycle of its own replaces the stage by naming one of its STAGES
    "Docs Integrity".
    """
    problems: list[str] = []

    documents = [PROJECT_ROOT / name for name in ROOT_DOCS if (PROJECT_ROOT / name).is_file()]
    if DOCS.is_dir():
        documents += sorted(DOCS.rglob("*.md"))
    for md in documents:
        text = FENCE.sub("", md.read_text(encoding="utf-8"))
        for raw in MD_LINK.findall(text):
            if URL_SCHEME.match(raw):
                continue
            target = unquote(raw)
            base = PROJECT_ROOT if target.startswith("/") else md.parent
            if not (base / target.lstrip("/")).exists():
                problems.append(f"{md.relative_to(PROJECT_ROOT)}: broken link {raw}")

    adrs = sorted(ADR_DIR.glob("adr-*.md"))
    headers = {adr.name: _adr_header(adr) for adr in adrs}
    index = DOCS / "index.md"
    index_text = index.read_text(encoding="utf-8") if index.is_file() else None
    for adr in adrs:
        header = headers[adr.name]
        if "**Status:**" not in header:
            problems.append(f"docs/adr/{adr.name}: no **Status:** line in its header block")
        if index_text is not None and adr.name not in index_text:
            problems.append(f"docs/adr/{adr.name}: not listed in docs/index.md")
        amends = AMENDS.search(header)
        if not amends:
            continue
        for target in sorted(set(ADR_NAME.findall(amends.group(1))) - {adr.name}):
            path = ADR_DIR / target
            if not path.is_file():
                problems.append(f"docs/adr/{adr.name}: amends {target}, which does not exist")
            elif adr.name not in path.read_text(encoding="utf-8"):
                problems.append(f"docs/adr/{target}: no counterpart edge for {adr.name}")

    superseded = [name for name, text in headers.items() if "**Superseded" in text]
    code_roots = [root for root in (SRC, *MEMBER_SRCS) if root.is_dir()]
    if superseded and code_roots:
        for py in sorted(py for root in code_roots for py in root.rglob("*.py")):
            code = py.read_text(encoding="utf-8")
            for name in superseded:
                # Only where the slug ends, or a superseded ADR would forbid
                # citing its own successor: adr-x is a prefix of adr-x-recorded.
                if re.search(rf"{re.escape(name.removesuffix('.md'))}(?![-\w])", code):
                    problems.append(f"{py.relative_to(PROJECT_ROOT)}: cites superseded {name}")

    if problems:
        print("documentation drift -- one owner per topic, links that resolve, ADRs with a status:")
        for problem in problems:
            print(f"  {problem}")
        sys.exit(1)


def check_typst_format() -> None:
    """Fail if a hand-written Typst file is not typstyle-formatted.

    This lives in the gate rather than beside it. `just check-typst` ran the
    same command, but nothing called it -- not `just check`, not `just ci` --
    so a Typst project could sit unformatted indefinitely and only find out
    when someone ran the recipe by hand.

    Only the hand-written files are checked. A freeze step writes generated
    tables and figures into publication/, and an overlay vendors its packages
    into publication/lib -- formatting either would be undone on the next
    generate, or would edit what is not ours.

    typstyle is a standalone binary, not a uv dependency, so a missing one is
    an environment problem and says so instead of failing the formatting.
    On a machine where Homebrew is not on the PATH -- a git hook, a non-login
    shell -- append it: PATH=$PATH:/home/linuxbrew/.linuxbrew/bin.
    """
    if shutil.which("typstyle") is None:
        print("typstyle not on PATH -- cannot check Typst formatting")
        print("  install: brew install typstyle")
        print("  in a hook: PATH=$PATH:/home/linuxbrew/.linuxbrew/bin")
        sys.exit(1)

    targets = [str(p) for p in TYPST_HANDWRITTEN if p.exists()]
    if not targets:
        return

    result = subprocess.run(["typstyle", "--check", *targets], cwd=PROJECT_ROOT)
    if result.returncode != 0:
        print("  fix: just fix   (or: typstyle -i publication/)")
        sys.exit(result.returncode)


def check_rust_toolchain() -> None:
    """Fail if the Rust in this repository has no pinned toolchain.

    rust-toolchain.toml is what rustup, CI and every contributor build with;
    without it rustfmt and clippy are whatever release each machine has, and a
    new lint on unchanged code turns the gate red for no reason the commit
    caused. The template renders the file for `include_rust` and moves its pin
    with every update. A cargo that is not rustup's -- Homebrew's -- does not
    read the file, so a release that differs from the pin is a note, not a
    failure; CI installs the pinned one.
    """
    problems: list[str] = []
    if not RUST_TOOLCHAIN.is_file():
        problems.append(
            "rust-toolchain.toml is missing -- the template renders it: "
            "just update-template --data include_rust=true"
        )
    if shutil.which("cargo") is None:
        problems.append("cargo is not on PATH -- install rustup, which reads the pin")
    if problems:
        print(f"{CARGO_TOML.name} without a pinned, installed toolchain:")
        for problem in problems:
            print(f"  {problem}")
        sys.exit(1)
    pinned = re.search(
        r'^channel\s*=\s*"([^"]+)"', RUST_TOOLCHAIN.read_text(encoding="utf-8"), re.M
    )
    active = subprocess.run(
        ["rustc", "--version"], cwd=PROJECT_ROOT, capture_output=True, text=True, check=False
    ).stdout.split()
    if pinned and len(active) > 1 and active[1] != pinned.group(1):
        print(f"note: rustc here is {active[1]}, rust-toolchain.toml pins {pinned.group(1)}")


def check_web_dependencies(directory: Path) -> Callable[[], None]:
    """A stage that fails with the fix when the web package cannot run its scripts."""

    def stage() -> None:
        problems = web_problems(directory)
        if problems:
            print(f"the web package ({web_label(directory)}) cannot run its scripts:")
            for problem in problems:
                print(f"  {problem}")
            sys.exit(1)

    return stage


# The package.json scripts the gate runs, in this order, where they exist:
# svelte-check or tsc, the linter, the formatter's check mode.
WEB_GATE_SCRIPTS = ("check", "lint", "format:check")


def stack_stages() -> list[Stage]:
    """The Rust and web stages, each present only where its files are.

    Detected like the Typst and workflow stages below, so a project that adds
    a crate or a web package later gets them without an edit here.
    """
    stages: list[Stage] = []
    if has_rust():
        stages.append(Stage("Rust Toolchain", check_rust_toolchain, "rust"))
        # Without cargo the toolchain stage has already said so; the two
        # below would only repeat it.
        if shutil.which("cargo") is not None:
            clippy = ["cargo", "clippy", "--workspace", "--all-targets", "--locked"]
            stages += [
                Stage(
                    "Rust Format",
                    make_cmd_runner(["cargo", "fmt", "--all", "--check"]),
                    "rust",
                    inputs=RUST_INPUTS,
                    tools=("rustc",),
                ),
                Stage(
                    "Rust Clippy",
                    make_cmd_runner([*clippy, "--", "-D", "warnings"]),
                    "rust",
                    inputs=RUST_INPUTS,
                    tools=("rustc",),
                ),
            ]
    directory = web_dir()
    if directory is not None:
        stages.append(Stage("Web Dependencies", check_web_dependencies(directory), "web"))
        # A script cannot run before its dependencies are installed; the stage
        # above names the fix once instead of every script failing with it.
        if not web_problems(directory):
            scripts = web_scripts(directory)
            label = web_label(directory)
            # Everything git sees in the package -- node_modules, the build and
            # the framework's generated files are ignored -- and the pins.
            web_inputs = (
                "**" if label == "." else f"{label}/**",
                ".node-version",
                "package.json",
                "pnpm-workspace.yaml",
            )
            stages += [
                Stage(
                    f"Web {name}",
                    make_cmd_runner(pnpm(directory, "run", name)),
                    "web",
                    inputs=web_inputs,
                    tools=("node",),
                )
                for name in WEB_GATE_SCRIPTS
                if name in scripts
            ]
    return stages


def _relative_inputs(paths: list[Path]) -> tuple[str, ...]:
    """Paths as stamp inputs: a file as itself, a directory with everything below."""
    inputs: list[str] = []
    for path in paths:
        rel = path.relative_to(PROJECT_ROOT).as_posix() if path.is_absolute() else path.as_posix()
        inputs.append(f"{rel}/**" if path.is_dir() else rel)
    return tuple(inputs)


class CommandStage:
    """A stage that runs one subprocess; `command` is part of its stamp key."""

    def __init__(self, cmd: list[str], allowed_codes: set[int]) -> None:
        self.command = cmd
        self.allowed_codes = allowed_codes

    def __call__(self) -> None:
        result = subprocess.run(self.command, cwd=PROJECT_ROOT)
        if result.returncode not in self.allowed_codes:
            sys.exit(result.returncode)


def make_cmd_runner(cmd: list[str], allowed_codes: set[int] | None = None) -> Callable[[], None]:
    """Create a runner function for simple subprocess commands."""
    return CommandStage(cmd, allowed_codes or {0})


def check_dependencies() -> None:
    """Hold each package's declared dependencies against its imports (deptry).

    A project with a package of its own is one run over src/ and scripts/,
    which import on the same `dependencies`. A workspace root declares none:
    each member is read with its own pyproject.toml and its src/ alone, since
    scripts/ run on the root's dev group there. An exception is a line under
    [tool.deptry.per_rule_ignores] in the pyproject.toml that was read.
    """
    runs: list[list[str]] = []
    if SRC.is_dir() or not MEMBER_SRCS:
        roots = [name for name in ("src", "scripts") if (PROJECT_ROOT / name).is_dir()]
        if roots:
            runs.append(roots)
    else:
        for src in MEMBER_SRCS:
            member = src.parent.relative_to(PROJECT_ROOT)
            runs.append([str(member / "src"), "--config", str(member / "pyproject.toml")])
    failed = False
    for args in runs:
        result = subprocess.run(["uv", "run", "deptry", *args], cwd=PROJECT_ROOT)
        failed = failed or result.returncode != 0
    if failed:
        sys.exit(1)


def project_stage(entry: tuple[str, Callable[[], int | None]] | Stage) -> Stage:
    """A project stage as a Stage: group "project" and no inputs, unless it says."""
    if isinstance(entry, Stage):
        return entry
    label, func = entry
    return Stage(label, func)


def stages() -> list[Stage]:
    """Every stage of the gate, in the order the transcript lists them."""
    project_stages = [project_stage(entry) for entry in PROJECT_STAGES]
    # A project with a documentation lifecycle of its own names one of its
    # STAGES "Docs Integrity", and the template's stage stands aside.
    docs_stage = [Stage("Docs Integrity", check_docs, "repo")]
    if any(stage.label == "Docs Integrity" for stage in project_stages):
        docs_stage = []

    all_stages: list[Stage] = [
        Stage("Agent Files", check_agent_files, "repo"),
        Stage("Copier Source", check_copier_source, "repo"),
        Stage("License File", check_license_file, "repo"),
        Stage("Mail Addresses", check_mail_addresses, "repo"),
        Stage("Secrets", check_secrets, "repo"),
        *docs_stage,
        *project_stages,
        # Always run: the lock is part of every key, so this stage guards them.
        Stage("Lock-File Check", make_cmd_runner(["uv", "lock", "--check"]), "python"),
        Stage("Dependencies", check_dependencies, "python", inputs=PYTHON_INPUTS),
        Stage(
            "Ruff Format Check",
            make_cmd_runner(["uv", "run", "ruff", "format", "--check", "."]),
            "python",
            inputs=PYTHON_INPUTS,
        ),
        Stage(
            "Ruff Lint",
            make_cmd_runner(["uv", "run", "ruff", "check", "."]),
            "python",
            inputs=PYTHON_INPUTS,
        ),
        # How strictly ty checks lives in pyproject.toml ([tool.ty]).
        Stage(
            "ty",
            make_cmd_runner(["uv", "run", "ty", "check", *(str(p) for p in TYPE_TARGETS)]),
            "python",
            inputs=PYTHON_INPUTS,
        ),
        *stack_stages(),
    ]

    # Detected rather than templated: this file is copied verbatim, so it cannot
    # ask include_typst. A project generated without the publication layer skips
    # the stage; one that gains it later gets the stage without an edit here.
    if PUBLICATION.is_dir():
        all_stages.append(
            Stage(
                "Typst Format Check",
                check_typst_format,
                "typst",
                inputs=_relative_inputs(TYPST_HANDWRITTEN),
                tools=("typstyle",),
            )
        )

    # Detected the same way, for include_github_actions: zizmor over .github/,
    # the workflow (pinned actions, permissions, no credentials left behind,
    # template injection) and Dependabot's file. Offline, so a hook never waits
    # on GitHub; its online audits are a manual `uv run zizmor .github/` with a
    # GH_TOKEN.
    if GITHUB.is_dir():
        all_stages.append(
            Stage(
                "Workflow Audit",
                make_cmd_runner(["uv", "run", "zizmor", "--offline", "--quiet", ".github/"]),
                "repo",
                inputs=(".github/**",),
            )
        )

    # STAGE_GROUPS and STAGE_INPUTS name any stage, the template's included.
    return [
        replace(
            stage,
            group=STAGE_GROUPS.get(stage.label, stage.group),
            inputs=(
                tuple(STAGE_INPUTS[stage.label]) if stage.label in STAGE_INPUTS else stage.inputs
            ),
        )
        for stage in all_stages
    ]


def main() -> None:
    args = sys.argv[1:]
    # A worker of runner.run_gate: one group, in a process of its own.
    if args[:1] == ["--worker"] and len(args) == 2:
        work(stages(), args[1])
        return
    if args not in ([], ["--full"]):
        print("usage: check.py [--full]")
        sys.exit(2)
    # Every stage runs on every invocation unless a stamp says it passed on
    # this very content, and the summary names every one that failed. A gate
    # that stops at the first failure shows one finding per run: after a
    # template update the stale lock file hid what ruff and ty had to say, and
    # each fix revealed the next.
    full = args == ["--full"]
    if not run_gate(stages(), Path(__file__).resolve(), full=full, ci=bool(os.environ.get("CI"))):
        sys.exit(1)


if __name__ == "__main__":
    main()

# AGENTS.md

What applies in this repository. Tools and versions are pinned in the files
that define them — `pyproject.toml`, `.python-version`, `justfile`,
`scripts/check.py` — and are not restated here. Run `just check`, the static
gate, before every commit.

👤 **Human?** Read **[README.md](README.md)** for overview and quick start.

**Commit default:** propose — draft the message, the maintainer commits. Change
this line to `execute` once atomic commits should be carried out without review.

## 1. What this project is

Zotero for agents. Reading and single writes are pyzotero's: its MCP server,
its `pyzotero` command line, both on Zotero's local API. This repository pins
pyzotero and holds what it leaves out — starting Zotero on demand, bulk changes
with a dry run, regenerating citation keys — and the skill that tells an agent
which to use (`skills/zotero/SKILL.md`). `README.md` has the commands.

- **Only Zotero's local API.** No code here reads `zotero.sqlite` or
  `~/Zotero/storage/`, calls the connector endpoints, or talks to
  `api.zotero.org`.
  **Why:** the local API is the interface Zotero documents; the rest are its
  internals. v1 used all three (tag `v1.0.0`); what that cost is in `LOGBOOK.md`.
- **Own code only for what pyzotero cannot do.** Before adding a command, check
  pyzotero's CLI and MCP tools; a gap worth closing for everyone is an issue
  upstream.
  **Why:** every line here is one pyzotero's next release can make redundant.
- **Import pyzotero's public names only** — `pyzotero`, `pyzotero.zotero_errors`,
  `pyzotero.mcp_server.main` — never a module with a leading underscore.
  **Why:** the pin moves by hand, and private modules move without notice.
- **pyzotero is pinned to one release** in `pyproject.toml`; a new one is a
  commit of its own, after reading its changelog and running the write test.
  **Why:** the MCP server holds a key that may write to the whole library.
- **No command deletes.** Removing an item is `{"deleted": 1}`, Zotero's trash.
- **The key file is pyzotero's** (`config.key_file()`); this code reads it and
  never writes, prints or copies it.

## 2. Stack

The tools and their versions are in `pyproject.toml`; ty's rules are
`[tool.ty]` there and its targets `TYPE_TARGETS` in `scripts/project_checks.py`.
Choices those files do not explain:

- **ty is the one type checker** the gate runs; the editor's Pylance only
  navigates.
- Every filesystem path is a `pathlib.Path` (ruff's PTH rules).
- **click** for the command line, because pyzotero's CLI brings it anyway.

| Item | Value |
|---|---|
| Package | `src/zotero_agent/` |
| Commands | `zotero-agent`, `zotero-mcp` (`[project.scripts]`) |

## 3. Verbs

The same in every repository built from this template; `just --list` has more.

| Verb | Does |
|---|---|
| `just setup` | build the venv, wire the git hooks |
| `just check` | the static gate, stacks at once; a stage whose inputs are unchanged since it passed is skipped (`--full` runs all) |
| `just fix` | format and apply the safe lint fixes |
| `just test` | unit + integration (`test-unit`, `test-int`, `test-system` one tier each); `just test <path>...` only the Python tests under the paths |
| `just ci` | `check`, then every test tier — a manual CI run; a push runs `ci-push`, the tiers `[tool.tiers]` names |
| `just update-template` | the next template release, base layer and overlays |

The template owns `justfile`, `scripts/*.py` and `scripts/git-hooks/`, and an
update overwrites them: this project's own recipes go into `local.just` — its
own steps inside a verb into the hooks there (`setup-local`, `fix-local`,
`test-<tier>-local`, `nuke-local`, named in `justfile`) —, its own gate stages
into `scripts/project_checks.py`, its CI runner setup into `scripts/ci-setup.sh`.

## 4. Conventions

- **English** for code, comments, docs, configs and commit messages, and Google
  style for docstrings. Another language only where this file names it, each
  place with a comment saying why.
- **Commits** follow Conventional Commits as `@commitlint/config-conventional`
  checks them; the `commit-msg` hook enforces it.
- **Tests need no Zotero** in the unit tier: the launcher takes its probes and
  its clock as arguments, bulk and keys run against `tests/fake_library.py`.
  A change to a write path is also run once against the real app (a test item,
  then the trash).
- **Tests:** every test carries exactly one tier marker and lives in the
  matching directory under `tests/` — `unit` (no network, local I/O under 1 MB,
  under a second), `integration` (real files or checked-in data, never the
  network), `system` (the full pipeline, end to end).
- **Configuration** is read and validated at the entry point — `config.py`,
  `cli.py`, `__main__.py` — and passed down as arguments; ruff refuses
  `os.environ` anywhere else (TID251).

## 5. Project structure

| Path | Purpose |
|---|---|
| `src/zotero_agent/` | Main Python package |
| `skills/zotero/` | The agent skill, linked into each harness by `linux_aurora_dx` |
| `plugin.json` | Antigravity's manifest for this repository as a plugin |
| `tests/` | Test suite (unit / integration / system) |
| `scripts/` | Build and lifecycle scripts, called from the `justfile` |
| `docs/development/` | Developer guidelines |
| `LOGBOOK.md` | Dated incidents — what went wrong, how it was diagnosed |

**App constraint:** the app writes no data of its own into this repository —
no `_workspace/`, no data directory. What it needs at run time comes from its
configuration, read once at the entry point.

## See Also

- **[README.md](README.md)** — project overview, quick start
- **[docs/STRUCTURE.md](docs/STRUCTURE.md)** — where documentation belongs

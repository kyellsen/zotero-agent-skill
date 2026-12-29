set dotenv-load

# Project-specific recipes, if any. Overlay templates (report, thesis) drop a
# project.just here; the '?' keeps this a no-op when there is none.
import? 'project.just'

# The project's own recipes -- what neither the template nor an overlay knows
# about. Kept apart so a template update never has to merge around them. A
# recipe this file also defines cannot be overridden from there: just takes the
# importing file's definition, so `test` and its siblings stay in this file.
# Its own steps inside a verb go into hooks there, each run when it exists:
# `setup-local` (setup runs it last), `fix-local` (fix runs it first),
# `test-unit-local`, `test-int-local`, `test-system-local` (each tier first)
# and `nuke-local` (nuke runs it instead of its own removal).
import? 'local.just'

# === Default ===
# --unsorted preserves the section order of this file, so a first-time reader
# meets the recipes in the order they are needed rather than alphabetically.
# Every repository's default recipe has this body; a hand-written summary beside
# it is a second list of the important verbs, and the copy is the one that goes
# stale.

# Show all recipes, grouped by section
default:
    @just --list --unsorted

# === Setup ===
alias s := setup

# setup prepares this checkout and nothing outside it: the venv, the hooks
# and, through `setup-local`, what the project builds or downloads into the
# checkout or a cache (a frontend, Ansible collections). It never writes to a
# server, an account or another repository -- every session, agent and fleet
# runs it in a fresh clone. A deploy or a run against a live service is a
# verb of its own in local.just (`just play all`), never part of setup.

# Create the venv and install everything the project needs (web dependencies too)
[group('setup')]
setup:
    uv run python scripts/setup.py
    @just install-hooks
    @if just --show setup-local >/dev/null 2>&1; then just setup-local; fi


# === Git Hooks ===

# This project stands on rung 'full' of the ladder. Every hook is
# versioned in scripts/git-hooks and wired in with core.hooksPath, so it
# survives a fresh clone and is reviewed like any other file.
#
#   commit-msg   the commit convention as a regular expression, milliseconds
#   pre-commit   'just check' — the static gate, no tests
#   pre-push     'just check', then 'just test' — adds unit and integration
#
# No rung may fail for a reason the commit did not cause: a test that needs the
# network, a socket or the data root is a system test, and system tests run in
# CI ('just ci'). Hooks are local config and do not travel with a clone, so CI
# is the layer that has to be complete.

# Wire the versioned git hooks into this clone (setup does it too)
[group('setup')]
install-hooks:
    #!/usr/bin/env bash
    set -euo pipefail
    # A linked worktree shares its config with the main checkout, so whatever
    # is set here is set there. The relative path resolves in each worktree to
    # its own scripts/git-hooks, so writing it from either is the same -- unless
    # the main checkout points somewhere else, which a worktree must not change.
    want=scripts/git-hooks
    have=$(git config --get core.hooksPath || true)
    if [ "$have" = "$want" ]; then echo "✅ core.hooksPath → $want (already)"; exit 0; fi
    if [ -n "$have" ] && [ "$(git rev-parse --git-dir)" != "$(git rev-parse --git-common-dir)" ]; then
      echo "❌ core.hooksPath is '$have' in the config this worktree shares with the main checkout -- change it there, not from a worktree"
      exit 1
    fi
    git config core.hooksPath "$want"
    echo "✅ core.hooksPath → $want"

# Remove the git hooks from this clone
[group('setup')]
uninstall-hooks:
    git config --unset core.hooksPath || true
    @echo "✅ core.hooksPath unset"


# === Code Quality ===

# Report lint findings only (no formatting, no type check)
[group('plumbing')]
lint:
    @uv run ruff check .

alias c := check

# The stages run concurrently, one group per stack, and print in their fixed
# order. A stage that declares its inputs is skipped while they are unchanged
# since it passed: a stamp over their working-tree content, its command and
# what configures it (scripts/stamps.py). `just check --full` reads no stamp,
# and `ci` runs it that way.

# Static quality gate: what CI runs. Run it before you commit (--full: no skips)
[group('daily')]
check *args:
    @uv run python scripts/check.py {{args}}

# A project's own fix steps -- a generated client, an index rebuilt from the
# files it lists -- go into a `fix-local` recipe in local.just. fix runs it
# first, so what it writes is formatted and checked with everything else.

# Auto-fix what can be fixed: format, then apply safe lint fixes (Rust and web too)
[group('daily')]
fix:
    @if just --show fix-local >/dev/null 2>&1; then just fix-local; fi
    @uv run python scripts/fix.py

# === Security ===

# Not part of `check`: an advisory appears on a day of its own, and a hook must
# not fail for what the commit did not cause. The workflow audit.yml runs this
# weekly in a public repository. Keys and tokens are the gate's "Secrets" stage.
# --no-project: reading lockfiles needs no venv, and a sync would build every
# crate first; python-dotenv is what scripts/common.py may import.

# Ask whether a locked dependency has a known vulnerability (Python, Rust, web; needs the network)
[group('release')]
audit:
    @uv run --quiet --no-project --with python-dotenv python scripts/audit.py

# === Testing ===
# scripts/tiers.py builds each tier's pytest command line: workers, xdist
# distribution and timeout from [tool.tiers.<tier>] in pyproject.toml (one
# process by default). A tier that selects no test fails -- pytest's exit 5 is
# not tolerated any more: a tier that ran nothing proved nothing.
#
# Each tier then runs the Rust and web tests of the same tier, where the
# repository carries that stack (scripts/stacks.py): unit adds `cargo test
# --lib --bins` and the package's `test:unit`, integration `cargo test --test
# '*'` and the doc tests, system the package's `test:e2e`. Nothing to run passes.
#
# A project's own step in a tier -- a build the tests load, a test runner the
# template does not know -- goes into `test-unit-local`, `test-int-local` or
# `test-system-local` in local.just. The tier runs it first, when it exists.
#
# Paths narrow a run to part of the tree, taken from the repository root:
# `just test packages/core`, `just test-unit tests/unit/test_io.py`,
# `just test-int tests/integration/test_io.py::test_reads_header`. Each tier
# runs its Python tests under the paths, with its [tool.tiers.<tier>] settings;
# a tier with none there is skipped, but the call fails when no tier ran a
# test, and a path that does not exist fails before anything runs. The paths
# are Python test paths, so a narrowed run leaves out what they do not address:
# the Rust and web tests and the test-<tier>-local hooks, which build or run
# something else -- the verb without paths runs those. test-all, ci, ci-push
# and the pre-push hook take no paths and run everything.

# Run unit tests only (no network, local I/O under 1 MB, under a second each)
[group('plumbing')]
[positional-arguments]
test-unit *paths:
    @just _tiers unit "$@"

# Run integration tests (real files or checked-in data, never the network)
[group('plumbing')]
[positional-arguments]
test-int *paths:
    @just _tiers int "$@"

# Run system tests (slow, end-to-end; not part of 'just test')
[group('plumbing')]
[positional-arguments]
test-system *paths:
    @just _tiers system "$@"

alias t := test

# The everyday run, and what pre-push runs: unit + integration (paths: part of the tree)
[group('release')]
[positional-arguments]
test *paths:
    @just _tiers unit,int "$@"

# The body of every test verb. Without paths each tier runs in turn: its
# test-<tier>-local hook, its pytest, its Rust and web tests. With paths one
# tiers.py call runs the tiers' Python tests under them, so that it can fail
# the call when no tier ran a test.
#
# With TIERS_BASE set to a commit -- `just push` and the workflow set the
# newest proved one (scripts/proof.py) -- a verb without paths runs only the
# tiers [tool.tiers.paths] assigns to what changed since then; a path no glob
# names runs every tier (scripts/tiers.py, "A change selects its tiers").
[positional-arguments]
_tiers tiers *paths:
    #!/usr/bin/env bash
    set -euo pipefail
    IFS=, read -ra tiers <<<"$1"
    shift
    if [ $# -gt 0 ]; then exec uv run python scripts/tiers.py pytest "${tiers[@]}" -- "$@"; fi
    if [ -n "${TIERS_BASE:-}" ]; then
      read -ra tiers <<<"$(uv run python scripts/tiers.py select "$(IFS=,; echo "${tiers[*]}")")"
    fi
    for tier in "${tiers[@]}"; do
      if just --show "test-$tier-local" >/dev/null 2>&1; then just "test-$tier-local"; fi
      uv run python scripts/tiers.py pytest "$tier"
      uv run python scripts/stacks.py test "$tier"
    done

# Every tier a machine can run — hardware and manual tiers never go here
[group('release')]
test-all: test-unit test-int test-system

# === CI Pipeline ===

# Composition, not a mode: the tier list lives in the recipes above and nowhere
# else. This used to be a CI mode inside check.py, which meant the script
# carried a second copy of it — and the copy that drifts is the one nobody reads.

# The CI entry point: the gate, then every tier a machine can run
[group('release')]
ci: (check "--full") test-all

# The workflow splits `ci` in two jobs. `fast` runs `ci-push` on every push
# and pull request: the gate and the tiers `push` in [tool.tiers] names, the
# unit tier by default, in a few minutes. `full` runs `ci-rest`, every other
# tier, and only where no proof stands for the commit: `just push` below runs
# `ci` here, pushes and marks the commit (scripts/proof.py), and GitHub skips
# the full job for a marked commit. A release tag and a manual run always run
# both. Together the two are `ci`, so a tier is in exactly one of them --
# but for a tier [tool.tiers] workstation names: no runner can run it, so it
# is in neither, `just push` alone proves it, and the plan at the end of
# `fast` fails where a change needs it and the commit carries no mark.

# The fast job: the gate, then the tiers [tool.tiers] push names
[group('release')]
ci-push: (check "--full")
    #!/usr/bin/env bash
    set -euo pipefail
    tiers=$(uv run python scripts/tiers.py push)
    for tier in $tiers; do just "test-$tier"; done

# The full job: every tier ci-push leaves out
[group('release')]
ci-rest:
    #!/usr/bin/env bash
    set -euo pipefail
    tiers=$(uv run python scripts/tiers.py rest)
    for tier in $tiers; do just "test-$tier"; done

# Run ci on a clean tree, push (arguments go to git push) and mark the commit as proved
[group('release')]
[positional-arguments]
push *args:
    uv run python scripts/proof.py push "$@"

# === Template ===
# This repository updates from its copier template, release tag to release
# tag: tooling files are overwritten, extension files (pyproject.toml,
# .gitignore, the workflow) 3-way merged with conflicts marked inline, content
# files never touched. An overlay (.copier-answers.<overlay>.yml) is a layer of
# its own. copier updates a clean tree only, so where an overlay follows, the
# recipe stops after the first layer that changed something: commit it, run
# the recipe again, and that layer is a no-op while the next one updates.
# The update leaves uv.lock stale, so the recipe re-locks. Extra arguments go
# to the base layer's copier update (--vcs-ref v8.1.0, say).

# Pull the newest template release into this repository, layer by layer
[group('plumbing')]
[positional-arguments]
update-template *args:
    #!/usr/bin/env bash
    set -euo pipefail
    if [ -n "$(git status --porcelain)" ]; then
      echo "❌ the working tree is not clean -- commit first, so the update is one reviewable diff"
      exit 1
    fi
    if command -v copier >/dev/null; then copier=(copier); else copier=(uvx copier); fi
    layers=(.copier-answers.yml)
    for f in .copier-answers.*.yml; do
      if [ -e "$f" ]; then layers+=("$f"); fi
    done
    stopped=""
    pending=""
    for answers in "${layers[@]}"; do
      if [ -n "$stopped" ]; then pending="$pending $answers"; continue; fi
      echo "→ copier update --answers-file $answers"
      if [ "$answers" = .copier-answers.yml ]; then
        "${copier[@]}" update --answers-file "$answers" --defaults --conflict inline "$@"
      else
        "${copier[@]}" update --answers-file "$answers" --defaults --conflict inline
      fi
      if [ -n "$(git status --porcelain)" ]; then stopped=yes; fi
    done
    pending=${pending# }
    conflicts=$( { git diff --name-only; git ls-files --others --exclude-standard; } \
      | sort -u | while read -r f; do
          if [ -f "$f" ] && grep -qE '^(<{7}|>{7}) ' "$f"; then echo "$f"; fi
        done)
    rejects=$(git ls-files --others --exclude-standard -- '*.rej')
    if [ -n "$conflicts$rejects" ]; then
      echo "❌ the update left conflicts -- resolve them, then run: uv lock"
      printf '  %s\n' $conflicts $rejects
      exit 1
    fi
    echo "→ uv lock (the update leaves uv.lock stale)"
    uv lock
    src=$(sed -n 's/^_src_path: *//p' .copier-answers.yml)
    ref=$(sed -n 's/^_commit: *//p' .copier-answers.yml)
    echo
    echo "✅ template updated to $ref. What is left:"
    echo "  just fix      the ruff target follows python_version, so formatting may move"
    echo "  just check --full   every stage runs and names what still fails"
    echo "  uv sync --no-build  after a python_version change: names each pin without a wheel,"
    echo "                      which 'uv lock --upgrade-package <name>' moves (not --upgrade)"
    echo "  content files (AGENTS.md, README.md, docs/, scripts/project_checks.py) are never"
    echo "  updated; compare them by hand with a fresh render:"
    echo "    copier copy --defaults --data-file .copier-answers.yml --vcs-ref $ref $src /var/tmp/$(basename "$PWD")-render"
    echo "  then review 'git diff' and commit"
    if [ -n "$pending" ]; then
      echo
      echo "⚠️  not yet updated: $pending -- copier updates a clean tree only."
      echo "   Commit this layer, then run 'just update-template' again."
    fi


# === Cleanup (3 Stages) ===

# Stage 1: Clear caches (safe, daily)
[group('plumbing')]
clean:
    @uv run python scripts/clean.py

# Stage 2: clean + remove .venv (reinstall required: just setup)
[group('plumbing')]
distclean: clean
    rm -rf .venv
    @echo "✅ .venv removed. Run 'just setup' to reinstall."

# A library or an app generates nothing of its own; what nuke removes is what a
# build leaves behind (target/ is a compiled extension's). No prompt: nuke must
# run unattended, and there is no data to lose.
#
# A project whose build leaves more, or less, to remove defines `nuke-local` in local.just: nuke runs it
# instead of its own removal, first, while the venv is still there for a
# script, and distclean after it.

# Stage 3: distclean + build artefacts (Factory Reset)
[group('plumbing')]
nuke:
    @if just --show nuke-local >/dev/null 2>&1; then just nuke-local; else just _nuke-template; fi
    @just distclean
    @echo "✅ Factory Reset. Run 'just setup' to start fresh."

# What nuke removes when local.just defines no nuke-local
_nuke-template:
    rm -rf build dist site target

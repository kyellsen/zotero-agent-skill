# Testing Guide

> **Status:** Normative (Mandatory) · **Scope:** All Contributors & AI Agents

Tiers, markers and test directories are set in `AGENTS.md`, "Conventions",
and registered in `pyproject.toml`. This file holds only what those leave open.

Each tier directory arrives with a `test_smoke.py`. Replace it with real tests —
but do **not** delete it until you have some: a tier without a directory, or
one whose `-m <tier>` selects no test, fails, and `just test` / `just ci` turn
red on it.

---

## 1. Running Tests

| Command | Runs | Who runs it |
| --- | --- | --- |
| `just test-unit`, `just test-int`, `just test-system` | one tier | you, while coding |
| `just test` | unit + integration | you, and the `pre-push` hook |
| `just test-all` | every tier a machine can run | — |
| `just ci` | `just check`, then `just test-all` | CI, run by hand (workflow_dispatch) |
| `just ci-push` | `just check`, then the tiers `push` in `[tool.tiers]` names | CI, on push and pull request |

`just check` runs no test: it is the static gate before every commit.

`[tool.tiers]` in `pyproject.toml` holds what this project decides about its
tiers. `push` names the tiers a push runs on GitHub, every tier by default; a
tier that outgrows the run's 15 minutes -- a system tier on a database -- is
left out there and runs on demand and locally.

Each tier runs in one process unless its table says otherwise:

```toml
[tool.tiers.unit]
workers = 10        # pytest-xdist processes, capped at the CPUs; "auto": one per CPU
dist = "loadfile"   # load, loadscope, loadfile, loadgroup, worksteal
timeout = 2         # per-test seconds; unset, addopts' --timeout is the base
args = []           # more pytest arguments; "{timeout_factor}" is replaced
```

`scripts/tiers.py` puts `-n` on the command line, never into `addopts` or
`PYTEST_ADDOPTS`, so a test that starts a pytest of its own runs it in one
process. With more than one worker it stretches the timeout by
`max(1, 2 × workers / CPUs)` (exported as `TIERS_TIMEOUT_FACTOR` for a conftest
that keeps budgets of its own) and caps each worker's BLAS, OpenMP, Rayon and
Polars threads at CPUs / workers. `TIERS_WORKERS=1 just test` runs one process,
for a debugger. Parallel-safe tests write only below `tmp_path`, bind no fixed
port and share no module-level state; a module-scoped fixture that is costly to
build wants `dist = "loadfile"` or `"loadscope"`, so it is built once per
worker.

---

## 2. Data the Tests Read

A test that needs a data root from `.env`, the network or a running service is
a `system` test, never an `integration` one: `just test` runs on every push and
must not fail for a reason the commit did not cause. Such a test skips with
`pytest.skip` when its data is absent, and does **not** mock the data source —
the real I/O is what it exists to test.

---

## 3. Test Quality & Anti-Patterns

> **Status:** Normative (Mandatory)
> This section is especially critical for AI-generated code.

### 3.1 Anti-Patterns (FORBIDDEN)

The following patterns will lead to test rejection:

- **Existence/Import Tests:** Tests that only verify imports or whether a function exists without asserting observable behavior.
- **Trivial Equality:** Tests that only assert constants or default values (unless the value is an explicit domain contract).
- **Call-Chain Mirroring:** Tests that replicate internal logic instead of testing visible behavior.
- **Mock-Heavy Verification:** Tests whose primary logic consists of setting up mocks rather than verifying domain logic. If mocking is substantially larger than the assertion, the test design is flawed.

### 3.2 Delete vs. Refactor Rule

- **DELETE** if a test provides no clear business or architectural value.
- **DELETE** if a test artificially inflates coverage but would not catch a real regression.
- **REFACTOR** if a test covers a valuable contract but is written in a brittle way.

### 3.3 Guidelines for AI Agents

- **Check Before Adding:** Before adding a new test, verify whether an existing higher-level test already covers the same failure space.
- **Prioritize Simplicity:** Favor simplicity and readability over exhaustive completeness.
- **Avoid Coverage-Driven Bloat:** Do not generate tests solely to increase coverage.
- **Document Intent:** New tests must clearly state (via naming or docstrings) the specific behavior they are safeguarding.

---

## 4. Naming Conventions

| Element | Convention | Example |
| --- | --- | --- |
| Test file | `test_<module>.py` | `test_tensile.py` |
| Test class | `Test<Feature>` | `TestLoadTensileTestTXT` |
| Test function | `test_<behavior>` | `test_rejects_missing_columns` |

Test names should describe the **expected behavior**, not the implementation detail.

---

## See Also

- `AGENTS.md`, "Conventions" — tiers, markers, directories
- `pyproject.toml` `[tool.pytest.ini_options]` — registered markers

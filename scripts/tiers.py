"""The test tiers' settings, read from ``[tool.tiers]`` in pyproject.toml.

Called by: just ci-push (``push``), ci-rest (``rest``), every test verb
(``select <tier>,...`` and ``pytest <tier>... [-- <path>...]``) -- the one
place a tier's pytest command line is built and the one place that decides
which tiers a change needs -- and scripts/proof.py, which plans the
workflow's full job with it.

pyproject.toml is the project's to extend -- an update 3-way merges it -- so
what a project decides about its tiers lives there, and the justfile and the
workflow that read it stay the template's:

    [tool.tiers]
    push = ["unit"]                    the tiers the workflow's fast job runs
                                       after the gate; every other tier is the
                                       full job's, which a local proof skips
    workstation = ["system"]           tiers no GitHub runner can run (private
                                       data, a database, hardware); none by
                                       default. Never the full job's: the mark
                                       of `just push` alone proves them, and
                                       for a change that needs one and has no
                                       mark the plan fails at once

    [tool.tiers.paths]                 which tiers a changed path needs
    unit = ["src/**", "tests/unit/**"] a glob from the repository root, `**`
    none = ["**/*.md"]                 across directories; `none` needs no tier

    [tool.tiers.unit]                  also .int and .system, each optional
    workers = 1                        pytest-xdist processes; 1 runs in one
                                       process as before, "auto" one per CPU,
                                       and no tier gets more than the CPUs
    dist = "load"                      xdist's distribution mode with more
                                       than one worker (load, loadscope,
                                       loadfile, loadgroup, worksteal)
    timeout = 5                        per-test seconds, passed as --timeout;
                                       unset, addopts' --timeout is the base
    args = []                          further pytest arguments for this tier;
                                       "{timeout_factor}" is replaced

A project without the table gets the defaults, which are what the template did
before the table existed: every tier on every run, each in one process.

**A change selects its tiers.** With TIERS_BASE set to a commit, a verb runs
only the tiers that [tool.tiers.paths] assigns to the paths changed between it
and HEAD (TIERS_HEAD). A path no glob names selects every tier -- an unknown
file proves nothing about what it breaks -- and so does a base git cannot
read, an all-zero one (a new branch) and a release tag (GITHUB_REF
refs/tags/...), which always runs everything. Without TIERS_BASE nothing is
narrowed. `just push` and the workflow both set it to the newest proved commit
(scripts/proof.py), the workflow to the pull request's base for one, so both
pick the same tiers.

**The worker budget.** TIERS_MAX_WORKERS caps every tier's workers, "auto"
included, for a caller that runs several test suites at once (fleet,
workpack): 21 clones that each took every core put a load of 65 on 16 cores.

**More than one worker.** `-n` goes on this command line and never into addopts
or PYTEST_ADDOPTS, where a test that starts a pytest of its own would inherit
it. Workers share the cores with each other and with whatever else the machine
runs, so the per-test timeout is stretched by the larger of 2 * workers / CPUs
and (load + workers) / CPUs, the one-minute load average taken at the start,
never below a TIERS_TIMEOUT_FACTOR the caller set. The factor is exported as
TIERS_TIMEOUT_FACTOR for a conftest or plugin that keeps budgets of its own --
a test that times itself against a limit multiplies the limit by it -- and
each worker's
native thread pools (BLAS/OpenMP, Rayon, Polars) are capped at CPUs / workers
unless the environment already sets them. `TIERS_WORKERS=1 just test` runs every
tier in one process, for a debugger or a bisect.

**Nothing selected fails.** pytest exits 5 when `-m <tier>` selects no test; a
tier that ran nothing has proved nothing, so that is a failure here, as is a
tier without a directory. `--strict-markers` turns a misspelt tier marker into
an error instead of a test that no tier selects.

**Paths narrow the tiers.** ``pytest unit int -- packages/core`` runs each
tier's tests that lie under the paths (a directory, a file, a ``file::test``
node id, taken from the repository root), with the tier's own settings. A path
inside a tier directory narrows that tier to it; a path above one (a package, a
``tests/``) selects the whole tier directory below it. A tier with nothing under
the paths is skipped, but the call fails when no tier ran a test -- a misspelt
path must not pass -- and a path that does not exist fails before any test runs.
"""

import math
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path, PurePosixPath
from typing import Any, NoReturn

from common import PROJECT_ROOT, print_error, print_header, workspace_members

# The tiers in ladder order, named as the recipes name them (just test-<tier>),
# with the directory and marker each runs.
TIERS = ("unit", "int", "system")
TIER_DIR = {"unit": "unit", "int": "integration", "system": "system"}
NO_TEST_SELECTED = 5  # pytest's exit code when nothing was collected or selected
TIER_KEYS = {"workers", "dist", "timeout", "args"}
PATH_KEYS = (*TIERS, "none")
DIST_MODES = ("load", "loadscope", "loadfile", "loadgroup", "worksteal")

# The native thread pools a test process may start, one per worker otherwise
# sized to every core: BLAS and OpenMP (numpy, scipy), Rayon (a Rust
# extension), Polars.
THREAD_VARIABLES = (
    "OMP_NUM_THREADS",
    "OPENBLAS_NUM_THREADS",
    "MKL_NUM_THREADS",
    "VECLIB_MAXIMUM_THREADS",
    "NUMEXPR_NUM_THREADS",
    "RAYON_NUM_THREADS",
    "POLARS_MAX_THREADS",
)

ADDOPTS_TIMEOUT = re.compile(r"--timeout[= ](\d+(?:\.\d+)?)")


def fail(message: str) -> NoReturn:
    """Name what is wrong with [tool.tiers] and stop."""
    print(f"pyproject.toml [tool.tiers]: {message}")
    sys.exit(2)


def pyproject() -> dict[str, Any]:
    return tomllib.loads((PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8"))


def settings() -> dict[str, Any]:
    """The [tool.tiers] table; an absent one reads as empty."""
    table = pyproject().get("tool", {}).get("tiers", {})
    if not isinstance(table, dict):
        fail("is not a table")
    return table


def named_tiers(key: str, default: list[str]) -> list[str]:
    """The tiers [tool.tiers] lists under key, checked, in ladder order."""
    value = settings().get(key, default)
    if not isinstance(value, list) or not all(isinstance(tier, str) for tier in value):
        fail(f"{key} must be a list of tier names out of {', '.join(TIERS)}")
    unknown = sorted(set(value) - set(TIERS))
    if unknown:
        fail(f"{key} names {', '.join(unknown)} -- the tiers are {', '.join(TIERS)}")
    return [tier for tier in TIERS if tier in value]


def push_tiers() -> list[str]:
    """The tiers the push and pull-request run executes, in ladder order."""
    return named_tiers("push", list(TIERS))


def workstation_tiers() -> list[str]:
    """The tiers no GitHub runner can run: only the mark of `just push` proves them."""
    value = named_tiers("workstation", [])
    both = [tier for tier in value if tier in push_tiers()]
    if both:
        fail(f"workstation names {', '.join(both)}, which push runs on GitHub -- one or the other")
    return value


def tier_settings(tier: str) -> dict[str, Any]:
    """[tool.tiers.<tier>], checked: only known keys, each of the right kind."""
    table = settings().get(tier, {})
    if not isinstance(table, dict):
        fail(f"{tier} is not a table")
    unknown = sorted(set(table) - TIER_KEYS)
    if unknown:
        fail(f"{tier} has {', '.join(unknown)} -- the keys are {', '.join(sorted(TIER_KEYS))}")
    workers = table.get("workers", 1)
    if workers != "auto" and not (isinstance(workers, int) and workers >= 1):
        fail(f'{tier}.workers must be a whole number from 1, or "auto"')
    if table.get("dist", "load") not in DIST_MODES:
        fail(f"{tier}.dist must be one of {', '.join(DIST_MODES)}")
    timeout = table.get("timeout")
    if timeout is not None and not (isinstance(timeout, int | float) and timeout > 0):
        fail(f"{tier}.timeout must be a number of seconds")
    args = table.get("args", [])
    if not isinstance(args, list) or not all(isinstance(arg, str) for arg in args):
        fail(f"{tier}.args must be a list of strings")
    return table


def base_timeout(table: dict[str, Any]) -> float | None:
    """The tier's own timeout, else the --timeout in addopts, else none."""
    if table.get("timeout") is not None:
        return float(table["timeout"])
    ini = pyproject().get("tool", {}).get("pytest", {}).get("ini_options", {})
    found = ADDOPTS_TIMEOUT.search(str(ini.get("addopts", "")))
    if found:
        return float(found.group(1))
    if isinstance(ini.get("timeout"), int | float | str):
        return float(ini["timeout"])
    return None


def positive(value: str | None, name: str) -> float | None:
    """An environment number above zero, or None when unset."""
    if not value:
        return None
    try:
        number = float(value)
    except ValueError:
        number = 0.0
    if number <= 0:
        print_error(f"{name}={value} -- a number above zero")
        sys.exit(2)
    return number


def timeout_factor(workers: int, cpus: int, floor: float | None) -> float:
    """How much slower a test may run here than alone on an idle machine.

    Workers share the cores (2 * workers / CPUs, as before), and so do the
    other processes the load average counts, a second suite included. Taken
    once at the start, rounded up to a tenth; never below the caller's floor.
    """
    try:
        load = os.getloadavg()[0]
    except OSError:
        load = 0.0
    factor = max(1.0, floor or 1.0, (load + workers) / cpus)
    if workers > 1:
        factor = max(factor, 2 * workers / cpus)
    return math.ceil(factor * 10) / 10


def tier_paths(tier: str) -> list[str]:
    """The tier's test directories: tests/<dir>, and every workspace member's."""
    name = TIER_DIR[tier]
    candidates = [PROJECT_ROOT / "tests" / name] + [
        member / "tests" / name for member in workspace_members()
    ]
    seen: list[str] = []
    for path in candidates:
        if not path.is_dir():
            continue
        rel = path.relative_to(PROJECT_ROOT).as_posix()
        if rel not in seen:
            seen.append(rel)
    return seen


def run_pytest(tier: str, paths: list[str]) -> int:
    """Run the Python tests of one tier under paths; return pytest's exit code."""
    table = tier_settings(tier)
    marker = TIER_DIR[tier]
    cpus = os.process_cpu_count() or 1
    environ = os.environ  # noqa: TID251 -- this script starts the test run
    override = environ.get("TIERS_WORKERS")
    wanted = table.get("workers", 1) if not override else int(override)
    budget = positive(environ.get("TIERS_MAX_WORKERS"), "TIERS_MAX_WORKERS") or cpus
    workers = max(1, min(cpus if wanted == "auto" else int(wanted), cpus, int(budget)))
    factor = timeout_factor(
        workers, cpus, positive(environ.get("TIERS_TIMEOUT_FACTOR"), "TIERS_TIMEOUT_FACTOR")
    )

    cmd = [*pytest_command(), *paths, "-m", marker, "-q", "-rs", "--strict-markers"]
    env = dict(os.environ)  # noqa: TID251 -- the test run's environment, set up here
    # Agent shells export PYTHONDONTWRITEBYTECODE=1. Python then reads .pyc but
    # never writes one, and pytest skips its assertion-rewrite cache, so every
    # module changed since the last run from a plain shell is compiled again in
    # every worker on every run: about 4 s of an 18 s unit tier, measured. The
    # caches go to __pycache__/, which .gitignore ignores.
    env.pop("PYTHONDONTWRITEBYTECODE", None)
    plan = "1 process"
    if workers > 1:
        cmd += ["-n", str(workers), "--dist", table.get("dist", "load")]
        threads = str(max(1, cpus // workers))
        for variable in THREAD_VARIABLES:
            env.setdefault(variable, threads)
        plan = (
            f"{workers} workers (dist {table.get('dist', 'load')}), native threads {threads} each"
        )
    base = base_timeout(table)
    if base is not None and (table.get("timeout") is not None or factor > 1):
        cmd.append(f"--timeout={math.ceil(base * factor)}")
        plan += f", timeout {base:g} s x {factor:g}"
    env["TIERS_TIMEOUT_FACTOR"] = f"{factor:g}"
    cmd += [arg.replace("{timeout_factor}", f"{factor:g}") for arg in table.get("args", [])]

    print(f"→ {tier}: {plan}")
    print(f"$ {' '.join(cmd)}", flush=True)
    return subprocess.run(cmd, cwd=PROJECT_ROOT, env=env, check=False).returncode


def run_tier(tier: str) -> None:
    """Run one whole tier; a tier that selects no test fails."""
    marker = TIER_DIR[tier]
    print_header(f"Running {marker.title()} Tests")
    paths = tier_paths(tier)
    sys.stdout.flush()  # the header before the error, which goes to stderr
    if not paths:
        print_error(
            f"no tests/{marker} directory -- every tier ships a test_smoke.py; "
            "a tier that runs nothing proves nothing"
        )
        sys.exit(1)
    code = run_pytest(tier, paths)
    if code == NO_TEST_SELECTED:
        print_error(
            f"no test selected in {', '.join(paths)} by -m {marker} -- every test "
            f"there carries @pytest.mark.{marker}; a tier that runs nothing proves nothing"
        )
        sys.exit(1)
    if code:
        sys.exit(code)


def resolve_targets(targets: list[str]) -> list[tuple[Path, str]]:
    """Each path (or file::test node id) as an absolute path and its node part."""
    resolved = []
    for target in targets:
        path, sep, node = target.partition("::")
        absolute = (PROJECT_ROOT / path).resolve()
        if not absolute.exists():
            print_error(f"{path} does not exist -- paths are taken from the repository root")
            sys.exit(1)
        resolved.append((absolute, sep + node))
    return resolved


def narrow(tier: str, targets: list[tuple[Path, str]]) -> list[str]:
    """The tier's test paths under targets.

    A target inside a tier directory narrows the tier to the target; a tier
    directory inside a target is selected whole.
    """
    selected: list[str] = []
    for directory in (PROJECT_ROOT / path for path in tier_paths(tier)):
        for path, node in targets:
            if path == directory or directory in path.parents:
                candidate = f"{shown(path)}{node}"
            elif path in directory.parents:
                candidate = shown(directory)
            else:
                continue
            if candidate not in selected:
                selected.append(candidate)
    return selected


def shown(path: Path) -> str:
    """A path as pytest gets it: relative to the repository root where it can be."""
    if path.is_relative_to(PROJECT_ROOT):
        return path.relative_to(PROJECT_ROOT).as_posix()
    return str(path)


def run_narrowed(tiers: list[str], targets: list[str]) -> None:
    """Run each tier's tests under targets; fail when no tier ran one."""
    resolved = resolve_targets(targets)
    ran = False
    for tier in tiers:
        print_header(f"Running {TIER_DIR[tier].title()} Tests")
        paths = narrow(tier, resolved)
        if not paths:
            print(f"→ {tier}: no tests/{TIER_DIR[tier]} under the paths, skipped")
            continue
        code = run_pytest(tier, paths)
        if code == NO_TEST_SELECTED:
            print(f"→ {tier}: no test marked {TIER_DIR[tier]} under the paths, skipped")
            continue
        if code:
            sys.exit(code)
        ran = True
    if not ran:
        sys.stdout.flush()
        print_error(
            f"no test of tier {', '.join(tiers)} under {' '.join(targets)} -- a path "
            "narrows the Python tests, so it lies inside a tests/<tier> directory or "
            "above one; the Rust and web tests run with the verb alone"
        )
        sys.exit(1)


def rest_tiers() -> list[str]:
    """The tiers the push run leaves to the full job, in ladder order."""
    taken = push_tiers() + workstation_tiers()
    return [tier for tier in TIERS if tier not in taken]


def path_table() -> dict[str, list[str]] | None:
    """[tool.tiers.paths], checked; None when the project has none."""
    table = settings().get("paths")
    if table is None:
        return None
    if not isinstance(table, dict):
        fail("paths is not a table")
    for key, globs in table.items():
        if key not in PATH_KEYS:
            fail(f"paths has {key} -- the keys are {', '.join(PATH_KEYS)}")
        if not isinstance(globs, list) or not all(isinstance(g, str) for g in globs):
            fail(f"paths.{key} must be a list of globs")
    return table


def changed_paths() -> tuple[list[str] | None, str]:
    """The paths changed since TIERS_BASE, or None and why every tier runs."""
    environ = os.environ  # noqa: TID251 -- the caller names the commits here
    base = environ.get("TIERS_BASE", "").strip()
    head = environ.get("TIERS_HEAD", "").strip() or "HEAD"
    if environ.get("GITHUB_REF", "").startswith("refs/tags/"):
        return None, "a release tag runs every tier"
    if not base:
        return None, ""
    if not base.strip("0"):
        return None, "a new branch has no base to compare with"
    result = subprocess.run(
        ["git", "diff", "--name-only", "--no-renames", base, head],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode:
        return None, f"git cannot compare {base[:12]} with {head}"
    return [line for line in result.stdout.splitlines() if line], f"since {base[:12]}"


def select(candidates: list[str]) -> list[str]:
    """The candidates the changed paths need; reasons go to stderr."""
    paths, why = changed_paths()
    table = path_table() if paths is not None else None
    if paths is not None and table is None:
        why = "no [tool.tiers.paths], so every change runs every tier"
    if paths is None or table is None:
        if why:
            print(f"→ tiers: {why}", file=sys.stderr)
        return candidates
    chosen: set[str] = set()
    for path in paths:
        keys = [
            k for k, globs in table.items() if any(PurePosixPath(path).full_match(g) for g in globs)
        ]
        if not keys:
            print(
                f"→ tiers: {path} matches no glob in [tool.tiers.paths], every tier runs",
                file=sys.stderr,
            )
            return candidates
        chosen.update(k for k in keys if k != "none")
    picked = [tier for tier in candidates if tier in chosen]
    left = [tier for tier in candidates if tier not in chosen]
    print(
        f"→ tiers: {len(paths)} paths changed {why}; "
        f"run {', '.join(picked) or 'none'}" + (f", skip {', '.join(left)}" if left else ""),
        file=sys.stderr,
    )
    return picked


def pytest_command() -> list[str]:
    """The venv's pytest, the one `uv run` resolved for this script."""
    script = Path(sys.executable).with_name("pytest")
    return [str(script)] if script.is_file() else [sys.executable, "-m", "pytest"]


def main() -> None:
    args = sys.argv[1:]
    if args == ["push"]:
        print(" ".join(push_tiers()))
        return
    if args == ["rest"]:
        print(" ".join(rest_tiers()))
        return
    if len(args) == 2 and args[0] == "select":
        wanted = [tier for tier in args[1].split(",") if tier]
        if wanted and set(wanted) <= set(TIERS):
            print(" ".join(select([tier for tier in TIERS if tier in wanted])))
            return
    if args[:1] == ["pytest"]:
        rest = args[1:]
        split = rest.index("--") if "--" in rest else len(rest)
        tiers, targets = rest[:split], rest[split + 1 :]
        if tiers and set(tiers) <= set(TIERS) and len(set(tiers)) == len(tiers):
            if targets:
                run_narrowed(tiers, targets)
            else:
                for tier in tiers:
                    run_tier(tier)
            return
    print(
        "usage: tiers.py push | rest | select <tier>,... "
        f"| pytest {{{'|'.join(TIERS)}}}... [-- <path>...]"
    )
    sys.exit(2)


if __name__ == "__main__":
    main()

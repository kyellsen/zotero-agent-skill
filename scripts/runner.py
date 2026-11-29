"""Runs the gate's stages and prints the summary with timings. Used by check.py.

Named for what it does, not for what calls it. The file was `pipeline.py`, which
read as the implementation behind `just pipeline` -- a recipe it has nothing to
do with.

**Concurrent by group, printed in order.** Every stage names a group -- its
stack: python, rust, web, typst, repo, or project for a project's own stage
unless it names another. The groups run at the same time, each in a process of
its own, and the stages of one group one after another in the gate's order. A
stage's output, its subprocesses' included, is captured into a file of its
own (the process's stdout and stderr are redirected while it runs), and the
stages are printed in the gate's fixed order as soon as each one and every one
before it has finished: the transcript reads as if they had run one by one.
**Why processes:** a stage may print, call sys.exit or start a tool that
writes straight to the terminal; only a process of its own keeps that apart
without asking every stage to cooperate. Stages that touch the same files
belong in one group.

**Skipped when unchanged.** A stage that declares its inputs is not run again
while a stamp says it passed on exactly this content (scripts/stamps.py); it is
printed as unchanged. Every stage runs every time otherwise, and the summary
names every one that failed: a gate that stops at the first failure shows one
finding per run.
"""

import json
import os
import subprocess
import sys
import tempfile
import time
import traceback
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import stamps

from common import PROJECT_ROOT, Colors, fmt_duration

POLL_SECONDS = 0.05


@dataclass(frozen=True)
class Stage:
    """One stage of the gate.

    inputs: the files the stage reads, as globs relative to the root (`**`
    spans directories); None means it always runs. tools: executables whose
    build is part of its key, beside the command's own.
    """

    label: str
    run: Callable[[], int | None]
    group: str = "project"
    inputs: tuple[str, ...] | None = None
    tools: tuple[str, ...] = field(default=())

    @property
    def command(self) -> list[str] | None:
        """The subprocess a command stage runs (make_cmd_runner), else None."""
        return getattr(self.run, "command", None)

    @property
    def identity(self) -> str:
        """What the stage runs, for its stamp key."""
        if self.command:
            return json.dumps(self.command)
        # A Callable need not be a function: a partial or an object with
        # __call__ has no __qualname__ of its own, so its type's stands in.
        name = getattr(self.run, "__qualname__", type(self.run).__qualname__)
        return f"{self.run.__module__}.{name}"


@dataclass
class Result:
    status: str  # "pass", "fail" or "unchanged"
    elapsed: float = 0.0
    output: str = ""
    detail: str = ""


# ── The worker: one group, in a process of its own ─────────────────────────


def work(stages: Sequence[Stage], spec_file: str) -> None:
    """Run the stages a spec names, one after another, each captured to a file."""
    spec = json.loads(Path(spec_file).read_text(encoding="utf-8"))
    outdir = Path(spec["outdir"])
    for index, label in zip(spec["indices"], spec["labels"], strict=True):
        stage = stages[index]
        if stage.label != label:
            msg = f"stage {index} is {stage.label!r} here, {label!r} in the parent"
            raise RuntimeError(msg)
        status, elapsed, detail = _run_captured(stage, outdir / f"{index}.out")
        _write_json(
            outdir / f"{index}.json",
            {"status": status, "elapsed": elapsed, "detail": detail},
        )


def _run_captured(stage: Stage, out_path: Path) -> tuple[str, float, str]:
    """Run one stage with stdout and stderr, at the descriptor level, in a file."""
    sys.stdout.flush()
    sys.stderr.flush()
    saved = os.dup(1), os.dup(2)
    out = os.open(out_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
    os.dup2(out, 1)
    os.dup2(out, 2)
    start = time.monotonic()
    status, detail = "pass", ""
    try:
        res = stage.run()
        if isinstance(res, int) and res > 0:
            detail = f"{res} skipped"
    except SystemExit as e:
        if e.code not in (0, None):
            status, detail = "fail", f"exit {e.code}"
    except Exception as e:  # a stage that raises fails, with its traceback
        traceback.print_exc()
        status, detail = "fail", f"{type(e).__name__}: {e}"
    finally:
        elapsed = time.monotonic() - start
        sys.stdout.flush()
        sys.stderr.flush()
        os.dup2(saved[0], 1)
        os.dup2(saved[1], 2)
        for fd in (*saved, out):
            os.close(fd)
    return status, elapsed, detail


def _write_json(path: Path, data: dict[str, object]) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    tmp.replace(path)


# ── The parent: stamps, groups, the transcript in order ────────────────────


def run_gate(stages: Sequence[Stage], script: Path, full: bool = False, ci: bool = False) -> bool:
    """Run every stage, concurrently by group; True when none failed.

    full reads no stamp; ci (the CI variable is set) neither reads nor writes one.
    """
    start = time.monotonic()
    total = len(stages)
    results: dict[int, Result] = {}

    off = stamps.enabled(full, ci)
    tree = stamps.Tree() if off is None else None
    keys: dict[int, str] = {}
    if tree is not None:
        for index, stage in enumerate(stages):
            if stage.inputs is None:
                continue
            keys[index] = stamps.key(tree, stage.label, stage.identity, stage.inputs, _tools(stage))
            if stamps.passed_before(keys[index]):
                results[index] = Result("unchanged")

    groups: dict[str, list[int]] = {}
    for index, stage in enumerate(stages):
        if index not in results:
            groups.setdefault(stage.group, []).append(index)
    unchanged = len(results)
    print(
        f"{total} stages, {len(groups)} group(s) at once: {', '.join(groups) or 'none'}"
        + (f"; {unchanged} unchanged since they passed" if unchanged else "")
        + (f" (stamps off: {off})" if off and off != "not a git work tree" else "")
    )

    with tempfile.TemporaryDirectory(prefix="gate-") as tmp:
        outdir = Path(tmp)
        procs: dict[str, subprocess.Popen[bytes]] = {}
        try:
            for name, indices in groups.items():
                spec = outdir / f"group-{name}.json"
                labels = [stages[i].label for i in indices]
                spec.write_text(
                    json.dumps({"outdir": tmp, "indices": indices, "labels": labels}),
                    encoding="utf-8",
                )
                log = (outdir / f"group-{name}.log").open("wb")
                procs[name] = subprocess.Popen(
                    [sys.executable, str(script), "--worker", str(spec)],
                    cwd=PROJECT_ROOT,
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                )
                log.close()
            for index in range(total):
                if index not in results:
                    results[index] = _wait_for(index, stages[index], outdir, procs)
                _print_stage(index + 1, total, stages[index], results[index])
        finally:
            for proc in procs.values():
                if proc.poll() is None:
                    proc.kill()
                proc.wait()

    if tree is not None:
        tree.refresh()
        for index, stage_key in keys.items():
            stage = stages[index]
            if results[index].status != "pass":
                continue
            # Recomputed: a file edited while the stage ran leaves no stamp.
            if (
                stamps.key(tree, stage.label, stage.identity, stage.inputs or (), _tools(stage))
                == stage_key
            ):
                stamps.record(stage_key)
        stamps.prune()

    _print_summary(stages, results, time.monotonic() - start)
    return not any(result.status == "fail" for result in results.values())


def _tools(stage: Stage) -> tuple[str, ...]:
    command = stage.command
    return (*stage.tools, *(command[:1] if command else ()))


def _wait_for(
    index: int, stage: Stage, outdir: Path, procs: dict[str, subprocess.Popen[bytes]]
) -> Result:
    """Wait until the stage's result is written, or its worker has died without it."""
    done = outdir / f"{index}.json"
    proc = procs[stage.group]
    while not done.exists():
        if proc.poll() is not None and not done.exists():
            log = (outdir / f"group-{stage.group}.log").read_text(errors="replace")
            partial = outdir / f"{index}.out"
            output = partial.read_text(errors="replace") if partial.exists() else ""
            return Result(
                "fail",
                0.0,
                output + log,
                f"the {stage.group} worker died (exit {proc.returncode})",
            )
        time.sleep(POLL_SECONDS)
    data = json.loads(done.read_text(encoding="utf-8"))
    output = (outdir / f"{index}.out").read_text(errors="replace")
    return Result(data["status"], data["elapsed"], output, data["detail"])


def _print_stage(num: int, total: int, stage: Stage, result: Result) -> None:
    print(f"\n{Colors.HEADER}{Colors.BOLD}")
    print(f"{'═' * 60}")
    print(f"  [{num}/{total}]  {stage.label}")
    print(f"{'═' * 60}{Colors.ENDC}")
    if result.status == "unchanged":
        print("  ⏭️  unchanged since it last passed -- not run (just check --full runs it)")
        return
    if result.output:
        print(result.output, end="" if result.output.endswith("\n") else "\n")
    took = fmt_duration(result.elapsed)
    if result.status == "pass":
        note = f" ({result.detail})" if result.detail else ""
        print(f"{Colors.OKGREEN}✅ {stage.label}{note} — {took}{Colors.ENDC}")
    else:
        print(f"{Colors.FAIL}❌ {stage.label} FAILED ({result.detail}) — {took}{Colors.ENDC}")
    sys.stdout.flush()


def _print_summary(stages: Sequence[Stage], results: dict[int, Result], wall: float) -> None:
    bar_width = 20
    print(f"\n\n{Colors.BOLD}")
    print(f"{'═' * 60}")
    print("  FULL PIPELINE SUMMARY")
    print(f"{'═' * 60}{Colors.ENDC}")

    ran = [results[i].elapsed for i in range(len(stages)) if results[i].status != "unchanged"]
    longest = max(ran, default=1.0) or 1.0
    pad = max((len(stage.label) for stage in stages), default=10) + 12
    for index, stage in enumerate(stages):
        result = results[index]
        if result.status == "unchanged":
            print(f"  {Colors.OKCYAN}⏭️  SAME{Colors.ENDC}  {stage.label:<{pad}}  {'·' * bar_width}")
            continue
        filled = int(min(result.elapsed / longest, 1.0) * bar_width)
        bar = "█" * filled + "░" * (bar_width - filled)
        color = Colors.OKGREEN if result.status == "pass" else Colors.FAIL
        icon = "✅ PASS" if result.status == "pass" else "❌ FAIL"
        print(
            f"  {color}{icon}{Colors.ENDC}  {stage.label:<{pad}}  {color}{bar}{Colors.ENDC}"
            f"  {fmt_duration(result.elapsed)}"
        )

    print(
        f"\n  {'TOTAL (wall)':<{pad + 10}}{'─' * bar_width}  {Colors.BOLD}{fmt_duration(wall)}{Colors.ENDC}"
    )
    failed = [stage.label for i, stage in enumerate(stages) if results[i].status == "fail"]
    same = sum(1 for result in results.values() if result.status == "unchanged")
    if failed:
        print(f"\n  {Colors.FAIL}{Colors.BOLD}❌ {len(failed)} stage(s) failed!{Colors.ENDC}")
        print(f"  {Colors.FAIL}failed: {', '.join(failed)}{Colors.ENDC}\n")
    else:
        note = f" ({same} unchanged, not run)" if same else ""
        print(
            f"\n  {Colors.OKGREEN}{Colors.BOLD}✅ All {len(stages)} stages passed!{Colors.ENDC}{note}\n"
        )

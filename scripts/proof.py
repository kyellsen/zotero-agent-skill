"""The local proof: the workstation runs the pipeline, GitHub checks what has none.

Called by: just push (``push [git push arguments]``) and the CI workflow's
fast job: ``base`` names the commit the change is measured from, ``plan``
decides whether the full job runs.

**A change is measured from the newest proved commit**, on the workstation and
on GitHub alike, never simply from the commit before the push. That commit may
be unproved: its run was red, or a newer push cancelled it. Measured from
there, a push that changes only Markdown selects no tier and turns the branch
green over code no run tested. A commit is proved when it is the head of the
workflow's newest green push run on the branch, or when it is the commit the
push starts from and carries the mark below. Where neither is found, nothing
is narrowed and every tier runs.

``push`` refuses a working tree with anything uncommitted or untracked, runs
``just ci`` on HEAD -- the tiers the change since the proved commit selects,
with TIERS_BASE set as scripts/tiers.py reads it --, checks that HEAD and the
tree did not move meanwhile, pushes, and marks the commit: a commit status on
GitHub, context ``local-ci``, state ``success``. Only an account with write
access creates one, the workflow's own token cannot (its permissions grant no
``statuses: write``), and the reading side takes only a status a person made.
A bare ``git push`` still runs the pre-push hook and leaves no mark. The mark
needs no workflow: a project without one (``include_github_actions: false``)
gets it the same way, as the one proof on GitHub that its pipeline ran.

``base`` runs on GitHub before the fast job's tiers and prints ``base=<commit>``
for $GITHUB_OUTPUT: the pull request's base, the proved commit of a push,
nothing for a release tag or a manual run.

``plan`` runs on GitHub after the fast job's tiers and prints ``full=true``
or ``full=false`` for $GITHUB_OUTPUT. A release tag and a manual run always run
the full job; otherwise it is skipped when no tier is left for it, or when the
commit carries the mark. Any doubt -- no token, an API error, a status in
another state -- runs it.

A tier ``[tool.tiers] workstation`` names is never the full job's: no runner
has what it needs. The mark alone proves it, so where the change needs such a
tier and the commit carries no mark, ``plan`` fails, in seconds and with what
to do, instead of leaving the commit green without it.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import tiers

from common import PROJECT_ROOT

CONTEXT = "local-ci"
# The workflow whose green runs prove a commit: the file the template renders.
WORKFLOW = "ci.yml"
BREW_BIN = "/home/linuxbrew/.linuxbrew/bin"
GITHUB_REMOTE = re.compile(r"github\.com[:/](?P<repo>[\w.-]+/[\w.-]+?)(?:\.git)?/?$")


def git(*args: str) -> str:
    """A git command's output in the project, stripped; '' when it fails."""
    result = subprocess.run(
        ["git", *args], cwd=PROJECT_ROOT, capture_output=True, text=True, check=False
    )
    return result.stdout.strip() if result.returncode == 0 else ""


def say(*parts: object) -> None:
    """Print now, so the line comes before the output of what runs next."""
    print(*parts, flush=True)


def dirty() -> list[str]:
    return git("status", "--porcelain", "--untracked-files=all").splitlines()


def github_repo(remote: str) -> str | None:
    """owner/name of the remote, when it is on GitHub."""
    found = GITHUB_REMOTE.search(git("remote", "get-url", remote))
    return found.group("repo") if found else None


def push(args: list[str]) -> int:
    if dirty():
        say("❌ just push proves a commit, and the working tree is not one:")
        say("\n".join(f"   {line}" for line in dirty()))
        say("   Commit or stash it first; a bare `git push` runs the pre-push hook instead.")
        return 1
    head = git("rev-parse", "HEAD")
    base, why = local_base()
    env = dict(os.environ)  # noqa: TID251 -- the pipeline's environment, set up here
    env.pop("TIERS_BASE", None)
    if base:
        env["TIERS_BASE"] = base
    say(
        f"→ just ci on {head[:12]}, "
        + (f"tiers for the change since {base[:12]}" if base else "every tier")
        + (f" -- {why}" if why else "")
    )
    start = time.monotonic()
    if subprocess.run(["just", "ci"], cwd=PROJECT_ROOT, env=env, check=False).returncode:
        say("❌ just ci is red -- nothing pushed")
        return 1
    elapsed = time.monotonic() - start
    if git("rev-parse", "HEAD") != head or dirty():
        say("❌ HEAD or the working tree moved while just ci ran -- nothing pushed")
        return 1
    # The pre-push hook would run the gate and the tests a second time on the
    # commit just proved; it stands aside for exactly this one.
    env["CI_PROVEN"] = head
    if subprocess.run(["git", "push", *args], cwd=PROJECT_ROOT, env=env, check=False).returncode:
        say("❌ git push failed -- no mark")
        return 1
    return mark(head, elapsed, args)


def gh_path() -> str | None:
    return shutil.which("gh") or shutil.which("gh", path=BREW_BIN)


def local_base() -> tuple[str, str]:
    """The commit `just push` measures the change from, and why."""
    upstream = git("rev-parse", "--verify", "--quiet", "@{upstream}")
    if not upstream:
        return "", "the branch has no upstream"
    remote, _, branch = git("rev-parse", "--abbrev-ref", "@{upstream}").partition("/")
    repo = github_repo(remote)
    if repo is None:
        # No proof is kept there, so the upstream is all there is to go by.
        return upstream, f"the upstream; {remote} is not on GitHub"
    gh = gh_path()
    token = ""
    if gh:
        result = subprocess.run([gh, "auth", "token"], capture_output=True, text=True, check=False)
        token = result.stdout.strip() if result.returncode == 0 else ""
    return proved(upstream, branch, repo, token)


def mark(head: str, elapsed: float, args: list[str]) -> int:
    """Set the local-ci status on the pushed commit."""
    remote = (
        next((a for a in args if not a.startswith("-")), "")
        or git("config", f"branch.{git('branch', '--show-current')}.remote")
        or "origin"
    )
    repo = github_repo(remote)
    if repo is None:
        say(f"✅ pushed; {remote} is not on GitHub, so there is nothing to mark")
        return 0
    gh = gh_path()
    if gh is None:
        say("❌ pushed, but gh is not installed -- no mark, and GitHub runs the full job")
        return 1
    minutes, seconds = divmod(round(elapsed), 60)
    description = f"just ci green locally in {minutes:02d}:{seconds:02d}"
    result = subprocess.run(
        [
            gh,
            "api",
            "--method",
            "POST",
            f"repos/{repo}/statuses/{head}",
            "-f",
            "state=success",
            "-f",
            f"context={CONTEXT}",
            "-f",
            f"description={description}",
        ],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode:
        say(f"❌ pushed, but the mark failed ({result.stderr.strip()}) -- GitHub runs the full job")
        return 1
    say(f"✅ pushed and marked {head[:12]} {CONTEXT}: {description}")
    return 0


def get(path: str, token: str) -> tuple[object, str]:
    """What GitHub's API answers to a GET, or None and the error."""
    request = urllib.request.Request(
        f"https://api.github.com/{path}",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return json.load(response), ""
    except (urllib.error.URLError, TimeoutError, ValueError) as error:
        return None, str(error)


def marked(repo: str, sha: str, token: str) -> tuple[bool, str]:
    """Whether the newest local-ci status on sha is a success a person set."""
    statuses, error = get(f"repos/{repo}/commits/{sha}/statuses?per_page=100", token)
    if error:
        return False, f"the statuses could not be read ({error})"
    return judge(statuses, sha)


def judge(statuses: object, sha: str) -> tuple[bool, str]:
    """The newest local-ci entry decides (GitHub lists the newest first)."""
    if not isinstance(statuses, list):
        return False, "the statuses API answered with something else than a list"
    for entry in statuses:
        if not isinstance(entry, dict) or entry.get("context") != CONTEXT:
            continue
        creator = entry.get("creator") or {}
        if entry.get("state") != "success":
            return False, f"the newest {CONTEXT} status on {sha[:12]} is {entry.get('state')}"
        if not isinstance(creator, dict) or creator.get("type") != "User":
            return False, f"the {CONTEXT} status on {sha[:12]} was not set by a person"
        return True, f"{sha[:12]} is marked: {entry.get('description', '')}"
    return False, f"{sha[:12]} carries no {CONTEXT} mark"


def green_head(runs: object) -> str:
    """The head commit of the first run in a workflow-runs answer, or ''."""
    listed = runs.get("workflow_runs") if isinstance(runs, dict) else None
    first = listed[0] if isinstance(listed, list) and listed else None
    sha = first.get("head_sha") if isinstance(first, dict) else None
    return sha if isinstance(sha, str) else ""


def proved(tip: str, branch: str, repo: str, token: str) -> tuple[str, str]:
    """The newest proved commit to measure a change from, and why; '' when none.

    tip is the commit the push starts from. It counts when it is the head of
    the workflow's newest green push run on branch, or carries the mark; else
    that run's head counts, when HEAD descends from it. A red or cancelled run
    proves nothing, whatever came after it.
    """
    if not (branch and repo and token):
        return "", "no branch, repository or token to look a proved commit up with"
    query = urllib.parse.urlencode(
        {"branch": branch, "event": "push", "status": "success", "per_page": 1}
    )
    runs, error = get(f"repos/{repo}/actions/workflows/{WORKFLOW}/runs?{query}", token)
    green = green_head(runs)
    if green and green == tip:
        return tip, f"the newest green run on {branch}"
    if tip.strip("0") and marked(repo, tip, token)[0]:
        return tip, f"it carries the {CONTEXT} mark"
    if green and git("merge-base", green, "HEAD") == green:
        return green, f"the newest green run on {branch}; nothing proves {tip[:12]}"
    if error:
        return "", f"the runs could not be read ({error})"
    return "", f"no proved commit on {branch} that HEAD descends from"


def base() -> int:
    """Print base=<commit> for the workflow; the reason goes to the log."""
    environ = os.environ  # noqa: TID251 -- the workflow hands its context in here
    event, ref = environ.get("EVENT", ""), environ.get("GITHUB_REF", "")
    if event == "pull_request":
        commit, why = environ.get("PR_BASE", ""), "the pull request's base"
    elif event == "push" and not ref.startswith("refs/tags/"):
        commit, why = proved(
            environ.get("BEFORE", ""),
            environ.get("GITHUB_REF_NAME", ""),
            environ.get("GITHUB_REPOSITORY", ""),
            environ.get("GH_TOKEN", ""),
        )
    else:
        commit, why = "", "a release tag or a manual run narrows nothing"
    print(f"→ base: {commit[:12] or 'none, every tier runs'} -- {why}", file=sys.stderr)
    print(f"base={commit}")
    return 0


def plan() -> int:
    """Print full=true|false for the workflow; the reason goes to the log."""
    environ = os.environ  # noqa: TID251 -- the workflow hands its context in here
    event, ref = environ.get("EVENT", ""), environ.get("GITHUB_REF", "")
    token, repo, sha = (environ.get(k, "") for k in ("GH_TOKEN", "GITHUB_REPOSITORY", "SHA"))
    everything = event == "workflow_dispatch" or ref.startswith("refs/tags/")
    rest, workstation = tiers.rest_tiers(), tiers.workstation_tiers()
    if not everything:
        rest = tiers.select(rest) if rest else rest
        workstation = tiers.select(workstation) if workstation else workstation
    proven, mark = False, "no token, repository or commit to look the mark up with"
    if (rest or workstation) and token and repo and sha:
        proven, mark = marked(repo, sha, token)
    if workstation and not proven:
        names = ", ".join(workstation)
        print(
            f"❌ {names}: a workstation tier ([tool.tiers] workstation) that this change "
            f"needs, and nothing proves it -- {mark}.\n"
            "   No runner can run it. Run `just push` on this commit: it runs every tier\n"
            "   the change needs and marks the commit. Then re-run this job.",
            file=sys.stderr,
        )
        print("full=false")
        return 1
    if not rest:
        run, why = False, "no tier is left for the full job"
    elif everything:
        run, why = True, "a release tag or a manual run checks everything"
    else:
        run, why = not proven, f"{mark}; tiers left: {', '.join(rest)}"
    print(f"→ full job: {'runs' if run else 'skipped'} -- {why}", file=sys.stderr)
    print(f"full={'true' if run else 'false'}")
    return 0


def main() -> int:
    args = sys.argv[1:]
    if args[:1] == ["push"]:
        return push(args[1:])
    if args == ["base"]:
        return base()
    if args == ["plan"]:
        return plan()
    print("usage: proof.py push [git push arguments] | proof.py base | proof.py plan")
    return 2


if __name__ == "__main__":
    sys.exit(main())

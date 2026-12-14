"""The local proof: the workstation runs the pipeline, GitHub checks what has none.

Called by: just push (``push [git push arguments]``) and the CI workflow's
fast job (``plan``), which decides whether the full job runs.

``push`` refuses a working tree with anything uncommitted or untracked, runs
``just ci`` on HEAD -- the tiers the change since the upstream selects, with
TIERS_BASE set as scripts/tiers.py reads it --, checks that HEAD and the tree
did not move meanwhile, pushes, and marks the commit: a commit status on
GitHub, context ``local-ci``, state ``success``. Only an account with write
access creates one, the workflow's own token cannot (its permissions grant no
``statuses: write``), and the reading side takes only a status a person made.
A bare ``git push`` still runs the pre-push hook and leaves no mark. The mark
needs no workflow: a project without one (``include_github_actions: false``)
gets it the same way, as the one proof on GitHub that its pipeline ran.

``plan`` runs on GitHub after the fast job's tiers and prints ``full=true``
or ``full=false`` for $GITHUB_OUTPUT. A release tag and a manual run always run
the full job; otherwise it is skipped when no tier is left for it, or when the
commit carries the mark. Any doubt -- no token, an API error, a status in
another state -- runs it.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request

import tiers

from common import PROJECT_ROOT

CONTEXT = "local-ci"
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
    base = git("rev-parse", "--verify", "--quiet", "@{upstream}")
    env = dict(os.environ)  # noqa: TID251 -- the pipeline's environment, set up here
    env.pop("TIERS_BASE", None)
    if base:
        env["TIERS_BASE"] = base
    say(f"→ just ci on {head[:12]}" + (f", tiers for the change since {base[:12]}" if base else ""))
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
    gh = shutil.which("gh") or shutil.which("gh", path=BREW_BIN)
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


def marked(repo: str, sha: str, token: str) -> tuple[bool, str]:
    """Whether the newest local-ci status on sha is a success a person set."""
    request = urllib.request.Request(
        f"https://api.github.com/repos/{repo}/commits/{sha}/statuses?per_page=100",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            statuses = json.load(response)
    except (urllib.error.URLError, TimeoutError, ValueError) as error:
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


def plan() -> int:
    """Print full=true|false for the workflow; the reason goes to the log."""
    environ = os.environ  # noqa: TID251 -- the workflow hands its context in here
    event, ref = environ.get("EVENT", ""), environ.get("GITHUB_REF", "")
    if event == "workflow_dispatch" or ref.startswith("refs/tags/"):
        run, why = True, "a release tag or a manual run checks everything"
    else:
        rest = tiers.select(tiers.rest_tiers())
        if not rest:
            run, why = False, "no tier is left for the full job"
        else:
            token, repo, sha = (
                environ.get(k, "") for k in ("GH_TOKEN", "GITHUB_REPOSITORY", "SHA")
            )
            if not (token and repo and sha):
                run, why = True, "no token, repository or commit to look the mark up with"
            else:
                proven, why = marked(repo, sha, token)
                run = not proven
                why += f"; tiers left: {', '.join(rest)}"
    print(f"→ full job: {'runs' if run else 'skipped'} -- {why}", file=sys.stderr)
    print(f"full={'true' if run else 'false'}")
    return 0


def main() -> int:
    args = sys.argv[1:]
    if args[:1] == ["push"]:
        return push(args[1:])
    if args == ["plan"]:
        return plan()
    print("usage: proof.py push [git push arguments] | proof.py plan")
    return 2


if __name__ == "__main__":
    sys.exit(main())

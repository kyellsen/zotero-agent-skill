"""The command line: ``zotero-agent`` and the MCP launcher ``zotero-mcp``.

Reading and single writes are pyzotero's: its MCP server for agents, its
``pyzotero`` command for scripts. The commands here cover the rest: start
Zotero, grant write access, and run bulk changes.
"""

from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import asdict
from importlib.metadata import version
from pathlib import Path
from typing import Any

import click

from zotero_agent import app, bulk, client, config, keys, relay

APP_NAME = "zotero-agent-skill"
MCP_WAIT_FLAG = "--zotero-wait"
# The MCP server starts Zotero at the first tool call (relay.py has why) and
# waits this long for its API; the call then goes ahead either way and fails
# with a clear message if Zotero is still not up. A harness waits far longer
# for a tool call than for a server to start.
MCP_WAIT_S = 45.0

START_MESSAGES = {
    app.Start.UP: "Zotero's local API is up.",
    app.Start.STARTED: "Zotero was started; its local API is up.",
    app.Start.API_OFF: app.API_OFF_HINT,
    app.Start.NO_LAUNCHER: (
        "Zotero is not running and cannot be started here: no launcher, or no graphical session."
    ),
    app.Start.TIMEOUT: "Zotero was started, but its local API did not answer in time.",
    app.Start.FAILED: "Zotero is not running, and starting it failed.",
}


def _emit(data: Any) -> None:
    click.echo(json.dumps(data, indent=2, ensure_ascii=False))


def _start(wait_s: float) -> app.Start:
    outcome = app.ensure_running(has_display=config.has_display(), wait_s=wait_s)
    click.echo(START_MESSAGES[outcome], err=True)
    return outcome


def _require_zotero() -> None:
    if not _start(45.0).ok:
        raise SystemExit(1)


@click.group()
@click.version_option(version("zotero-agent-skill"))
def main() -> None:
    """Zotero for agents: start it, grant write access, run bulk changes."""


@main.command()
def status() -> None:
    """Report whether Zotero is reachable and whether writing is authorised."""
    up = app.api_up()
    _emit(
        {
            "local_api": up,
            "zotero_running": up or app.app_up(),
            "write_key": config.local_key() is not None,
            "key_file": str(config.key_file()),
            "pyzotero": version("pyzotero"),
        }
    )


@main.command()
@click.option("--wait", default=45.0, show_default=True, help="Seconds to wait for the API.")
def start(wait: float) -> None:
    """Start Zotero if it is closed and wait for its local API."""
    if not _start(wait).ok:
        raise SystemExit(1)


@main.command()
def authorize() -> None:
    """Ask Zotero for a local API key: choose 'Always Allow' in its dialog."""
    _require_zotero()
    pyzotero = Path(sys.executable).with_name("pyzotero")
    raise SystemExit(
        subprocess.run([str(pyzotero), "authorize", "--app-name", APP_NAME], check=False).returncode
    )


@main.group(name="bulk")
def bulk_group() -> None:
    """Change many fields at once from a bulk file."""


def _report(report: bulk.Report) -> None:
    _emit({"counts": report.counts(), "steps": [step.as_dict() for step in report.steps]})


@bulk_group.command(name="plan")
@click.argument("file", type=click.Path(exists=True, dir_okay=False, path_type=Path))
def bulk_plan(file: Path) -> None:
    """Compare a bulk file with the library. Writes nothing."""
    _require_zotero()
    report = bulk.plan(client.reader(), bulk.load(file))
    _report(report)
    if not report.clean:
        raise SystemExit(2)


@bulk_group.command(name="apply")
@click.argument("file", type=click.Path(exists=True, dir_okay=False, path_type=Path))
def bulk_apply(file: Path) -> None:
    """Write a bulk file's changes. Stale changes are skipped and reported."""
    _require_zotero()
    report = bulk.apply(client.writer(config.local_key()), bulk.load(file))
    _report(report)
    if not report.clean:
        raise SystemExit(2)


@main.group(name="keys")
def keys_group() -> None:
    """Citation keys."""


@keys_group.command(name="regenerate")
@click.argument("item_keys", nargs=-1, required=True)
@click.option("--wait", default=30.0, show_default=True, help="Seconds to wait for new keys.")
def keys_regenerate(item_keys: tuple[str, ...], wait: float) -> None:
    """Have Better BibTeX generate the citation keys of ITEM_KEYS afresh."""
    _require_zotero()
    result = keys.regenerate(client.writer(config.local_key()), item_keys, wait_s=wait)
    _emit([asdict(entry) for entry in result])
    if any(entry.restored for entry in result):
        raise SystemExit(2)


def mcp_main() -> None:
    """Run pyzotero's MCP server; start Zotero at the first tool call.

    Every argument goes to ``pyzotero-mcp`` except ``--zotero-wait SECONDS``,
    which sets how long that first call waits for Zotero.
    """
    args = sys.argv[1:]
    wait_s = MCP_WAIT_S
    if MCP_WAIT_FLAG in args:
        at = args.index(MCP_WAIT_FLAG)
        wait_s = float(args[at + 1])
        del args[at : at + 2]

    def before_call() -> bool:
        # stdout belongs to the MCP protocol: every word of ours goes to stderr.
        outcome = app.ensure_running(has_display=config.has_display(), wait_s=wait_s)
        print(START_MESSAGES[outcome], file=sys.stderr, flush=True)
        return outcome.ok

    relay.hook_stdin(before_call)
    from pyzotero.mcp_server import main as serve

    sys.argv = [sys.argv[0], *args]
    serve()

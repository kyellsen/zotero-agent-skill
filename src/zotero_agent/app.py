"""The Zotero desktop app as a process: is its local API up, and how to start it.

Everything else in this package talks to Zotero's local API on port 23119,
which exists only while the app runs. Zotero documents no headless mode, so
"start it" means the desktop app, detached, in the user's graphical session.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import time
import urllib.request
from collections.abc import Callable
from enum import StrEnum
from pathlib import Path

API_ROOT = "http://127.0.0.1:23119"
FLATPAK_APP_ID = "org.zotero.Zotero"
POLL_S = 0.5


class Start(StrEnum):
    """How :func:`ensure_running` ended."""

    UP = "up"  # the API answered already
    STARTED = "started"  # Zotero was started and its API answers now
    API_OFF = "api-off"  # Zotero runs, its local API is switched off
    NO_LAUNCHER = "no-launcher"  # no way to start Zotero here
    TIMEOUT = "timeout"  # started, but the API did not answer in time
    FAILED = "failed"  # the launcher could not be executed

    @property
    def ok(self) -> bool:
        """True if the local API is reachable."""
        return self in (Start.UP, Start.STARTED)


API_OFF_HINT = (
    "Zotero runs, but its local API is off. Enable it in Zotero: Settings → "
    "Advanced → 'Allow other applications on this computer to communicate "
    "with Zotero'."
)


def _answers(path: str, timeout: float) -> bool:
    try:
        with urllib.request.urlopen(f"{API_ROOT}{path}", timeout=timeout) as response:
            return bool(response.status == 200)
    except OSError:
        return False


def api_up(timeout: float = 1.0) -> bool:
    """Return True if Zotero's local API answers."""
    return _answers("/api/", timeout)


def app_up(timeout: float = 1.0) -> bool:
    """Return True if the Zotero app answers at all.

    The connector endpoint answers even when the local API is switched off,
    which tells "Zotero is closed" apart from "local API disabled".
    """
    return _answers("/connector/ping", timeout)


def launch_command(*, has_display: bool) -> list[str] | None:
    """Find the command that starts the Zotero desktop app on this machine.

    Args:
        has_display: Whether a graphical session exists. Without one (over
            SSH, say) a desktop app cannot start on Linux.

    Returns:
        The argv to start Zotero, or None if there is no launcher or no
        graphical session.
    """
    if sys.platform.startswith("linux") and not has_display:
        return None
    for name in ("zotero", FLATPAK_APP_ID):
        path = shutil.which(name)
        if path:
            return [path]
    flatpak = shutil.which("flatpak")
    if flatpak:
        installed = subprocess.run(
            [flatpak, "info", FLATPAK_APP_ID],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        if installed.returncode == 0:
            return [flatpak, "run", FLATPAK_APP_ID]
    if sys.platform == "darwin" and Path("/Applications/Zotero.app").exists():
        return ["open", "-a", "Zotero"]
    return None


def _spawn_detached(command: list[str]) -> None:
    subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def ensure_running(
    *,
    has_display: bool,
    wait_s: float = 45.0,
    probe_api: Callable[[], bool] = api_up,
    probe_app: Callable[[], bool] = app_up,
    find_launcher: Callable[..., list[str] | None] = launch_command,
    spawn: Callable[[list[str]], None] = _spawn_detached,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> Start:
    """Start Zotero if it is closed and wait until its local API answers.

    Zotero is started detached, so it keeps running after the caller exits.

    Args:
        has_display: Whether a graphical session exists.
        wait_s: Seconds to wait for the API after starting Zotero. Zero starts
            Zotero and returns at once.
        probe_api: Reports whether the local API answers.
        probe_app: Reports whether the app answers at all.
        find_launcher: Returns the argv that starts Zotero, or None.
        spawn: Starts the argv detached.
        sleep: Waits between probes.
        clock: A monotonic clock in seconds.

    Returns:
        The outcome; ``.ok`` says whether the API is reachable.
    """
    if probe_api():
        return Start.UP
    if probe_app():
        return Start.API_OFF
    command = find_launcher(has_display=has_display)
    if not command:
        return Start.NO_LAUNCHER
    try:
        spawn(command)
    except OSError:
        return Start.FAILED
    deadline = clock() + wait_s
    while clock() < deadline:
        sleep(POLL_S)
        if probe_api():
            return Start.STARTED
    return Start.API_OFF if probe_app() else Start.TIMEOUT

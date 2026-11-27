#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Zotero write session — the Web API key, held in RAM for a few hours.

The key that may change the library is never written to disk. `login` asks
for it at the terminal and keeps it in `$XDG_RUNTIME_DIR/zotero_agent_skill/`
(tmpfs, mode 0600); a user timer deletes it after the given hours, also
after a suspend, and a reboot or logout empties the tmpfs before that.
Zotero has no session token, so what is kept is the key itself.

Usage:
    uv run zotero_session.py login [--hours N]
    uv run zotero_session.py logout
    uv run zotero_session.py status
"""

import argparse
import getpass
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

SESSION_NAME = "zotero_agent_skill"
TIMER_UNIT = "zotero-agent-skill-logout"
KEY_CHECK_URL = "https://api.zotero.org/keys/current"
LOCAL_API_URL = "http://localhost:23119/api/users/0/items?limit=1"
DEFAULT_HOURS = 3
MAX_HOURS = 8


class SessionError(Exception):
    """A missing session or an unreachable Zotero, with the message to show."""


def session_dir() -> Path:
    """Returns the RAM directory of the session (it may not exist)."""
    runtime = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    return Path(runtime) / SESSION_NAME


def login_command() -> str:
    """Returns the login command as the user can paste it, from any directory."""
    script = Path(__file__).resolve()
    # The link every agent harness reaches the skill through, when it is ours.
    linked = Path.home() / ".claude/skills/zotero_local_write/scripts" / script.name
    if linked.exists() and linked.resolve() == script:
        return f"uv run ~/{linked.relative_to(Path.home())} login"
    try:
        shown = "~/" + str(script.relative_to(Path.home().resolve()))
    except ValueError:
        shown = str(script)
    return f"uv run {shown} login"


def read_api_key() -> str:
    """Reads the API key of the running session.

    Raises:
        SessionError: If no session is active.
    """
    key_file = session_dir() / "api_key"
    try:
        key = key_file.read_text().strip()
    except FileNotFoundError:
        key = ""
    if not key:
        raise SessionError(
            "No Zotero write session: the API key is not in RAM (never "
            "logged in, expired, or the machine was restarted).\n"
            "Ask the user to run this in a terminal and paste the key from "
            f"Bitwarden:\n    {login_command()}"
        )
    return key


def read_library_id(url: str = LOCAL_API_URL) -> str:
    """Reads the user's library ID from the local API of the running Zotero.

    Raises:
        SessionError: If Zotero does not answer or the library has no item.
    """
    try:
        with urllib.request.urlopen(url, timeout=5) as response:
            items = json.load(response)
    except urllib.error.HTTPError as e:
        raise SessionError(
            f"Zotero's local API answered {e.code} at {url}. Enable it in "
            "Zotero: Settings → Advanced → 'Allow other applications on this "
            "computer to communicate with Zotero'."
        ) from e
    except (OSError, ValueError) as e:
        raise SessionError(
            "Zotero is not running: its local API at localhost:23119 did not "
            f"answer ({e}). Start Zotero and try again — the library ID is "
            "read from it."
        ) from e
    try:
        return str(items[0]["library"]["id"])
    except (IndexError, KeyError, TypeError) as e:
        raise SessionError(
            "Zotero's local API returned no item to read the library ID "
            "from (is the library empty?)."
        ) from e


def _check_key(key: str) -> tuple[bool, str]:
    """Asks zotero.org what the key may do. Returns (accept, message)."""
    request = urllib.request.Request(
        KEY_CHECK_URL, headers={"Zotero-API-Key": key}
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            info = json.load(response)
    except urllib.error.HTTPError as e:
        if e.code in (401, 403, 404):
            return False, "zotero.org does not know this key"
        return True, f"not verified (zotero.org answered {e.code})"
    except (OSError, ValueError) as e:
        return True, f"not verified (zotero.org not reachable: {e})"
    user = info.get("access", {}).get("user", {})
    if not user.get("write"):
        return False, "this key has no write access to the personal library"
    return True, f"verified, write access, userID {info.get('userID')}"


def _stop_timer() -> None:
    for action, unit in (
        ("stop", f"{TIMER_UNIT}.timer"),
        ("reset-failed", f"{TIMER_UNIT}.service"),
    ):
        subprocess.run(
            ["systemctl", "--user", action, unit],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )


def cmd_login(hours: int) -> int:
    """Asks for the key at the terminal and keeps it in RAM for `hours`."""
    if not 1 <= hours <= MAX_HOURS:
        print(f"❌ hours must be 1–{MAX_HOURS}", file=sys.stderr)
        return 1
    if not sys.stdin.isatty():
        print(
            "❌ login asks for the key at a terminal; this shell has none.\n"
            f"   Run it yourself in a terminal: {login_command()}",
            file=sys.stderr,
        )
        return 1
    key = getpass.getpass('Zotero API key (Bitwarden "Zotero API key"): ')
    key = key.strip()
    if not key or any(c.isspace() for c in key):
        print("❌ nothing usable entered", file=sys.stderr)
        return 1
    accepted, verdict = _check_key(key)
    if not accepted:
        print(f"❌ {verdict} — nothing stored", file=sys.stderr)
        return 1

    directory = session_dir()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory.chmod(0o700)
    key_file = directory / "api_key"
    expires_file = directory / "expires"
    # A wall-clock timer, not a monotonic one: it fires on resume when the
    # time passed during suspend. A reboot empties the tmpfs anyway.
    expires = (datetime.now() + timedelta(hours=hours)).strftime(
        "%Y-%m-%d %H:%M:%S"
    )
    _stop_timer()
    fd = os.open(key_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(key)
    key_file.chmod(0o600)
    expires_file.write_text(expires + "\n")
    timer = subprocess.run(
        [
            "systemd-run", "--user", "--quiet", f"--unit={TIMER_UNIT}",
            f"--on-calendar={expires}", "--timer-property=AccuracySec=1s",
            "rm", "-f", str(key_file), str(expires_file),
        ],
        check=False,
    )  # fmt: skip
    if timer.returncode != 0:
        key_file.unlink(missing_ok=True)
        expires_file.unlink(missing_ok=True)
        print(
            "❌ could not set the timer that ends the session — nothing stored",
            file=sys.stderr,
        )
        return 1
    print(f"✅ key in RAM ({key_file}) until {expires} — {verdict}")
    print("   end it now: zotero_session.py logout")
    return 0


def cmd_logout() -> int:
    """Forgets the key now and cancels its timer."""
    directory = session_dir()
    (directory / "api_key").unlink(missing_ok=True)
    (directory / "expires").unlink(missing_ok=True)
    _stop_timer()
    print("✅ key removed from RAM")
    return 0


def cmd_status() -> int:
    """Says whether a session is active, without touching the key."""
    directory = session_dir()
    key_file = directory / "api_key"
    if not key_file.is_file() or key_file.stat().st_size == 0:
        print(f"no session — start one with: {login_command()}")
        return 1
    try:
        expires = (directory / "expires").read_text().strip()
    except FileNotFoundError:
        expires = "an unknown time"
    print(f"session active until {expires}")
    return 0


def main() -> None:
    """CLI entry point for the write session."""
    parser = argparse.ArgumentParser(
        description="Zotero write session — the API key in RAM, for hours."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    sp_login = subparsers.add_parser(
        "login", help="Ask for the key at the terminal and keep it in RAM."
    )
    sp_login.add_argument(
        "--hours",
        type=int,
        default=DEFAULT_HOURS,
        help=f"Lifetime in hours, 1–{MAX_HOURS} (default {DEFAULT_HOURS})",
    )
    subparsers.add_parser("logout", help="Forget the key now.")
    subparsers.add_parser("status", help="Say whether a session is active.")
    args = parser.parse_args()

    if args.command == "login":
        sys.exit(cmd_login(args.hours))
    elif args.command == "logout":
        sys.exit(cmd_logout())
    else:
        sys.exit(cmd_status())


if __name__ == "__main__":
    main()

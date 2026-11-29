"""What this package reads from the environment, read once at the entry point.

The local API key is pyzotero's: ``pyzotero authorize`` stores it, and this
module finds it the way pyzotero documents it, so the MCP server, the pyzotero
CLI and the bulk commands all write with the same authorisation.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

KEY_ENV = "PYZOTERO_LOCAL_API_KEY"
SERVER_ID_ENV = "PYZOTERO_LOCAL_SERVER_ID"


@dataclass(frozen=True)
class LocalKey:
    """A local API key and the database it belongs to."""

    key: str
    server_id: str | None


def has_display() -> bool:
    """Return True if a graphical session is available."""
    return bool(os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY"))


def key_file() -> Path:
    """Return the path where pyzotero stores the local API key."""
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "pyzotero" / "local-api-key.json"


def read_key_file(path: Path) -> LocalKey | None:
    """Read a local API key from pyzotero's key file.

    Args:
        path: The key file.

    Returns:
        The key, or None if the file is missing, unreadable or holds no key.
    """
    try:
        data = json.loads(path.read_text())
    except OSError, ValueError:
        return None
    if not isinstance(data, dict) or not data.get("key"):
        return None
    return LocalKey(key=str(data["key"]), server_id=data.get("server_id") or None)


def local_key() -> LocalKey | None:
    """Return the local API key: the environment first, then the key file."""
    key = os.environ.get(KEY_ENV)
    if key:
        return LocalKey(key=key, server_id=os.environ.get(SERVER_ID_ENV) or None)
    return read_key_file(key_file())

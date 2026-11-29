"""pyzotero clients for the local API: one that reads, one that may write."""

from __future__ import annotations

from pyzotero import Zotero

from zotero_agent.config import LocalKey

# The local API serves the logged-in user's library as user 0.
LOCAL_USER = "0"


class NoLocalKeyError(RuntimeError):
    """No local API key is stored, so nothing can be written."""

    def __init__(self) -> None:
        super().__init__(
            "No local API key. Run 'zotero-agent authorize' and choose "
            "'Always Allow' in Zotero's dialog."
        )


def reader() -> Zotero:
    """Return a client for local reads, which need no key."""
    return Zotero(library_id=LOCAL_USER, library_type="user", local=True)


def writer(key: LocalKey | None) -> Zotero:
    """Return a client that may write to the local library.

    Args:
        key: The stored local API key, or None.

    Raises:
        NoLocalKeyError: No key is stored.
    """
    if key is None:
        raise NoLocalKeyError
    return Zotero(
        library_id=LOCAL_USER,
        library_type="user",
        local=True,
        local_api_key=key.key,
        server_id=key.server_id,
    )

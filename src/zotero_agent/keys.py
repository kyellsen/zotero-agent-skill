"""Citation keys: have Better BibTeX generate them afresh.

Better BibTeX keeps a key in Zotero's Citation Key field and never changes it
on its own. It does fill an empty one. So "regenerate" is: clear the field,
wait for the new key. A library without Better BibTeX would be left without a
key, so the old key goes back if none appears.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from zotero_agent.bulk import Library

FIELD = "citationKey"


@dataclass(frozen=True)
class Regenerated:
    """One item's citation key before and after."""

    key: str
    old: str
    new: str
    restored: bool = False
    """True if no new key appeared in time and the old one was put back."""


def _citation_key(library: Library, key: str) -> tuple[str, int]:
    item: dict[str, Any] = library.item(key)
    return str(item["data"].get(FIELD) or ""), int(item["version"])


def regenerate(
    library: Library,
    keys: Iterable[str],
    *,
    wait_s: float = 30.0,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> list[Regenerated]:
    """Clear each item's citation key and wait for Better BibTeX to fill it.

    Args:
        library: A client that may write to the library.
        keys: The item keys.
        wait_s: Seconds to wait for all new keys.
        sleep: Waits between looks.
        clock: A monotonic clock in seconds.

    Returns:
        Old and new key per item, in the order given. Where no key appeared
        in time, the old key is restored and ``restored`` is true.
    """
    old: dict[str, str] = {}
    for key in keys:
        current, version = _citation_key(library, key)
        old[key] = current
        if current:
            library.update_item({"key": key, "version": version, FIELD: ""})
    new: dict[str, str] = {}
    deadline = clock() + wait_s
    while len(new) < len(old):
        for key in old:
            if key not in new:
                current, _ = _citation_key(library, key)
                if current:
                    new[key] = current
        if len(new) == len(old) or clock() >= deadline:
            break
        sleep(1.0)
    restored: set[str] = set()
    for key, previous in old.items():
        if key not in new:
            _, version = _citation_key(library, key)
            if previous:
                library.update_item({"key": key, "version": version, FIELD: previous})
            new[key] = previous
            restored.add(key)
    return [Regenerated(key, old[key], new[key], key in restored) for key in old]

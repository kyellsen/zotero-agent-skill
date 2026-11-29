"""A library in memory that answers the two calls bulk work makes."""

from __future__ import annotations

import copy
from typing import Any

from pyzotero.zotero_errors import PreConditionFailedError, ResourceNotFoundError


class FakeLibrary:
    """Items by key, with versions that rise on every write."""

    def __init__(self, items: dict[str, dict[str, Any]]) -> None:
        self.data = {key: dict(data) for key, data in items.items()}
        self.versions = dict.fromkeys(items, 1)
        self.writes: list[dict[str, Any]] = []
        self.refuse: set[str] = set()
        self.reads = 0

    def item(self, item: str, **_kwargs: Any) -> dict[str, Any]:
        self.reads += 1
        if item not in self.data:
            raise ResourceNotFoundError(item)
        return {
            "key": item,
            "version": self.versions[item],
            "data": copy.deepcopy(self.data[item]),
        }

    def update_item(self, payload: dict[str, Any], last_modified: int | None = None) -> None:
        key = payload["key"]
        if key in self.refuse or payload["version"] != self.versions[key]:
            raise PreConditionFailedError(key)
        self.writes.append(copy.deepcopy(payload))
        fields = {k: v for k, v in payload.items() if k not in ("key", "version")}
        self.data[key].update(fields)
        self.versions[key] += 1

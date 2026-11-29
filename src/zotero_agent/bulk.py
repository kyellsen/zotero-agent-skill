"""Bulk changes to a local Zotero library: plan first, then apply.

One MCP tool call per item is fine for a correction and hopeless for an audit
of a thousand. A bulk file lists field changes; :func:`plan` compares each with
the live item and :func:`apply` writes what the plan allows, one request per
item, however many of its fields change.

A change may carry ``expect``: the value the field held when the change was
decided. If the live value has moved on since, the change is stale and is not
written.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, Field, JsonValue, TypeAdapter
from pyzotero.zotero_errors import PyZoteroError, ResourceNotFoundError

LIST_FIELDS = ("creators", "tags", "collections")


class Change(BaseModel):
    """One field of one item, and the value it should get."""

    model_config = ConfigDict(extra="forbid")

    key: str = Field(pattern=r"^[A-Z0-9]{8}$")
    field: str = Field(min_length=1)
    value: JsonValue
    expect: JsonValue = None
    id: str | None = None

    @property
    def has_expectation(self) -> bool:
        """True if the bulk file states what the field held before."""
        return "expect" in self.model_fields_set


class Outcome(StrEnum):
    """What the plan found for one change."""

    WRITE = "write"  # the field differs and nothing speaks against writing
    SAME = "same"  # the field already holds the value
    STALE = "stale"  # the field no longer holds what the change expected
    MISSING = "missing"  # there is no such item
    WRITTEN = "written"  # applied
    FAILED = "failed"  # Zotero refused the write


@dataclass
class Step:
    """A change with the live value it met and what follows from that."""

    change: Change
    outcome: Outcome
    live: JsonValue = None
    error: str = ""

    def as_dict(self) -> dict[str, Any]:
        """Return the step as plain JSON-ready data."""
        out: dict[str, Any] = {
            "id": self.change.id,
            "key": self.change.key,
            "field": self.change.field,
            "outcome": self.outcome.value,
            "live": self.live,
            "value": self.change.value,
        }
        if self.error:
            out["error"] = self.error
        return out


class Library(Protocol):
    """The two calls bulk work needs from a pyzotero client."""

    def item(self, item: str, **kwargs: Any) -> Any:
        """Return one item by key."""
        ...

    def update_item(self, payload: dict[str, Any], last_modified: int | None = None) -> Any:
        """Write fields of one item."""
        ...


@dataclass
class Report:
    """The steps of a plan or an apply run, with their counts."""

    steps: list[Step] = field(default_factory=list)

    def counts(self) -> dict[str, int]:
        """Return how many steps ended in each outcome."""
        out: dict[str, int] = {}
        for step in self.steps:
            out[step.outcome.value] = out.get(step.outcome.value, 0) + 1
        return out

    @property
    def clean(self) -> bool:
        """True if no step is stale, missing or failed."""
        bad = (Outcome.STALE, Outcome.MISSING, Outcome.FAILED)
        return not any(step.outcome in bad for step in self.steps)


def load(path: Path) -> list[Change]:
    """Read a bulk file: a JSON list of changes, or an object with ``changes``.

    Args:
        path: The bulk file.

    Returns:
        The validated changes, in file order.

    Raises:
        ValueError: The file is no valid bulk file, or names a field of an
            item twice.
    """
    raw = json.loads(path.read_text())
    if isinstance(raw, dict):
        raw = raw.get("changes")
    changes = TypeAdapter(list[Change]).validate_python(raw)
    seen: set[tuple[str, str]] = set()
    for change in changes:
        target = (change.key, change.field)
        if target in seen:
            msg = f"{change.key}.{change.field} is changed more than once"
            raise ValueError(msg)
        seen.add(target)
    return changes


def _creator(creator: Any) -> tuple[str, str, str, str]:
    if not isinstance(creator, dict):
        return ("", "", "", str(creator))
    return (
        str(creator.get("creatorType", "")),
        str(creator.get("lastName", "")),
        str(creator.get("firstName", "")),
        str(creator.get("name", "")),
    )


def same(name: str, left: JsonValue, right: JsonValue) -> bool:
    """Compare two values of a field the way Zotero would see them.

    Tags compare by name, collections as a set, creators by type and name in
    order; an unset text field equals an empty one.

    Args:
        name: The field's name.
        left: One value.
        right: The other value.
    """
    if name in LIST_FIELDS:
        a = left if isinstance(left, list) else []
        b = right if isinstance(right, list) else []
        if name == "tags":
            return {_tag(t) for t in a} == {_tag(t) for t in b}
        if name == "collections":
            return sorted(str(c) for c in a) == sorted(str(c) for c in b)
        return [_creator(c) for c in a] == [_creator(c) for c in b]
    return ("" if left is None else left) == ("" if right is None else right)


def _tag(tag: Any) -> str:
    return str(tag.get("tag", "")) if isinstance(tag, dict) else str(tag)


def _live(data: dict[str, Any], name: str) -> JsonValue:
    return data.get(name, [] if name in LIST_FIELDS else "")


def _fetch(library: Library, key: str) -> dict[str, Any] | None:
    try:
        item = library.item(key)
    except ResourceNotFoundError:
        return None
    return item if isinstance(item, dict) else None


def _judge(change: Change, data: dict[str, Any]) -> Step:
    live = _live(data, change.field)
    if same(change.field, live, change.value):
        return Step(change, Outcome.SAME, live)
    if change.has_expectation and not same(change.field, live, change.expect):
        return Step(change, Outcome.STALE, live)
    return Step(change, Outcome.WRITE, live)


def plan(library: Library, changes: Iterable[Change]) -> Report:
    """Compare every change with the live library. Writes nothing.

    Args:
        library: A client that reads the library.
        changes: The changes to judge.

    Returns:
        One step per change, in the order given.
    """
    items: dict[str, dict[str, Any] | None] = {}
    report = Report()
    for change in changes:
        if change.key not in items:
            items[change.key] = _fetch(library, change.key)
        item = items[change.key]
        if item is None:
            report.steps.append(Step(change, Outcome.MISSING))
        else:
            report.steps.append(_judge(change, item["data"]))
    return report


def apply(library: Library, changes: Sequence[Change]) -> Report:
    """Write the changes, one request per item, judging each afresh.

    Each item is read again right before its write, so a change that went
    stale since the plan is still caught. An item whose write Zotero refuses
    is reported and the run goes on.

    Args:
        library: A client that may write to the library.
        changes: The changes to apply.

    Returns:
        One step per change, in the order given.
    """
    by_item: dict[str, list[Change]] = {}
    for change in changes:
        by_item.setdefault(change.key, []).append(change)
    done: dict[tuple[str, str], Step] = {}
    for key, group in by_item.items():
        item = _fetch(library, key)
        if item is None:
            for change in group:
                done[key, change.field] = Step(change, Outcome.MISSING)
            continue
        steps = [_judge(change, item["data"]) for change in group]
        writes = [step for step in steps if step.outcome is Outcome.WRITE]
        if writes:
            payload: dict[str, Any] = {"key": key, "version": item["version"]}
            payload.update({step.change.field: step.change.value for step in writes})
            try:
                library.update_item(payload)
            except PyZoteroError as error:
                for step in writes:
                    step.outcome, step.error = Outcome.FAILED, str(error)
            else:
                for step in writes:
                    step.outcome = Outcome.WRITTEN
        for step in steps:
            done[key, step.change.field] = step
    return Report([done[change.key, change.field] for change in changes])

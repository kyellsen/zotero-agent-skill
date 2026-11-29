"""Citation keys: regenerate through Better BibTeX, restore if none appears."""

from typing import Any

import pytest

from fake_library import FakeLibrary
from zotero_agent import keys

pytestmark = pytest.mark.unit

ITEM = "ABCD1234"


class GeneratingLibrary(FakeLibrary):
    """A library whose Better BibTeX fills an empty key after some reads."""

    def __init__(self, items: dict[str, dict[str, Any]], new_key: str, after_reads: int) -> None:
        super().__init__(items)
        self.new_key = new_key
        self.after_reads = after_reads
        self.reads_while_empty = 0

    def item(self, item: str, **kwargs: Any) -> dict[str, Any]:
        if not self.data[item].get("citationKey"):
            self.reads_while_empty += 1
            if self.new_key and self.reads_while_empty > self.after_reads:
                self.data[item]["citationKey"] = self.new_key
        return super().item(item, **kwargs)


def regenerate(lib: FakeLibrary, wait_s: float = 5.0) -> list[keys.Regenerated]:
    now = [0.0]

    def sleep(seconds: float) -> None:
        now[0] += seconds

    return keys.regenerate(lib, [ITEM], wait_s=wait_s, sleep=sleep, clock=lambda: now[0])


def test_a_cleared_key_comes_back_new() -> None:
    lib = GeneratingLibrary({ITEM: {"citationKey": "old2019Title"}}, "new2020Title", 2)
    assert regenerate(lib) == [keys.Regenerated(ITEM, "old2019Title", "new2020Title")]
    assert lib.writes[0] == {"key": ITEM, "version": 1, "citationKey": ""}


def test_a_key_generated_identically_is_not_a_restore() -> None:
    lib = GeneratingLibrary({ITEM: {"citationKey": "same2019Title"}}, "same2019Title", 0)
    result = regenerate(lib)
    assert result == [keys.Regenerated(ITEM, "same2019Title", "same2019Title")]
    assert not result[0].restored


def test_without_a_generator_the_old_key_goes_back() -> None:
    lib = GeneratingLibrary({ITEM: {"citationKey": "old2019Title"}}, "", 0)
    result = regenerate(lib, wait_s=3.0)
    assert result == [keys.Regenerated(ITEM, "old2019Title", "old2019Title", restored=True)]
    assert lib.data[ITEM]["citationKey"] == "old2019Title"

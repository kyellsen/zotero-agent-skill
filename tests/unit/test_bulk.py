"""Bulk changes: what the plan decides and what apply writes."""

import json
from pathlib import Path

import pytest
from fake_library import FakeLibrary

from zotero_agent import bulk

pytestmark = pytest.mark.unit

ITEM = "ABCD1234"
OTHER = "WXYZ5678"


def library() -> FakeLibrary:
    return FakeLibrary(
        {
            ITEM: {
                "title": "Old title",
                "date": "2019",
                "tags": [{"tag": "wind"}, {"tag": "cabling", "type": 1}],
                "creators": [{"creatorType": "author", "firstName": "A.", "lastName": "Rust"}],
                "collections": ["C1", "C2"],
            },
            OTHER: {"title": "Another"},
        }
    )


def change(field: str, value: object, **more: object) -> bulk.Change:
    return bulk.Change.model_validate({"key": ITEM, "field": field, "value": value, **more})


def outcomes(report: bulk.Report) -> list[bulk.Outcome]:
    return [step.outcome for step in report.steps]


def test_plan_writes_nothing_and_reads_each_item_once() -> None:
    lib = library()
    report = bulk.plan(lib, [change("title", "New"), change("date", "2020")])
    assert outcomes(report) == [bulk.Outcome.WRITE, bulk.Outcome.WRITE]
    assert lib.writes == []
    assert lib.reads == 1


def test_a_field_that_already_holds_the_value_is_same() -> None:
    report = bulk.plan(library(), [change("title", "Old title")])
    assert outcomes(report) == [bulk.Outcome.SAME]
    assert report.clean


def test_an_unset_text_field_equals_an_empty_one() -> None:
    assert outcomes(bulk.plan(library(), [change("DOI", "")])) == [bulk.Outcome.SAME]


def test_a_moved_on_value_makes_a_change_stale() -> None:
    report = bulk.plan(library(), [change("title", "New", expect="Something else")])
    assert outcomes(report) == [bulk.Outcome.STALE]
    assert not report.clean


def test_without_an_expectation_a_change_is_never_stale() -> None:
    assert outcomes(bulk.plan(library(), [change("title", "New")])) == [bulk.Outcome.WRITE]


def test_an_expected_empty_field_is_checked_too() -> None:
    report = bulk.plan(library(), [change("date", "2020", expect="")])
    assert outcomes(report) == [bulk.Outcome.STALE]


def test_an_unknown_item_is_missing() -> None:
    absent = bulk.Change.model_validate({"key": "NOPE0000", "field": "title", "value": "x"})
    assert outcomes(bulk.plan(library(), [absent])) == [bulk.Outcome.MISSING]


def test_tags_compare_by_name_and_collections_as_a_set() -> None:
    lib = library()
    report = bulk.plan(
        lib,
        [
            change("tags", [{"tag": "cabling"}, {"tag": "wind"}]),
            change("collections", ["C2", "C1"]),
        ],
    )
    assert outcomes(report) == [bulk.Outcome.SAME, bulk.Outcome.SAME]


def test_creator_order_matters() -> None:
    creators = [
        {"creatorType": "author", "firstName": "B.", "lastName": "Detter"},
        {"creatorType": "author", "firstName": "A.", "lastName": "Rust"},
    ]
    assert outcomes(bulk.plan(library(), [change("creators", creators)])) == [bulk.Outcome.WRITE]


def test_apply_sends_one_request_per_item_with_all_its_fields() -> None:
    lib = library()
    other = bulk.Change.model_validate({"key": OTHER, "field": "title", "value": "Renamed"})
    report = bulk.apply(lib, [change("title", "New"), other, change("date", "2020")])
    assert outcomes(report) == [bulk.Outcome.WRITTEN] * 3
    assert lib.writes == [
        {"key": ITEM, "version": 1, "title": "New", "date": "2020"},
        {"key": OTHER, "version": 1, "title": "Renamed"},
    ]
    assert lib.data[ITEM]["title"] == "New"


def test_apply_skips_stale_and_same_and_writes_the_rest() -> None:
    lib = library()
    report = bulk.apply(
        lib,
        [
            change("title", "New", expect="Something else"),
            change("date", "2019"),
            change("DOI", "10.1/x", expect=""),
        ],
    )
    assert outcomes(report) == [bulk.Outcome.STALE, bulk.Outcome.SAME, bulk.Outcome.WRITTEN]
    assert lib.writes == [{"key": ITEM, "version": 1, "DOI": "10.1/x"}]


def test_a_refused_write_fails_that_item_and_the_run_goes_on() -> None:
    lib = library()
    lib.refuse.add(ITEM)
    other = bulk.Change.model_validate({"key": OTHER, "field": "title", "value": "Renamed"})
    report = bulk.apply(lib, [change("title", "New"), other])
    assert outcomes(report) == [bulk.Outcome.FAILED, bulk.Outcome.WRITTEN]
    assert report.steps[0].error
    assert not report.clean
    assert report.counts() == {"failed": 1, "written": 1}


def test_nothing_to_write_sends_no_request() -> None:
    lib = library()
    bulk.apply(lib, [change("title", "Old title")])
    assert lib.writes == []


def test_a_bulk_file_is_a_list_or_an_object_with_changes(tmp_path: Path) -> None:
    entry = {"key": ITEM, "field": "title", "value": "New", "expect": "Old title", "id": "P1"}
    as_list = tmp_path / "list.json"
    as_list.write_text(json.dumps([entry]))
    as_object = tmp_path / "object.json"
    as_object.write_text(json.dumps({"note": "from an audit", "changes": [entry]}))
    assert bulk.load(as_list) == bulk.load(as_object)
    loaded = bulk.load(as_list)[0]
    assert loaded.has_expectation
    assert loaded.id == "P1"


@pytest.mark.parametrize(
    "entries",
    [
        [{"key": "short", "field": "title", "value": "x"}],
        [{"key": ITEM, "field": "", "value": "x"}],
        [{"key": ITEM, "field": "title"}],
        [{"key": ITEM, "field": "title", "value": "x", "vlaue": "typo"}],
        [
            {"key": ITEM, "field": "title", "value": "x"},
            {"key": ITEM, "field": "title", "value": "y"},
        ],
    ],
)
def test_a_malformed_bulk_file_is_refused(tmp_path: Path, entries: list[dict[str, str]]) -> None:
    path = tmp_path / "bulk.json"
    path.write_text(json.dumps(entries))
    with pytest.raises(ValueError):
        bulk.load(path)


def test_a_step_reports_itself_as_plain_data() -> None:
    step = bulk.plan(library(), [change("title", "New", id="P7")]).steps[0]
    assert step.as_dict() == {
        "id": "P7",
        "key": ITEM,
        "field": "title",
        "outcome": "write",
        "live": "Old title",
        "value": "New",
    }

"""A create request is checked before anything reaches Zotero.

The connector writes into the live library, so every refusal has to happen
in the pure part: one item, a real PDF, no server fields in the payload, and
a duplicate found by title or by identifier.
"""

import json
from pathlib import Path

import pytest

import zotero_create as zc

ITEM = {
    "itemType": "report",
    "title": "OGC SensorThings API 2.0",
    "creators": [{"creatorType": "editor", "firstName": "Hylke", "lastName": "van der Schaaf"},
                 {"creatorType": "author", "name": "Open Geospatial Consortium"}],
    "institution": "Open Geospatial Consortium",
    "reportNumber": "OGC 23-019",
    "date": "2026-11-04",
    "tags": [{"tag": "ogc"}, "sensorthings"],
    "collections": ["HJMFGST7"],
    "key": "SHOULDGO",
    "version": 3,
    "extra": "",
}


def write(tmp_path: Path, request: dict) -> Path:
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request), encoding="utf-8")
    return path


@pytest.mark.unit
def test_valid_request_resolves_the_pdf(tmp_path):
    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(b"%PDF-1.7\n%test\n")
    request = zc.load_request(write(tmp_path, {"item": ITEM, "pdf": str(pdf), "pdf_url": "https://x/doc.pdf"}))
    assert request["pdf"] == str(pdf.resolve())


@pytest.mark.unit
@pytest.mark.parametrize("request_body, message", [
    ({"items": [ITEM]}, "one object under 'item'"),
    ({"item": {**ITEM, "title": " "}}, "item.title is required"),
    ({"item": {**ITEM, "itemType": "attachment"}}, "regular items"),
    ({"item": {**ITEM, "creators": [{"lastName": "X"}]}}, "creatorType"),
    ({"item": {**ITEM, "collections": ["short"]}}, "8-character keys"),
    ({"item": ITEM, "pdf_url": "https://x/doc.pdf"}, "only names the source"),
    ({"item": ITEM, "extra_key": 1}, "unknown keys"),
])
def test_malformed_requests_are_refused(tmp_path, request_body, message):
    with pytest.raises(zc.RequestError, match=message):
        zc.load_request(write(tmp_path, request_body))


@pytest.mark.unit
def test_a_file_that_is_not_a_pdf_is_refused(tmp_path):
    fake = tmp_path / "doc.pdf"
    fake.write_bytes(b"<html>login page</html>")
    with pytest.raises(zc.RequestError, match="not a PDF"):
        zc.load_request(write(tmp_path, {"item": ITEM, "pdf": str(fake)}))


@pytest.mark.unit
def test_connector_item_drops_server_fields_and_maps_tags_and_creators():
    out = zc.connector_item(ITEM, "item-1")
    assert out["id"] == "item-1"
    assert not {"key", "version", "collections", "extra"} & set(out)
    assert out["tags"] == ["ogc", "sensorthings"]
    assert out["creators"] == [
        {"firstName": "Hylke", "lastName": "van der Schaaf", "creatorType": "editor"},
        {"lastName": "Open Geospatial Consortium", "fieldMode": 1, "creatorType": "author"},
    ]


@pytest.mark.unit
def test_duplicates_match_by_title_or_identifier_but_not_by_attachment():
    candidates = [
        {"key": "AAAAAAAA", "itemType": "report", "title": "ogc  sensorthings api 2.0"},
        {"key": "BBBBBBBB", "itemType": "report", "title": "Other", "reportNumber": "OGC 23-019"},
        {"key": "CCCCCCCC", "itemType": "attachment", "title": "OGC SensorThings API 2.0"},
        {"key": "DDDDDDDD", "itemType": "report", "title": "OGC SensorThings API Part 1"},
    ]
    hits = zc.find_duplicates(ITEM, candidates)
    assert [(h["key"], h["reason"]) for h in hits] == [
        ("AAAAAAAA", "same title"),
        ("BBBBBBBB", "same reportNumber"),
    ]


@pytest.mark.unit
def test_more_than_one_collection_is_refused(tmp_path):
    with pytest.raises(zc.RequestError, match="one collection"):
        zc.load_request(write(tmp_path, {"item": {**ITEM, "collections": ["AAAAAAAA", "BBBBBBBB"]}}))


TARGETS = [
    {"id": "L1", "name": "My Library", "level": 0},
    {"id": "C10", "name": "Sensoren", "level": 1},
    {"id": "C11", "name": "STA", "level": 2},
    {"id": "C12", "name": "Baumkataster", "level": 1},
    {"id": "C13", "name": "STA", "level": 2},
]


@pytest.mark.unit
def test_collection_paths_follow_the_tree_order():
    paths = zc.collection_paths(TARGETS)
    assert paths["C11"] == ["My Library", "Sensoren", "STA"]
    assert paths["C13"] == ["My Library", "Baumkataster", "STA"]
    assert zc.tree_view_id(["My Library", "Sensoren", "STA"], paths) == "C11"


@pytest.mark.unit
def test_an_unknown_or_ambiguous_path_is_refused():
    paths = zc.collection_paths(TARGETS + [{"id": "C14", "name": "STA", "level": 2}])
    with pytest.raises(LookupError, match="2 collections"):
        zc.tree_view_id(["My Library", "Baumkataster", "STA"], paths)
    with pytest.raises(LookupError, match="0 collections"):
        zc.tree_view_id(["My Library", "Missing"], paths)

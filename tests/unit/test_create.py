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


# ---------------------------------------------------------------- attaching the PDF


@pytest.mark.unit
def test_attachment_url_is_never_empty(tmp_path):
    pdf = tmp_path / "doc.pdf"
    base = {"item": {k: v for k, v in ITEM.items() if k != "url"}, "pdf": str(pdf)}
    assert zc.attachment_url({**base, "pdf_url": "https://x/doc.pdf"}) == "https://x/doc.pdf"
    assert zc.attachment_url({**base, "item": {**ITEM, "url": "https://x/page"}}) == "https://x/page"
    assert zc.attachment_url(base) == pdf.as_uri()


@pytest.mark.unit
def test_pdf_attachments_ignore_notes_and_other_files():
    children = [
        {"key": "PDF00001", "data": {"itemType": "attachment", "contentType": "application/pdf"}},
        {"key": "HTML0001", "data": {"itemType": "attachment", "contentType": "text/html"}},
        {"key": "NOTE0001", "data": {"itemType": "note"}},
    ]
    assert zc.pdf_attachments(children) == ["PDF00001"]


PDF_CHILD = [{"key": "ATTACH01", "data": {"itemType": "attachment", "contentType": "application/pdf"}}]


class FakeZotero:
    """Stands in for ``_http``: scripted saveAttachment answers, children listings."""

    def __init__(self, answers, children_after=None, children_status=200):
        self.answers = list(answers)
        self.children_after = children_after  # PDF appears after this many sends
        self.children_status = children_status
        self.sends = []

    def __call__(self, method, path, *, body=None, headers=None, timeout=60):
        if path.startswith("/connector/saveAttachment"):
            self.sends.append(json.loads(headers["X-Metadata"]))
            return self.answers.pop(0), b""
        if path.startswith("/api/users/0/items/NEWITEM1/children"):
            if self.children_status != 200:
                return self.children_status, b""
            done = self.children_after is not None and len(self.sends) >= self.children_after
            return 200, json.dumps(PDF_CHILD if done else []).encode()
        raise AssertionError(f"unexpected request {method} {path}")


@pytest.fixture
def pdf_request(tmp_path, monkeypatch):
    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(b"%PDF-1.7\n%test\n")
    monkeypatch.setattr(zc, "ATTACH_VERIFY_SECONDS", 0)
    monkeypatch.setattr(zc.time, "sleep", lambda s: None)
    return {"item": {k: v for k, v in ITEM.items() if k != "url"}, "pdf": str(pdf)}


@pytest.mark.unit
def test_a_500_with_the_pdf_present_counts_as_attached(pdf_request, monkeypatch):
    fake = FakeZotero([500], children_after=1)
    monkeypatch.setattr(zc, "_http", fake)
    result = zc.attach_pdf(pdf_request, "agent-1", "NEWITEM1")
    assert result["attached"] is True and result["attachments"] == ["ATTACH01"]
    assert result["attempts"] == 1
    assert fake.sends[0]["url"] == Path(pdf_request["pdf"]).as_uri()
    assert fake.sends[0]["parentItemID"] == "item-1"


@pytest.mark.unit
def test_a_failed_send_is_retried_until_the_pdf_shows_up(pdf_request, monkeypatch):
    fake = FakeZotero([500, 500, 201], children_after=3)
    monkeypatch.setattr(zc, "_http", fake)
    result = zc.attach_pdf(pdf_request, "agent-1", "NEWITEM1")
    assert result["attached"] is True and result["attempts"] == 3


@pytest.mark.unit
def test_retries_are_bounded_and_end_in_false(pdf_request, monkeypatch):
    fake = FakeZotero([500] * zc.ATTACH_ATTEMPTS)
    monkeypatch.setattr(zc, "_http", fake)
    result = zc.attach_pdf(pdf_request, "agent-1", "NEWITEM1")
    assert result["attached"] is False
    assert len(fake.sends) == zc.ATTACH_ATTEMPTS
    note = zc.report("NEWITEM1", "agent-1", pdf_request["pdf"], result, "none requested")["pdf_note"]
    assert "by hand" in note and pdf_request["pdf"] in note


@pytest.mark.unit
def test_an_unknown_session_is_not_resent(pdf_request, monkeypatch):
    fake = FakeZotero([400])
    monkeypatch.setattr(zc, "_http", fake)
    assert zc.attach_pdf(pdf_request, "agent-1", "NEWITEM1")["attached"] is False
    assert len(fake.sends) == 1


@pytest.mark.unit
def test_an_existing_pdf_is_never_sent_again(pdf_request, monkeypatch):
    fake = FakeZotero([], children_after=0)
    monkeypatch.setattr(zc, "_http", fake)
    result = zc.attach_pdf(pdf_request, "agent-1", "NEWITEM1")
    assert result["attached"] is True and fake.sends == []


@pytest.mark.unit
def test_unreadable_children_give_none_and_no_blind_resend(pdf_request, monkeypatch):
    fake = FakeZotero([500, 500, 500], children_status=500)
    monkeypatch.setattr(zc, "_http", fake)
    result = zc.attach_pdf(pdf_request, "agent-1", "NEWITEM1")
    assert result["attached"] is None and len(fake.sends) == 1
    out = zc.report("NEWITEM1", "agent-1", pdf_request["pdf"], result, "none requested")
    assert out["pdf_attached"] is None and "could not verify" in out["pdf_note"]


@pytest.mark.unit
def test_without_an_item_key_the_pdf_is_sent_once_and_reported_unverified(pdf_request, monkeypatch):
    fake = FakeZotero([201, 201])
    monkeypatch.setattr(zc, "_http", fake)
    result = zc.attach_pdf(pdf_request, "agent-1", None)
    assert result["attached"] is None and len(fake.sends) == 1


@pytest.mark.unit
def test_report_without_a_pdf_says_so():
    out = zc.report("NEWITEM1", "agent-1", None, None, "set")
    assert out["pdf_attached"] is None and out["pdf_note"] == "no PDF requested"

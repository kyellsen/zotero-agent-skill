"""Offline search and status must count library entries, nothing else.

Zotero renumbers its itemTypeIDs between versions. In Zotero 10, ID 1 is an
annotation, 3 an attachment, 28 a note — and 14 is the regular type
"document". The fixture uses those IDs, so matching types by ID breaks it.
"""

import sqlite3
from pathlib import Path

import pytest

import zotero_search as zs

SCHEMA = """
CREATE TABLE items (itemID INTEGER PRIMARY KEY, itemTypeID INT, key TEXT);
CREATE TABLE itemTypes (itemTypeID INTEGER PRIMARY KEY, typeName TEXT);
CREATE TABLE deletedItems (itemID INTEGER PRIMARY KEY);
CREATE TABLE fields (fieldID INTEGER PRIMARY KEY, fieldName TEXT);
CREATE TABLE itemDataValues (valueID INTEGER PRIMARY KEY, value TEXT);
CREATE TABLE itemData (itemID INT, fieldID INT, valueID INT);
CREATE TABLE creators (
    creatorID INTEGER PRIMARY KEY, firstName TEXT, lastName TEXT
);
CREATE TABLE itemCreators (itemID INT, creatorID INT, orderIndex INT);
CREATE TABLE itemAttachments (
    itemID INT, parentItemID INT, contentType TEXT, path TEXT
);
INSERT INTO itemTypes VALUES
    (1, 'annotation'), (3, 'attachment'), (7, 'book'),
    (14, 'document'), (28, 'note');
INSERT INTO fields VALUES (1, 'title');
"""

# (itemID, itemTypeID, key, title)
ROWS = [
    (1, 7, "BOOKITEM", "Windlast book"),
    (2, 14, "DOCUITEM", "Windlast document"),
    (3, 3, "PDFATTCH", "Windlast PDF"),
    (4, 28, "NOTEITEM", "Windlast note"),
    (5, 1, "ANNOTATN", "Windlast highlight"),
    (6, 7, "TRASHED1", "Windlast trashed"),
]


@pytest.fixture
def sqlite_path(tmp_path: Path) -> Path:
    path = tmp_path / "zotero.sqlite"
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA)
    for item_id, type_id, key, title in ROWS:
        conn.execute("INSERT INTO items VALUES (?, ?, ?)", (item_id, type_id, key))
        conn.execute("INSERT INTO itemDataValues VALUES (?, ?)", (item_id, title))
        conn.execute("INSERT INTO itemData VALUES (?, 1, ?)", (item_id, item_id))
    conn.execute("INSERT INTO itemAttachments VALUES (3, 1, 'application/pdf', '')")
    conn.execute("INSERT INTO deletedItems VALUES (6)")
    conn.commit()
    conn.close()
    zs._sqlite_uri.cache_clear()
    yield path
    zs._sqlite_uri.cache_clear()


@pytest.mark.unit
def test_search_returns_entries_of_every_regular_type(sqlite_path: Path):
    keys = {r["key"] for r in zs.search_sqlite("Windlast", sqlite_path, limit=50)}

    assert keys == {"BOOKITEM", "DOCUITEM"}


@pytest.mark.unit
def test_search_summary_points_to_the_pdf(sqlite_path: Path):
    (book,) = zs.search_sqlite("Windlast book", sqlite_path)

    assert book["attachmentKey"] == "PDFATTCH"


@pytest.mark.unit
def test_status_counts_only_library_entries(sqlite_path: Path, monkeypatch):
    monkeypatch.setattr(zs, "is_api_running", lambda: False)
    monkeypatch.setattr(zs, "is_zotero_running", lambda: False)

    status = zs.get_status(sqlite_path.parent, sqlite_path)

    assert status["item_count"] == 2
    assert status["attachment_count"] == 1

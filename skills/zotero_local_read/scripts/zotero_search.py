#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Zotero Local Search — Read-only search, metadata, and fulltext retrieval.

A platform-agnostic CLI tool for AI agents to search a local Zotero library,
read item metadata, and extract fulltext content. Uses the Zotero Local REST
API when available, with automatic fallback to direct SQLite and filesystem
access.

Usage:
    uv run zotero_search.py search "QUERY" [--limit N] [--fulltext] [--zotero-dir PATH]
    uv run zotero_search.py get-text "KEY" [--zotero-dir PATH]
    uv run zotero_search.py get-metadata "KEY" [--zotero-dir PATH]
    uv run zotero_search.py status [--zotero-dir PATH]
    uv run zotero_search.py start

``search --fulltext`` starts Zotero when it is closed (``--no-start`` opts
out); every other command works offline.
"""

import argparse
import atexit
import functools
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path

# Zotero Local REST API configuration
ZOTERO_PORT = 23119
ZOTERO_HOST = "localhost"

# Item types that are not library entries. Zotero renumbers itemTypeIDs
# between versions (Zotero 10: annotation=1, attachment=3, note=28, and 14 is
# "document"), so SQL matches them by name, never by ID.
NON_ENTRY_TYPES = ("annotation", "attachment", "note")
_NON_ENTRY_SQL = ", ".join(f"'{t}'" for t in NON_ENTRY_TYPES)
# WHERE clause for items aliased ``i``: regular entries, not in the trash.
LIBRARY_ENTRY_SQL = f"""
    i.itemTypeID NOT IN (
        SELECT itemTypeID FROM itemTypes WHERE typeName IN ({_NON_ENTRY_SQL})
    )
    AND i.itemID NOT IN (SELECT itemID FROM deletedItems)
"""

# Starting Zotero when the REST API is needed but down
FLATPAK_APP_ID = "org.zotero.Zotero"
START_TIMEOUT_S = 45
START_POLL_S = 0.5

# Disk-backed scratch for WAL snapshots (/tmp is often RAM); None = OS default
SNAPSHOT_PARENT = Path("/var/tmp") if Path("/var/tmp").is_dir() else None
SNAPSHOT_ATTEMPTS = 3


def _default_zotero_dir() -> Path:
    """Returns the default Zotero data directory.

    Returns:
        Path to ~/Zotero.
    """
    return Path.home() / "Zotero"


def _file_signature(path: Path) -> tuple[int, int] | None:
    """Returns (size, mtime_ns) of a file, or None if it does not exist.

    Args:
        path: File to stat.

    Returns:
        The signature tuple, or None if the file is missing.
    """
    try:
        st = path.stat()
    except FileNotFoundError:
        return None
    return (st.st_size, st.st_mtime_ns)


@functools.cache
def _sqlite_uri(sqlite_path: Path) -> str:
    """Returns a read-only SQLite URI that sees every committed transaction.

    Zotero keeps its database in WAL mode with an exclusive lock, so recent
    writes live in ``zotero.sqlite-wal`` until Zotero checkpoints them —
    sometimes days later. ``immutable=1`` ignores the WAL (recent items are
    invisible), and a plain ``mode=ro`` open fails with "database is locked"
    while Zotero runs and would create ``-shm`` files in the data directory
    when it does not.

    So: with no pending WAL the original file is opened with
    ``mode=ro&immutable=1``. With a non-empty WAL, ``zotero.sqlite`` and
    ``zotero.sqlite-wal`` are copied into a private temp directory and the
    copy is opened with ``mode=ro``; SQLite then replays the committed WAL
    frames. Zotero's files are only ever read. The snapshot is taken once per
    process and removed at exit.

    Args:
        sqlite_path: Absolute path to the zotero.sqlite file.

    Returns:
        A ``file:`` URI for ``sqlite3.connect(..., uri=True)``.
    """
    immutable_uri = f"file:{sqlite_path}?mode=ro&immutable=1"
    wal_path = sqlite_path.with_name(sqlite_path.name + "-wal")
    snapshot: Path | None = None
    copied = False

    for _attempt in range(SNAPSHOT_ATTEMPTS):
        before = (_file_signature(sqlite_path), _file_signature(wal_path))
        if before[1] is None or before[1][0] == 0:
            return immutable_uri

        if snapshot is None:
            snapshot_dir = Path(
                tempfile.mkdtemp(
                    prefix="zotero-agent-skill-", dir=SNAPSHOT_PARENT
                )
            )
            atexit.register(shutil.rmtree, snapshot_dir, ignore_errors=True)
            snapshot = snapshot_dir / sqlite_path.name
        try:
            shutil.copyfile(sqlite_path, snapshot)
            shutil.copyfile(wal_path, snapshot.with_name(wal_path.name))
        except FileNotFoundError:
            copied = False  # Zotero closed and checkpointed meanwhile
            continue
        copied = True

        after = (_file_signature(sqlite_path), _file_signature(wal_path))
        if after == before:
            return f"file:{snapshot}?mode=ro"

    if not copied:
        return immutable_uri
    # SQLite ignores torn WAL frames (checksums), so a copy taken during a
    # write still opens; it may just miss the very latest transaction.
    print(
        "Warning: Zotero wrote to its database while it was being copied; "
        "the SQLite snapshot may miss the latest few seconds of changes.",
        file=sys.stderr,
    )
    return f"file:{snapshot}?mode=ro"


def _connect_readonly(sqlite_path: Path) -> sqlite3.Connection:
    """Opens a read-only connection that includes not-yet-checkpointed writes.

    Args:
        sqlite_path: Absolute path to the zotero.sqlite file.

    Returns:
        An open SQLite connection (see ``_sqlite_uri`` for the strategy).
    """
    return sqlite3.connect(_sqlite_uri(sqlite_path), uri=True)


def is_api_running() -> bool:
    """Checks whether the Zotero Local REST API is reachable.

    Returns:
        True if the local API responds to a health check, False otherwise.
    """
    try:
        url = f"http://{ZOTERO_HOST}:{ZOTERO_PORT}/api/users/0/items?limit=1"
        with urllib.request.urlopen(url, timeout=1) as response:
            return response.status == 200
    except Exception:
        return False


def is_zotero_running() -> bool:
    """Checks whether the Zotero desktop app answers at all.

    The connector endpoint answers even when the Local API is switched off,
    so this tells "Zotero is closed" apart from "Local API disabled".

    Returns:
        True if Zotero's HTTP server responds, False otherwise.
    """
    try:
        url = f"http://{ZOTERO_HOST}:{ZOTERO_PORT}/connector/ping"
        with urllib.request.urlopen(url, timeout=1) as response:
            return response.status == 200
    except Exception:
        return False


def zotero_launch_command() -> list[str] | None:
    """Finds a command that starts the Zotero desktop app on this machine.

    Returns:
        The argv to start Zotero, or None if no launcher is found or there is
        no graphical session to start it in.
    """
    if sys.platform.startswith("linux") and not (
        os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY")
    ):
        return None  # e.g. over SSH: a GUI app cannot start here
    for name in ("zotero", FLATPAK_APP_ID):
        path = shutil.which(name)
        if path:
            return [path]
    flatpak = shutil.which("flatpak")
    if flatpak:
        installed = subprocess.run(
            [flatpak, "info", FLATPAK_APP_ID],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        if installed.returncode == 0:
            return [flatpak, "run", FLATPAK_APP_ID]
    if sys.platform == "darwin" and Path("/Applications/Zotero.app").exists():
        return ["open", "-a", "Zotero"]
    return None


def _print_local_api_off(prefix: str) -> None:
    print(
        f"{prefix}, but its Local API is off. Enable it in Zotero: "
        "Settings → Advanced → 'Allow other applications on this computer "
        "to communicate with Zotero'.",
        file=sys.stderr,
    )


def ensure_api_running(timeout: float = START_TIMEOUT_S) -> bool:
    """Starts Zotero if it is closed and waits until its Local API answers.

    Zotero is started detached, so it keeps running after the CLI exits.
    Every outcome is reported on stderr; nothing here raises.

    Args:
        timeout: Seconds to wait for the Local API after starting Zotero.

    Returns:
        True if the Local API is reachable, False otherwise.
    """
    if is_api_running():
        return True
    if is_zotero_running():
        _print_local_api_off("Zotero runs")
        return False

    command = zotero_launch_command()
    if not command:
        print(
            "Zotero is not running and cannot be started here (no launcher "
            "or no graphical session).",
            file=sys.stderr,
        )
        return False

    print(
        f"Zotero is not running — starting it: {' '.join(command)}",
        file=sys.stderr,
    )
    try:
        subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError as e:
        print(f"Starting Zotero failed: {e}", file=sys.stderr)
        return False

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        time.sleep(START_POLL_S)
        if is_api_running():
            print("Zotero is up.", file=sys.stderr)
            return True
    if is_zotero_running():
        _print_local_api_off("Zotero started")
    else:
        print(
            f"Zotero did not answer on port {ZOTERO_PORT} within "
            f"{timeout:.0f} s.",
            file=sys.stderr,
        )
    return False


def search_api(
    query: str, limit: int = 15, fulltext: bool = False
) -> list[dict]:
    """Queries the Zotero Local REST API for items matching the search query.

    Args:
        query: Search term (author name, part of title, year, etc.).
        limit: Maximum number of search results to return.
        fulltext: If True, searches inside PDF content (qmode=everything).
            If False, searches only title/creator/year.

    Returns:
        List of matching items with keys: key, title, citationKey, creators,
        date, attachmentKey.
    """
    q = urllib.parse.quote(query)
    qmode = "everything" if fulltext else "titleCreatorYear"
    url = (
        f"http://{ZOTERO_HOST}:{ZOTERO_PORT}/api/users/0/items"
        f"?q={q}&qmode={qmode}&limit={limit}&format=json"
    )
    try:
        with urllib.request.urlopen(url, timeout=5) as response:
            items = json.loads(response.read().decode("utf-8"))
            results = []
            for item in items:
                data = item.get("data", {})
                if data.get("itemType") in NON_ENTRY_TYPES:
                    continue

                attachment_key = None
                attachment_info = item.get("links", {}).get("attachment", {})
                if attachment_info:
                    href = attachment_info.get("href", "")
                    if href:
                        attachment_key = href.split("/")[-1]

                creators_list = data.get("creators", [])
                creators_str = ", ".join(
                    c.get("lastName", "")
                    for c in creators_list
                    if "lastName" in c
                )

                results.append(
                    {
                        "key": item.get("key"),
                        "title": data.get("title"),
                        "citationKey": data.get("citationKey"),
                        "creators": creators_str,
                        "date": data.get("date"),
                        "attachmentKey": attachment_key,
                    }
                )
            return results
    except Exception as e:
        print(f"REST API search failed: {e}", file=sys.stderr)
        return []


def search_sqlite(
    query: str, sqlite_path: Path, limit: int = 15
) -> list[dict]:
    """Queries the local Zotero SQLite database for matching items.

    Uses a read-only connection (see ``_sqlite_uri``) to guarantee safety.

    Args:
        query: Search term matching title, creators, or date.
        sqlite_path: Absolute path to the zotero.sqlite file.
        limit: Maximum number of search results to return.

    Returns:
        List of matching items with keys: key, title, citationKey, creators,
        date, attachmentKey.
    """
    if not sqlite_path.exists():
        print(f"SQLite DB not found: {sqlite_path}", file=sys.stderr)
        return []

    try:
        conn = _connect_readonly(sqlite_path)
        cursor = conn.cursor()

        sql = """
        SELECT DISTINCT i.key, i.itemID
        FROM items i
        LEFT JOIN itemData id ON i.itemID = id.itemID
        LEFT JOIN itemDataValues v ON id.valueID = v.valueID
        LEFT JOIN itemCreators ic ON i.itemID = ic.itemID
        LEFT JOIN creators c ON ic.creatorID = c.creatorID
        WHERE {entry}
          AND (
            v.value LIKE ? OR
            c.lastName LIKE ? OR
            c.firstName LIKE ?
          )
        LIMIT ?
        """.format(entry=LIBRARY_ENTRY_SQL)
        like_query = f"%{query}%"
        cursor.execute(
            sql,
            (
                like_query,
                like_query,
                like_query,
                limit,
            ),
        )
        rows = cursor.fetchall()

        results = []
        for key, item_id in rows:
            results.append(_fetch_item_summary(cursor, key, item_id))

        conn.close()
        return results
    except Exception as e:
        print(f"SQLite search failed: {e}", file=sys.stderr)
        return []


def _fetch_item_summary(cursor, key: str, item_id: int) -> dict:
    """Fetches a summary dict for a single item from SQLite.

    Args:
        cursor: Active SQLite cursor.
        key: The Zotero item key.
        item_id: The internal SQLite item ID.

    Returns:
        Dict with key, title, citationKey, creators, date, attachmentKey.
    """
    cursor.execute(
        """
        SELECT f.fieldName, v.value
        FROM itemData id
        JOIN fields f ON id.fieldID = f.fieldID
        JOIN itemDataValues v ON id.valueID = v.valueID
        WHERE id.itemID = ?
        """,
        (item_id,),
    )
    meta = dict(cursor.fetchall())

    cursor.execute(
        """
        SELECT c.firstName, c.lastName
        FROM itemCreators ic
        JOIN creators c ON ic.creatorID = c.creatorID
        WHERE ic.itemID = ?
        ORDER BY ic.orderIndex
        """,
        (item_id,),
    )
    creators_str = ", ".join(
        last for _first, last in cursor.fetchall() if last
    )

    cursor.execute(
        """
        SELECT att_item.key
        FROM itemAttachments att
        JOIN items att_item ON att.itemID = att_item.itemID
        WHERE att.parentItemID = ?
          AND att.contentType = 'application/pdf'
        LIMIT 1
        """,
        (item_id,),
    )
    att_row = cursor.fetchone()

    return {
        "key": key,
        "title": meta.get("title"),
        "citationKey": meta.get("citationKey"),
        "creators": creators_str,
        "date": meta.get("date"),
        "attachmentKey": att_row[0] if att_row else None,
    }


def get_metadata_api(key: str) -> dict | None:
    """Reads full item metadata via the Zotero Local REST API.

    Fetches the parent item data and then its children to build an
    attachments list matching the SQLite path output schema.

    Args:
        key: The 8-character Zotero item key.

    Returns:
        The item's data dict including an ``attachments`` list,
        or None on failure.
    """
    url = (
        f"http://{ZOTERO_HOST}:{ZOTERO_PORT}"
        f"/api/users/0/items/{key}?format=json"
    )
    try:
        with urllib.request.urlopen(url, timeout=5) as response:
            item = json.loads(response.read().decode("utf-8"))
            data = item.get("data", {})

        # Fetch children to populate attachments
        children_url = (
            f"http://{ZOTERO_HOST}:{ZOTERO_PORT}"
            f"/api/users/0/items/{key}/children?format=json"
        )
        try:
            with urllib.request.urlopen(children_url, timeout=5) as resp:
                children = json.loads(resp.read().decode("utf-8"))
                data["attachments"] = [
                    {
                        "key": child.get("key"),
                        "contentType": child.get("data", {}).get(
                            "contentType", ""
                        ),
                        "path": child.get("data", {}).get("path", ""),
                        "filename": child.get("data", {}).get(
                            "filename", ""
                        ),
                    }
                    for child in children
                    if child.get("data", {}).get("itemType")
                    == "attachment"
                ]
        except Exception:
            data["attachments"] = []

        return data
    except Exception as e:
        print(f"REST API metadata read failed: {e}", file=sys.stderr)
        return None


def get_metadata_sqlite(key: str, sqlite_path: Path) -> dict | None:
    """Reads item metadata from the local SQLite database.

    Args:
        key: The 8-character Zotero item key.
        sqlite_path: Absolute path to the zotero.sqlite file.

    Returns:
        Dict with all metadata fields, or None on failure.
    """
    if not sqlite_path.exists():
        return None

    try:
        conn = _connect_readonly(sqlite_path)
        cursor = conn.cursor()

        cursor.execute(
            "SELECT itemID, itemTypeID FROM items WHERE key = ?", (key,)
        )
        row = cursor.fetchone()
        if not row:
            conn.close()
            return None

        item_id, item_type_id = row

        # Get item type name
        cursor.execute(
            "SELECT typeName FROM itemTypes WHERE itemTypeID = ?",
            (item_type_id,),
        )
        type_row = cursor.fetchone()

        # Get all metadata fields
        cursor.execute(
            """
            SELECT f.fieldName, v.value
            FROM itemData id
            JOIN fields f ON id.fieldID = f.fieldID
            JOIN itemDataValues v ON id.valueID = v.valueID
            WHERE id.itemID = ?
            """,
            (item_id,),
        )
        meta = dict(cursor.fetchall())

        # Get creators
        cursor.execute(
            """
            SELECT ct.creatorType, c.firstName, c.lastName
            FROM itemCreators ic
            JOIN creators c ON ic.creatorID = c.creatorID
            JOIN creatorTypes ct ON ic.creatorTypeID = ct.creatorTypeID
            WHERE ic.itemID = ?
            ORDER BY ic.orderIndex
            """,
            (item_id,),
        )
        creators = [
            {
                "creatorType": ctype,
                "firstName": fname or "",
                "lastName": lname or "",
            }
            for ctype, fname, lname in cursor.fetchall()
        ]

        # Get tags
        cursor.execute(
            """
            SELECT t.name
            FROM itemTags it
            JOIN tags t ON it.tagID = t.tagID
            WHERE it.itemID = ?
            """,
            (item_id,),
        )
        tags = [{"tag": name} for (name,) in cursor.fetchall()]

        # Get attachment keys
        cursor.execute(
            """
            SELECT att_item.key, att.contentType, att.path
            FROM itemAttachments att
            JOIN items att_item ON att.itemID = att_item.itemID
            WHERE att.parentItemID = ?
            """,
            (item_id,),
        )
        attachments = [
            {"key": akey, "contentType": ctype, "path": path}
            for akey, ctype, path in cursor.fetchall()
        ]

        conn.close()

        result = {
            "key": key,
            "itemType": type_row[0] if type_row else "unknown",
            "creators": creators,
            "tags": tags,
            "attachments": attachments,
        }
        result.update(meta)
        return result
    except Exception as e:
        print(f"SQLite metadata read failed: {e}", file=sys.stderr)
        return None


def get_text_api(attachment_key: str) -> str | None:
    """Retrieves fulltext for a Zotero attachment via the Local REST API.

    Args:
        attachment_key: The 8-character Zotero key of the attachment.

    Returns:
        The fulltext content if available, None otherwise.
    """
    url = (
        f"http://{ZOTERO_HOST}:{ZOTERO_PORT}"
        f"/api/users/0/items/{attachment_key}/fulltext"
    )
    try:
        with urllib.request.urlopen(url, timeout=5) as response:
            data = json.loads(response.read().decode("utf-8"))
            return data.get("content")
    except Exception as e:
        print(f"REST API fulltext failed: {e}", file=sys.stderr)
        return None


def get_text_local(attachment_key: str, zotero_dir: Path) -> str | None:
    """Retrieves fulltext locally from the Zotero storage directory.

    Tries multiple methods in order:
    1. Plaintext cache (.zotero-ft-cache)
    2. PDF text extraction (pdftotext)
    3. HTML snapshot plain text

    Args:
        attachment_key: The 8-character Zotero key of the attachment.
        zotero_dir: Path to the Zotero data directory (e.g. ~/Zotero).

    Returns:
        Fulltext content if successfully extracted, None otherwise.
    """
    attach_dir = zotero_dir / "storage" / attachment_key
    if not attach_dir.exists():
        print(f"Attachment dir not found: {attach_dir}", file=sys.stderr)
        return None

    # 1. Plaintext cache (.zotero-ft-cache)
    cache_file = attach_dir / ".zotero-ft-cache"
    if cache_file.exists():
        try:
            return cache_file.read_text(encoding="utf-8", errors="replace")
        except Exception as e:
            print(f"Error reading .zotero-ft-cache: {e}", file=sys.stderr)

    # 2. PDF text extraction (pdftotext)
    pdf_files = list(attach_dir.glob("*.pdf"))
    if pdf_files:
        try:
            result = subprocess.run(
                ["pdftotext", str(pdf_files[0]), "-"],
                capture_output=True,
                text=True,
                check=True,
            )
            return result.stdout
        except Exception as e:
            print(f"pdftotext failed: {e}", file=sys.stderr)

    # 3. HTML snapshot plain text
    html_files = list(attach_dir.glob("*.html"))
    if html_files:
        try:
            content = html_files[0].read_text(
                encoding="utf-8", errors="replace"
            )
            import html as html_module

            text = re.sub(r"<[^>]+>", " ", content)
            text = html_module.unescape(text)
            return re.sub(r"\s+", " ", text).strip()
        except Exception as e:
            print(f"HTML parsing failed: {e}", file=sys.stderr)

    return None


def _is_valid_zotero_key(key: str) -> bool:
    """Checks if a string looks like a standard 8-char Zotero key.

    Args:
        key: The string to validate.

    Returns:
        True if the key matches the Zotero key pattern.
    """
    return bool(re.match(r"^[A-Z0-9]{8}$", key))


def resolve_citation_key_api(citation_key: str) -> str | None:
    """Resolves a citation key to a Zotero item key via the Local REST API.

    The titleCreatorYear quick search also matches the ``citationKey``
    field; results are filtered to an exact match because the search is a
    substring match.

    Args:
        citation_key: The Better BibTeX citation key.

    Returns:
        The resolved 8-char Zotero key, or None if not found.
    """
    q = urllib.parse.quote(citation_key)
    url = (
        f"http://{ZOTERO_HOST}:{ZOTERO_PORT}/api/users/0/items"
        f"?q={q}&qmode=titleCreatorYear&limit=100&format=json"
    )
    try:
        with urllib.request.urlopen(url, timeout=5) as response:
            items = json.loads(response.read().decode("utf-8"))
    except Exception as e:
        print(f"REST API citation key lookup failed: {e}", file=sys.stderr)
        return None

    for item in items:
        if item.get("data", {}).get("citationKey") == citation_key:
            return item.get("key")
    return None


def resolve_citation_key(citation_key: str, sqlite_path: Path) -> str | None:
    """Resolves a Better BibTeX citation key to a Zotero parent item key.

    Args:
        citation_key: The Better BibTeX citation key.
        sqlite_path: Absolute path to the zotero.sqlite file.

    Returns:
        The resolved 8-char Zotero key, or None if not found.
    """
    if not sqlite_path.exists():
        return None

    try:
        conn = _connect_readonly(sqlite_path)
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT i.key
            FROM items i
            JOIN itemData id ON i.itemID = id.itemID
            JOIN fields f ON id.fieldID = f.fieldID
            JOIN itemDataValues v ON id.valueID = v.valueID
            WHERE f.fieldName = 'citationKey' AND v.value = ?
            LIMIT 1
            """,
            (citation_key,),
        )
        row = cursor.fetchone()
        conn.close()
        return row[0] if row else None
    except Exception as e:
        print(f"Citation key resolution failed: {e}", file=sys.stderr)
        return None


def _score_attachment(att_key: str, zotero_dir: Path) -> tuple[int, int]:
    """Scores an attachment by text availability indicators.

    Uses only filesystem stat calls (no text extraction) for speed.
    Higher scores indicate better expected text quality.

    Args:
        att_key: The 8-character Zotero key of the attachment.
        zotero_dir: Path to the Zotero data directory.

    Returns:
        Tuple of (quality_tier, size) for comparison. quality_tier:
        2 = has substantial .zotero-ft-cache, 1 = has PDF but no/empty
        cache, 0 = nothing usable found.
    """
    att_dir = zotero_dir / "storage" / att_key
    if not att_dir.exists():
        return (0, 0)

    cache = att_dir / ".zotero-ft-cache"
    if cache.exists():
        try:
            cache_size = cache.stat().st_size
            if cache_size > 100:  # Non-trivial text content
                return (2, cache_size)
        except OSError:
            pass

    pdfs = list(att_dir.glob("*.pdf"))
    if pdfs:
        try:
            return (1, pdfs[0].stat().st_size)
        except OSError:
            return (1, 0)

    return (0, 0)


def _select_attachment(
    rows: list[tuple[str, str | None]],
    parent_key: str,
    zotero_dir: Path | None,
    source: str,
) -> str | None:
    """Picks the attachment most likely to yield good fulltext.

    PDFs are preferred over other attachments. When several candidates
    remain and zotero_dir is provided, each is scored by text availability
    (cache presence, file size); otherwise the first candidate wins.

    Args:
        rows: (attachment key, content type) pairs of the parent's
            attachments.
        parent_key: 8-character Zotero key of the parent item (for logging).
        zotero_dir: Path to the Zotero data directory for scoring.
        source: Label for the diagnostics ("API" or "SQLite").

    Returns:
        The selected attachment key, or None if rows is empty.
    """
    if not rows:
        return None

    pdf_keys = [key for key, ctype in rows if ctype == "application/pdf"]
    candidates = pdf_keys if pdf_keys else [key for key, _ in rows]

    if not zotero_dir or len(candidates) == 1:
        return candidates[0]

    # Score each candidate by text availability
    scored = [
        (_score_attachment(att_key, zotero_dir), att_key)
        for att_key in candidates
    ]
    scored.sort(reverse=True)

    # Log selection diagnostics
    tier_desc = {2: "ft-cache", 1: "PDF only", 0: "not found"}
    print(
        f"Attachment selection ({source}): {len(scored)} candidates "
        f"for {parent_key}",
        file=sys.stderr,
    )
    for score, att_key in scored:
        tier, size = score
        label = " [SELECTED]" if att_key == scored[0][1] else ""
        print(
            f"  {att_key}: tier={tier} "
            f"({tier_desc.get(tier, '?')}), "
            f"size={size}{label}",
            file=sys.stderr,
        )

    return scored[0][1]


def resolve_attachment_key_api(
    parent_key: str, zotero_dir: Path | None = None
) -> str | None:
    """Finds the best attachment key for a parent item via the REST API.

    Args:
        parent_key: 8-character Zotero key of the parent item.
        zotero_dir: Path to the Zotero data directory for scoring.

    Returns:
        The best attachment's Zotero key, or None if not found.
    """
    url = (
        f"http://{ZOTERO_HOST}:{ZOTERO_PORT}"
        f"/api/users/0/items/{parent_key}/children?format=json"
    )
    try:
        with urllib.request.urlopen(url, timeout=5) as response:
            children = json.loads(response.read().decode("utf-8"))
    except Exception as e:
        print(f"REST API attachment lookup failed: {e}", file=sys.stderr)
        return None

    rows = [
        (child.get("key"), child.get("data", {}).get("contentType"))
        for child in children
        if child.get("data", {}).get("itemType") == "attachment"
    ]
    return _select_attachment(rows, parent_key, zotero_dir, "API")


def resolve_attachment_key(
    parent_key: str, sqlite_path: Path, zotero_dir: Path | None = None
) -> str | None:
    """Finds the best attachment key for a parent item via SQLite.

    Args:
        parent_key: 8-character Zotero key of the parent item.
        sqlite_path: Absolute path to the zotero.sqlite file.
        zotero_dir: Path to the Zotero data directory for scoring.
            If None, returns the first candidate found.

    Returns:
        The best attachment's Zotero key, or None if not found.
    """
    if not sqlite_path.exists():
        return None

    try:
        conn = _connect_readonly(sqlite_path)
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT att_item.key, att.contentType
            FROM items i
            JOIN itemAttachments att ON i.itemID = att.parentItemID
            JOIN items att_item ON att.itemID = att_item.itemID
            WHERE i.key = ?
            """,
            (parent_key,),
        )
        rows = cursor.fetchall()
        conn.close()
    except Exception as e:
        print(f"Attachment key lookup failed: {e}", file=sys.stderr)
        return None

    return _select_attachment(rows, parent_key, zotero_dir, "SQLite")


def _resolve_key(identifier: str, sqlite_path: Path, api_active: bool) -> str:
    """Resolves any identifier (Zotero key or citation key) to a Zotero key.

    Tries the REST API first when it is running (it sees every item at
    once), then SQLite.

    Args:
        identifier: A Zotero key or citation key.
        sqlite_path: Path to the zotero.sqlite file.
        api_active: Whether the Zotero Local REST API is reachable.

    Returns:
        The resolved Zotero key.

    Raises:
        SystemExit: If the citation key cannot be resolved.
    """
    if _is_valid_zotero_key(identifier):
        return identifier

    resolved = None
    if api_active:
        resolved = resolve_citation_key_api(identifier)
    if not resolved:
        resolved = resolve_citation_key(identifier, sqlite_path)
    if resolved:
        return resolved

    print(
        f"Could not resolve citation key: {identifier}",
        file=sys.stderr,
    )
    sys.exit(1)


def get_status(zotero_dir: Path, sqlite_path: Path) -> dict:
    """Returns status information about the Zotero environment.

    Args:
        zotero_dir: Path to the Zotero data directory.
        sqlite_path: Path to the zotero.sqlite file.

    Returns:
        Dict with rest_api, zotero_running, sqlite, zotero_dir, item_count,
        attachment_count. ``zotero_running`` true with ``rest_api`` false
        means the Local API is switched off in Zotero's settings.
    """
    api_running = is_api_running()
    sqlite_exists = sqlite_path.exists()

    item_count = 0
    attachment_count = 0

    if sqlite_exists:
        try:
            conn = _connect_readonly(sqlite_path)
            cursor = conn.cursor()
            cursor.execute(
                f"SELECT COUNT(*) FROM items i WHERE {LIBRARY_ENTRY_SQL}"
            )
            item_count = cursor.fetchone()[0]
            cursor.execute(
                "SELECT COUNT(*) FROM itemAttachments",
            )
            attachment_count = cursor.fetchone()[0]
            conn.close()
        except Exception as e:
            print(f"SQLite status query failed: {e}", file=sys.stderr)

    return {
        "rest_api": api_running,
        "zotero_running": api_running or is_zotero_running(),
        "sqlite": sqlite_exists,
        "zotero_dir": str(zotero_dir),
        "item_count": item_count,
        "attachment_count": attachment_count,
    }


def main() -> None:
    """CLI entry point for search, metadata, fulltext retrieval, and status."""
    parser = argparse.ArgumentParser(
        description="Zotero local read — search, metadata, fulltext, status."
    )
    parser.add_argument(
        "--zotero-dir",
        type=Path,
        default=None,
        help="Path to Zotero data directory (default: ~/Zotero)",
    )
    parser.add_argument(
        "--no-start",
        action="store_true",
        help="Never start Zotero, not even for --fulltext",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    # search command
    sp_search = subparsers.add_parser(
        "search", help="Search for literature items."
    )
    sp_search.add_argument(
        "query", type=str, help="Search query (author, title, year)"
    )
    sp_search.add_argument(
        "--limit", type=int, default=15, help="Max results (default: 15)"
    )
    sp_search.add_argument(
        "--fulltext",
        action="store_true",
        help=(
            "Search inside PDF/fulltext content (qmode=everything); "
            "starts Zotero if it is closed"
        ),
    )

    # get-text command
    sp_text = subparsers.add_parser(
        "get-text", help="Retrieve fulltext for an item."
    )
    sp_text.add_argument(
        "identifier",
        type=str,
        help="Zotero key (YVHV6XLI) or citation key (wessolly2014Baumstatik)",
    )

    # get-metadata command
    sp_meta = subparsers.add_parser(
        "get-metadata", help="Read full item metadata (local, no API key)."
    )
    sp_meta.add_argument(
        "identifier",
        type=str,
        help="Zotero key (YVHV6XLI) or citation key (wessolly2014Baumstatik)",
    )

    # status command
    subparsers.add_parser(
        "status", help="Check Zotero availability and library stats."
    )

    # start command
    subparsers.add_parser(
        "start",
        help="Start Zotero if it is closed and wait for its Local API.",
    )

    args = parser.parse_args()
    zotero_dir = args.zotero_dir or _default_zotero_dir()
    sqlite_path = zotero_dir / "zotero.sqlite"

    if args.command == "status":
        status = get_status(zotero_dir, sqlite_path)
        print(json.dumps(status, indent=2, ensure_ascii=False))
        return

    if args.command == "start":
        sys.exit(0 if ensure_api_running() else 1)

    # Only the fulltext search has no offline equivalent; everything else
    # works from SQLite and the storage folder, so Zotero stays closed.
    needs_api = args.command == "search" and args.fulltext
    if needs_api and not args.no_start:
        api_active = ensure_api_running()
    else:
        api_active = is_api_running()

    if args.command == "search":
        if api_active:
            results = search_api(
                args.query, limit=args.limit, fulltext=args.fulltext
            )
        else:
            if args.fulltext:
                print(
                    "Warning: --fulltext needs Zotero's Local API, which is "
                    "not reachable. Falling back to title/creator/year "
                    "search via SQLite — content matches are missing.",
                    file=sys.stderr,
                )
            results = search_sqlite(args.query, sqlite_path, limit=args.limit)
        print(json.dumps(results, indent=2, ensure_ascii=False))

    elif args.command == "get-text":
        parent_key = _resolve_key(args.identifier, sqlite_path, api_active)

        # Find attachment key — score candidates when multiple exist
        attachment_key = None
        if api_active:
            attachment_key = resolve_attachment_key_api(parent_key, zotero_dir)
        if not attachment_key:
            attachment_key = resolve_attachment_key(
                parent_key, sqlite_path, zotero_dir
            )
        if not attachment_key:
            attachment_key = parent_key

        text = None
        if api_active:
            text = get_text_api(attachment_key)
        if not text:
            text = get_text_local(attachment_key, zotero_dir)

        if text:
            print(text)
        else:
            print(
                f"Could not retrieve fulltext for '{args.identifier}' "
                f"(attachment key: '{attachment_key}'). "
                f"Try using the agent's view_file tool on the PDF directly.",
                file=sys.stderr,
            )
            sys.exit(1)

    elif args.command == "get-metadata":
        parent_key = _resolve_key(args.identifier, sqlite_path, api_active)

        metadata = None
        if api_active:
            metadata = get_metadata_api(parent_key)
        if not metadata:
            metadata = get_metadata_sqlite(parent_key, sqlite_path)

        if metadata:
            print(json.dumps(metadata, indent=2, ensure_ascii=False))
        else:
            print(
                f"Could not read metadata for '{args.identifier}'.",
                file=sys.stderr,
            )
            sys.exit(1)


if __name__ == "__main__":
    try:
        main()
    except BrokenPipeError:
        # Python flushes standard streams on exit; redirect to avoid traceback on exit
        import os
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, sys.stdout.fileno())
        sys.exit(0)



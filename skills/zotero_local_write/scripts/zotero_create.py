#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Zotero Local Write — create one item with its PDF in the local library.

Zotero's Local REST API is read-only. New items reach the library through the
connector endpoints of the running Zotero desktop app, the same ones the
browser extension uses: ``/connector/saveItems`` creates the item and
``/connector/saveAttachment`` stores the PDF as an imported file in
``~/Zotero/storage``. Zotero's own file sync then carries it, whether it syncs
files to zotero.org or to WebDAV. A Web API upload would not reach a WebDAV
library, which is why files never go through the Web API here.

The connector saves into the collection selected in the Zotero window. A
collection named in the request is applied within the same save session
through ``/connector/updateSession``, as the browser extension's collection
picker does; Zotero then shows that collection in its window. No Web API
call and no credential is needed.

Usage:
    uv run zotero_create.py target
    uv run zotero_create.py check REQUEST.json
    uv run zotero_create.py create REQUEST.json            # dry run
    uv run zotero_create.py create REQUEST.json --apply    # writes
"""

from __future__ import annotations

import argparse
import json
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

LOCAL = "http://127.0.0.1:23119"
CONNECTOR_API_VERSION = "3"
PDF_MAGIC = b"%PDF-"
#: Fields the connector payload never carries. ``collections`` is applied
#: through the Web API; the rest are set by Zotero.
SERVER_FIELDS = {"key", "version", "dateAdded", "dateModified", "relations",
                 "collections", "citationKey", "parentItem", "deleted"}
#: Identifiers that make two items the same work.
ID_FIELDS = ("DOI", "ISBN", "reportNumber", "number")


class RequestError(ValueError):
    """The request file is not a valid create request."""


# ---------------------------------------------------------------- pure parts


def load_request(path: Path) -> dict:
    """Reads and validates a create request.

    A request holds exactly one item and at most one PDF:
    ``{"item": {...Zotero item JSON...}, "pdf": "/path/file.pdf",
    "pdf_url": "https://source/of/the.pdf"}``.

    Args:
        path: The JSON request file.

    Returns:
        The request with ``pdf`` as an absolute path string, if given.

    Raises:
        RequestError: If the request is malformed or the PDF is not a PDF.
    """
    try:
        request = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        raise RequestError(f"cannot read {path}: {e}") from e
    if not isinstance(request, dict) or not isinstance(request.get("item"), dict):
        raise RequestError("the request needs one object under 'item'")
    unknown = set(request) - {"item", "pdf", "pdf_url"}
    if unknown:
        raise RequestError(f"unknown keys in the request: {sorted(unknown)}")
    item = request["item"]
    for field in ("itemType", "title"):
        if not str(item.get(field) or "").strip():
            raise RequestError(f"item.{field} is required")
    if item["itemType"] in ("attachment", "note", "annotation"):
        raise RequestError("create makes regular items; attachments come with 'pdf'")
    for creator in item.get("creators", []):
        if "creatorType" not in creator or not (creator.get("lastName") or creator.get("name")):
            raise RequestError(f"creator without creatorType or name: {creator}")
    collections = item.get("collections", [])
    if not all(isinstance(c, str) and len(c) == 8 for c in collections):
        raise RequestError("item.collections must be a list of 8-character keys")
    if len(collections) > 1:
        raise RequestError("item.collections may name one collection; add more by hand")
    if "pdf" in request:
        pdf = Path(request["pdf"]).expanduser().resolve()
        if not pdf.is_file():
            raise RequestError(f"PDF not found: {pdf}")
        with pdf.open("rb") as f:
            if f.read(len(PDF_MAGIC)) != PDF_MAGIC:
                raise RequestError(f"not a PDF: {pdf}")
        request["pdf"] = str(pdf)
    elif "pdf_url" in request:
        raise RequestError("'pdf_url' only names the source of a 'pdf'")
    return request


def connector_item(item: dict, connector_key: str) -> dict:
    """Turns Zotero item JSON into the item format the connector saves.

    Args:
        item: Zotero item JSON as ``zotero_update.py read`` prints it.
        connector_key: The session-local id that the attachment refers to.

    Returns:
        The item for ``/connector/saveItems``: no server fields, empty
        values dropped, tags as plain strings, organisations as one-field
        creators.
    """
    out: dict = {"id": connector_key}
    for field, value in item.items():
        if field in SERVER_FIELDS or value in (None, "", [], {}):
            continue
        if field == "tags":
            out["tags"] = [t["tag"] if isinstance(t, dict) else str(t) for t in value]
        elif field == "creators":
            out["creators"] = [_connector_creator(c) for c in value]
        else:
            out[field] = value
    return out


def _connector_creator(creator: dict) -> dict:
    """Maps one creator; a single ``name`` becomes a one-field creator."""
    if creator.get("name"):
        return {"lastName": creator["name"], "fieldMode": 1,
                "creatorType": creator["creatorType"]}
    return {k: creator[k] for k in ("firstName", "lastName", "creatorType") if creator.get(k)}


def find_duplicates(item: dict, candidates: list[dict]) -> list[dict]:
    """Finds library items that are the same work as ``item``.

    Same work means: the same title (case and spacing ignored), or the same
    value in one of DOI, ISBN, report number or number.

    Args:
        item: The item to be created.
        candidates: Item data of library items, as the Local API returns it.

    Returns:
        ``[{key, title, reason}]`` for each match.
    """
    def norm(s: object) -> str:
        return " ".join(str(s or "").casefold().split())

    title = norm(item.get("title"))
    hits = []
    for cand in candidates:
        if cand.get("itemType") in ("attachment", "note", "annotation"):
            continue
        reasons = []
        if title and norm(cand.get("title")) == title:
            reasons.append("same title")
        for field in ID_FIELDS:
            if norm(item.get(field)) and norm(item.get(field)) == norm(cand.get(field)):
                reasons.append(f"same {field}")
        if reasons:
            hits.append({"key": cand.get("key"), "title": cand.get("title"),
                         "reason": ", ".join(reasons)})
    return hits


def collection_paths(targets: list[dict]) -> dict[str, list[str]]:
    """Maps each collection target of the connector to its path of names.

    ``/connector/getSelectedCollection`` lists libraries (level 0) and their
    collections in tree order with a level, but without collection keys.

    Args:
        targets: The ``targets`` list of that endpoint.

    Returns:
        ``{tree view id: [library, collection, ..., collection]}`` for every
        collection (ids starting with ``C``).
    """
    stack: list[str] = []
    paths: dict[str, list[str]] = {}
    for target in targets:
        level = int(target.get("level", 0))
        stack[level:] = [target["name"]]
        if str(target["id"]).startswith("C"):
            paths[target["id"]] = list(stack)
    return paths


def tree_view_id(path: list[str], paths: dict[str, list[str]]) -> str:
    """Finds the one tree view id whose path of names equals ``path``.

    Raises:
        LookupError: If no collection or more than one has that path.
    """
    hits = [tid for tid, p in paths.items() if p == path]
    if len(hits) != 1:
        raise LookupError(f"{len(hits)} collections at {' / '.join(path)}")
    return hits[0]


def search_terms(item: dict) -> list[str]:
    """The quick-search terms that find possible duplicates of ``item``."""
    terms = [str(item["title"])]
    terms += [str(item[f]) for f in ID_FIELDS if item.get(f)]
    return terms


# ---------------------------------------------------------------- local Zotero


def _http(method: str, path: str, *, body: bytes | None = None,
          headers: dict | None = None, timeout: float = 60) -> tuple[int, bytes]:
    """Sends one request to the running Zotero app."""
    req = urllib.request.Request(LOCAL + path, data=body, method=method,
                                 headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except urllib.error.URLError as e:
        print(f"Error: Zotero is not reachable at {LOCAL} ({e.reason}). "
              "Start Zotero first.", file=sys.stderr)
        sys.exit(1)


def save_target() -> dict:
    """Returns the library and collection the connector saves into."""
    status, body = _http("POST", "/connector/getSelectedCollection",
                         body=b"{}", headers={"Content-Type": "application/json"})
    if status != 200:
        print(f"Error: getSelectedCollection answered {status}", file=sys.stderr)
        sys.exit(1)
    data = json.loads(body)
    return {k: data.get(k) for k in ("libraryName", "name", "id", "editable", "filesEditable")}


def local_candidates(item: dict) -> list[dict]:
    """Items of the local library that a quick search finds for ``item``."""
    seen: dict[str, dict] = {}
    for term in search_terms(item):
        q = urllib.parse.quote(term[:120])
        status, body = _http("GET", f"/api/users/0/items?q={q}&qmode=everything&format=json&limit=50")
        if status != 200:
            print(f"Error: Local API search answered {status}. Is the Local API "
                  "enabled in Zotero's settings?", file=sys.stderr)
            sys.exit(1)
        for entry in json.loads(body):
            seen[entry["key"]] = entry["data"]
    return list(seen.values())


def _new_item_key(item: dict, before: set[str]) -> str | None:
    """Finds the key of the item just created, by title, among new keys."""
    for _ in range(20):
        for cand in local_candidates(item):
            if cand["key"] not in before and find_duplicates(item, [cand]):
                return cand["key"]
        time.sleep(0.5)
    return None


def collection_path(key: str) -> list[str]:
    """The path of names of a collection, from the library down, via the Local API."""
    names: list[str] = []
    library = None
    while key:
        status, body = _http("GET", f"/api/users/0/collections/{key}?format=json")
        if status != 200:
            raise LookupError(f"collection {key} not found ({status})")
        entry = json.loads(body)
        names.insert(0, entry["data"]["name"])
        library = entry.get("library", {}).get("name")
        key = entry["data"].get("parentCollection") or ""
    return [library or "My Library", *names]


def target_for(key: str) -> str:
    """The connector's tree view id for a collection key."""
    status, body = _http("POST", "/connector/getSelectedCollection",
                         body=b"{}", headers={"Content-Type": "application/json"})
    if status != 200:
        raise LookupError(f"getSelectedCollection answered {status}")
    targets = json.loads(body)["targets"]
    path = collection_path(key)
    paths = collection_paths(targets)
    # The Local API names the user library by the account; the connector calls it by its label.
    libraries = {p[0] for p in paths.values()}
    if path[0] not in libraries and len(libraries) == 1:
        path[0] = next(iter(libraries))
    return tree_view_id(path, paths)


# ---------------------------------------------------------------- commands


def plan(request: dict) -> dict:
    """Everything a person needs to approve a create: target, item, duplicates."""
    item = request["item"]
    return {
        "target": save_target(),
        "item": connector_item(item, "item-1"),
        "collection": item.get("collections", [None])[0] if item.get("collections") else None,
        "pdf": request.get("pdf"),
        "pdf_bytes": Path(request["pdf"]).stat().st_size if request.get("pdf") else None,
        "pdf_url": request.get("pdf_url"),
        "duplicates": find_duplicates(item, local_candidates(item)),
    }


def cmd_check(path: Path, apply: bool, allow_duplicate: bool) -> None:
    """Prints the plan; with ``apply`` creates the item and attaches the PDF."""
    try:
        request = load_request(path)
    except RequestError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)
    p = plan(request)
    if not apply:
        print(json.dumps({"status": "dry-run", **p}, indent=2, ensure_ascii=False))
        return
    if p["duplicates"] and not allow_duplicate:
        print(json.dumps({"status": "refused", "reason": "possible duplicate",
                          "duplicates": p["duplicates"]}, indent=2, ensure_ascii=False))
        sys.exit(2)
    if not p["target"]["editable"] or (request.get("pdf") and not p["target"]["filesEditable"]):
        print("Error: the selected library or its files are not editable.", file=sys.stderr)
        sys.exit(1)

    item = request["item"]
    target = None
    if item.get("collections"):
        try:
            target = target_for(item["collections"][0])
        except LookupError as e:
            print(f"Error: {e}", file=sys.stderr)
            sys.exit(1)
    before = {c["key"] for c in local_candidates(item)}
    session = "agent-" + secrets.token_hex(6)
    payload = {"sessionID": session, "uri": request.get("pdf_url") or item.get("url") or "",
               "items": [connector_item(item, "item-1")]}
    status, body = _http("POST", "/connector/saveItems",
                         body=json.dumps(payload).encode(),
                         headers={"Content-Type": "application/json",
                                  "X-Zotero-Connector-API-Version": CONNECTOR_API_VERSION})
    if status != 201:
        print(f"Error: saveItems answered {status}: {body[:300]!r}", file=sys.stderr)
        sys.exit(1)

    attached = None
    if request.get("pdf"):
        pdf = Path(request["pdf"])
        meta = {"sessionID": session, "parentItemID": "item-1",
                "title": "Full Text PDF", "url": request.get("pdf_url") or ""}
        status, body = _http("POST", "/connector/saveAttachment?sessionID=" + session,
                             body=pdf.read_bytes(),
                             headers={"Content-Type": "application/pdf",
                                      "X-Metadata": json.dumps(meta),
                                      "X-Zotero-Connector-API-Version": CONNECTOR_API_VERSION},
                             timeout=300)
        attached = status == 201
        if not attached:
            print(f"Warning: saveAttachment answered {status}: {body[:300]!r}", file=sys.stderr)

    collection = "none requested"
    if target:
        status, body = _http("POST", "/connector/updateSession",
                             body=json.dumps({"sessionID": session, "target": target}).encode(),
                             headers={"Content-Type": "application/json"})
        collection = "set" if status == 200 else f"not set ({status}: {body[:200]!r})"
    key = _new_item_key(item, before)
    print(json.dumps({"status": "created", "key": key, "session": session,
                      "pdf_attached": attached, "collection": collection},
                     indent=2, ensure_ascii=False))


def main() -> None:
    """CLI entry point for creating one Zotero item with its PDF."""
    parser = argparse.ArgumentParser(description="Create one Zotero item with its PDF.")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("target", help="Show where the connector saves.")
    sp = sub.add_parser("check", help="Validate a request and show the plan.")
    sp.add_argument("request", type=Path)
    sp = sub.add_parser("create", help="Create the item (dry run without --apply).")
    sp.add_argument("request", type=Path)
    sp.add_argument("--apply", action="store_true", help="Write; only after approval.")
    sp.add_argument("--allow-duplicate", action="store_true",
                    help="Create even when a possible duplicate exists.")
    args = parser.parse_args()
    if args.command == "target":
        print(json.dumps(save_target(), indent=2, ensure_ascii=False))
    elif args.command == "check":
        cmd_check(args.request, apply=False, allow_duplicate=False)
    else:
        cmd_check(args.request, apply=args.apply, allow_duplicate=args.allow_duplicate)


if __name__ == "__main__":
    main()

---
name: zotero_local_write
description: >-
  Correct metadata for a single Zotero item via the Zotero Web API, or create
  one new item with its PDF through the running Zotero app. Use when the user
  asks to fix, update, or correct Zotero metadata (title, authors, date, DOI,
  etc.), or to add a source or a downloaded PDF to Zotero. Metadata
  corrections need a write session the user starts in a terminal
  (`zotero_session.py login`, the API key held in RAM for a few hours) and
  the running Zotero app; no key is stored in any file. Always shows a diff
  or a plan and waits for explicit user approval before writing.
  Trigger on: add to Zotero, in Zotero einpflegen, import PDF to Zotero, new Zotero item,
  Zotero fix, metadata correction, update Zotero, fix title, fix
  author, fix DOI, zotero-fix.
---

# Zotero Local Write

Controlled writes to a Zotero library, one item at a time: metadata
corrections through the Zotero Web API (`zotero_update.py`), and new items
with their PDF through the running Zotero app (`zotero_create.py`).

## Prerequisites

1.  **`uv`**: Read the `uv` skill and follow its setup instructions to ensure
    `uv` is installed and on PATH.
2.  **Zotero is running.** `zotero_update.py` reads the library ID from the
    app's local API (`localhost:23119`), `zotero_create.py` writes through
    its connector. Neither needs the ID configured anywhere.
3.  **A write session**, for `zotero_update.py` only — see below.

### The write session: the API key is asked for

The Web API key can change the whole library, so it is stored in no file:
not in `~/.env`, not in the repository. It lives in Bitwarden, and the user
starts a session in a terminal, from any directory:

```bash
uv run ~/.claude/skills/zotero_local_write/scripts/zotero_session.py login
```

`login` asks for the key without echo (paste it from the Bitwarden entry
"Zotero API key"), checks at zotero.org that it has write access, and keeps
it in `$XDG_RUNTIME_DIR/zotero_agent_skill/api_key` — RAM, mode 0600 — for
three hours (`--hours N`, at most eight). A user timer deletes it then, also
after a suspend; a reboot or logout empties the tmpfs before that;
`zotero_session.py logout` ends it at once, and `status` says whether a
session is active. Zotero has no session token, so what is kept is the key
itself; it is created at https://www.zotero.org/settings/keys with "Allow
write access".

An agent's shell has no terminal, so an agent cannot log in: `login` refuses
there. When `zotero_update.py` reports that no session is active, give the
user the login command above and wait. Do NOT ask the user to paste the key
into the chat, and **NEVER** read, print or copy the session file (no `cat`,
`grep`, `echo` on it): the key must stay out of the agent's context.

## Structure of the Skill Folder

-   `SKILL.md` — This file
-   `scripts/zotero_update.py` — CLI tool (read, update)
-   `scripts/zotero_session.py` — CLI tool (login, logout, status): the API key in RAM
-   `scripts/zotero_create.py` — CLI tool (target, check, create): a new item with its PDF
-   `references/web-api-reference.md` — Zotero Web API field reference

## Core Rules

-   🚨 **ONE item per invocation** — never batch-update multiple items.
-   🚨 **NEVER use `delete_item()`** — only `update_item()` is permitted.
-   🚨 **NEVER modify existing attachments or files.** `zotero_update.py`
    changes metadata fields only; `zotero_create.py` adds one new PDF to the
    one new item it creates, and nothing else.
-   🚨 **ALWAYS show the diff and WAIT for explicit user approval** before
    writing.
-   **No fabrication**: Never invent metadata values. Extract correct data from
    the actual document using the `zotero_local_read` skill's `get-text` command.

## CLI Usage

```bash
uv run scripts/zotero_update.py <command> [args]
```

All commands are run from **this skill's directory**.

### Commands

#### `read` — Read current metadata for an item

```bash
uv run scripts/zotero_update.py read "ZOTERO_KEY"
```

**Arguments:**

-   `ZOTERO_KEY` (str, required) — The 8-character Zotero item key.

**Output:** JSON object with all Zotero metadata fields (title, creators, date,
DOI, tags, collections, etc.).

**Recipes:**
```bash
# Read and extract key fields
uv run scripts/zotero_update.py read "P3XQNZ6V" | jq '{title, date, DOI, creators: [.creators[] | "\(.firstName) \(.lastName)"]}'

# Read and show all tags
uv run scripts/zotero_update.py read "P3XQNZ6V" | jq '.tags'
```

---

#### `update` — Update a single metadata field (REQUIRES USER APPROVAL)

```bash
uv run scripts/zotero_update.py update "ZOTERO_KEY" --field FIELD --value "NEW_VALUE"
```

**Arguments:**

-   `ZOTERO_KEY` (str, required) — The 8-character Zotero item key.
-   `--field FIELD` (str, required) — Metadata field name. Supported fields:
    `title`, `date`, `DOI`, `abstractNote`, `url`, `volume`, `issue`, `pages`,
    `publisher`, `place`, `language`, `ISBN`, `ISSN`, `series`, `edition`,
    `numPages`, `shortTitle`, `archive`, `archiveLocation`, `rights`, `extra`,
    `creators`, `tags`.
-   `--value "VALUE"` (str, required) — New value. For complex fields
    (`creators`, `tags`), pass valid JSON.

**Output:** JSON confirmation with old and new values:

```json
{
  "status": "updated",
  "key": "P3XQNZ6V",
  "field": "title",
  "old_value": "Manual of tree statics...",
  "new_value": "Manual of Tree Statics and Tree Inspection"
}
```

**Recipes:**
```bash
# Update a simple text field
uv run scripts/zotero_update.py update "P3XQNZ6V" --field title --value "Manual of Tree Statics and Tree Inspection"

# Update creators (JSON format)
uv run scripts/zotero_update.py update "P3XQNZ6V" --field creators --value '[{"creatorType": "author", "firstName": "Lothar", "lastName": "Wessolly"}, {"creatorType": "author", "firstName": "Martin", "lastName": "Erb"}]'

# Add a DOI
uv run scripts/zotero_update.py update "P3XQNZ6V" --field DOI --value "10.1234/example"
```

---

## Creating a new item with its PDF

The Local REST API is read-only, and a Web API upload never reaches a
library whose files sync over WebDAV. `zotero_create.py` therefore writes
through the connector endpoints of the running Zotero app, the same ones the
browser extension uses: `/connector/saveItems` creates the item,
`/connector/saveAttachment` stores the PDF as an imported file in
`~/Zotero/storage`, and Zotero's own sync carries both. Zotero must be
running (`zotero_local_read`'s `start` command opens it).

The connector saves into the library or collection **selected in the Zotero
window**. A collection named in the request (one at most) is applied in the
same save session through `/connector/updateSession`, as the browser
extension's collection picker does, and Zotero then shows that collection
in its window. Creating needs no Web API credential.

### The request file

One item per file, in the Zotero item JSON that `zotero_update.py read`
prints. Server fields (`key`, `version`, dates, `citationKey`) are ignored;
Better BibTeX makes the citation key.

```json
{
  "item": {
    "itemType": "report",
    "title": "OGC SensorThings API 2.0",
    "creators": [{"creatorType": "editor", "firstName": "Hylke", "lastName": "van der Schaaf"}],
    "date": "2026-11-04",
    "institution": "Open Geospatial Consortium",
    "reportNumber": "OGC 23-019",
    "reportType": "Implementation Standard",
    "url": "https://docs.ogc.org/is/23-019/23-019.html",
    "language": "en",
    "tags": [{"tag": "standard"}, {"tag": "ogc"}],
    "collections": ["HJMFGST7"]
  },
  "pdf": "~/Downloads/23-019.pdf",
  "pdf_url": "https://docs.ogc.org/is/23-019/23-019.pdf"
}
```

A creator without a first name, such as an organisation, is
`{"creatorType": "author", "name": "Open Geospatial Consortium"}`.

### Commands

```bash
uv run scripts/zotero_create.py target                        # where the connector saves
uv run scripts/zotero_create.py check REQUEST.json            # validate, find duplicates
uv run scripts/zotero_create.py create REQUEST.json           # dry run, same as check
uv run scripts/zotero_create.py create REQUEST.json --apply   # write, after approval
```

`check` and the dry run print the save target, the item as it will be
saved, the PDF with its size, and every library item with the same title or
the same DOI, ISBN or report number. `--apply` refuses with exit code 2 when
such a duplicate exists; `--allow-duplicate` overrides that only on the
user's word. It prints the new item's key, the session id, the PDF state,
and whether the collection was set.

The PDF state comes from the item's children in the Local API, not from the
HTTP status of `saveAttachment`. `--apply` sends the PDF, looks for it for up
to 15 s, and sends it again (three times at most) only while the children
show no PDF:

| `pdf_attached` | Meaning | What to do |
|---|---|---|
| `true` | A PDF attachment was seen; its key is in `attachments` | Nothing |
| `false` | The children were read and hold no PDF | Attach the PDF by hand in Zotero, as `pdf_note` says |
| `null` | Could not be checked (key not found, Local API failed) | Look at the item; attach by hand only if it has no PDF |

The attachment's `url` is `pdf_url`, else the item's `url`, else the local
file as a `file://` URI. Zotero 10 refuses an empty `url` in
`importFromNetworkStream` and the connector answers that with HTTP 500.

### Workflow for a new item

1.  **Take the metadata from the document itself**, never from memory or a
    search snippet: `pdftotext -l 3 FILE.pdf -` for the title page.
2.  **Check the library's conventions** for the same kind of source: read a
    sibling item with `zotero_update.py read` and follow its item type,
    fields, tags and collection.
3.  **Write the request file** in a scratch folder, not in the repository.
4.  **Run `check`**, and show the user one table per item: every field, the
    PDF, the target, the collections and any duplicate.
5.  **STOP — wait for explicit approval.** One approval may cover a reviewed
    list of items; each item still gets its own `create --apply` call.
6.  **Apply, then verify** with `zotero_local_read`'s `get-metadata` on the
    printed key: fields, the PDF attachment and the citation key. When
    `pdf_attached` is not `true`, tell the user plainly which PDF must be
    attached to which item by hand; never re-run `create` for it.

## Mandatory Workflow for corrections

When correcting metadata, agents MUST follow this exact workflow:

### 1. Read Current Metadata

```bash
uv run scripts/zotero_update.py read "ZOTERO_KEY" | jq '{title, date, DOI, creators, publisher, ISBN}'
```

Display all fields to the user in a readable table.

### 2. Read the Source Document

Use the `zotero_local_read` skill to extract correct metadata from the actual
document (title page, DOI, authors, year, journal):

```bash
uv run /path/to/zotero_local_read/scripts/zotero_search.py get-text "ZOTERO_KEY" | head -500
```

### 3. Show a Diff

Compare current Zotero metadata vs. proposed corrections:

```
Field        | Current (Zotero)       | Proposed (from source)
-------------|------------------------|------------------------
title        | "Grundlagen der KS..." | "Grundlagen der Kronensicherung..."
date         | 2019                   | 2019 ✓
creators[0]  | Detter, A.             | Detter, Andreas
DOI          | (empty)                | 10.xxxx/example
```

### 4. STOP — Wait for User Approval

Do NOT proceed without explicit user approval.

### 5. Apply and Verify

```bash
# Apply the correction
uv run scripts/zotero_update.py update "KEY" --field title --value "Grundlagen der Kronensicherung..."

# Verify the change
uv run scripts/zotero_update.py read "KEY" | jq '{title}'
```

Remind the user to **sync Zotero** (`Ctrl+Shift+S` or green sync button)
so the Local API reflects the changes.

## Error Handling

| Situation | Behavior | Action |
|---|---|---|
| No write session (never logged in, expired, reboot) | Exit code 1, error on stderr names the login command | Give the user the command, wait for the login |
| Zotero not running | Exit code 1, "Zotero is not running" on stderr | Start Zotero (`zotero_local_read` does it), retry |
| Key rejected (403 "Invalid key") | Exit code 1, pyzotero exception | The key was revoked: user logs in again with a valid one |
| Item key not found (404) | Exit code 1, pyzotero exception | Verify key with `search` first |
| Network error | Exit code 1, pyzotero exception | Check internet connection |
| Version conflict (412) | Exit code 1, pyzotero exception | Re-read item and retry |
| Invalid JSON for complex field | Exit code 1, parse error | Fix JSON syntax in `--value` |

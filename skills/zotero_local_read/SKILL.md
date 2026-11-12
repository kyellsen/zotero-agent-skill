---
name: zotero_local_read
description: >-
  Search and retrieve fulltext from a local Zotero library. Use when the user
  asks to find references, search for papers by author/title/year, read PDF
  content, or extract text from Zotero items. Supports REST API (Zotero
  running), SQLite fallback (offline), and filesystem cache access. Trigger on:
  Zotero, literature search, reference lookup, citation key, fulltext, paper,
  PDF content, BibTeX key, bibliography.
---

# Zotero Local Read

Read-only search, metadata, and fulltext retrieval from a local Zotero library.

## Prerequisites

1.  **`uv`**: Read the `uv` skill and follow its setup instructions to ensure
    `uv` is installed and on PATH.
2.  **Zotero data directory**: `~/Zotero/` must exist with `zotero.sqlite` and
    `storage/` subdirectory. Override with `--zotero-dir` if non-standard.
3.  **`pdftotext`** (optional): Install `poppler-utils` for PDF text extraction
    fallback. Not required if Zotero's fulltext cache (`.zotero-ft-cache`) is
    populated.

## Structure of the Skill Folder

-   `SKILL.md` — This file
-   `scripts/zotero_search.py` — CLI tool (search, get-text, get-metadata, status, start)
-   `references/api-recipes.md` — Direct curl and sqlite3 recipes for advanced queries

## Core Rules

-   🚨 **READ-ONLY**: NEVER write to, modify, or delete any file in the Zotero
    storage directory or database.
-   **SQLite safety**: NEVER open `~/Zotero/zotero.sqlite` read-write, and
    never with plain `?mode=ro` either — while Zotero runs that fails with
    "database is locked", and when it does not, SQLite creates `-shm` files
    in the Zotero directory.
-   **SQLite freshness**: `?mode=ro&immutable=1` is safe but **blind to every
    item added or edited since Zotero's last checkpoint** — those writes sit
    in `zotero.sqlite-wal`, which `immutable=1` ignores, and Zotero may go
    days without checkpointing. Prefer the REST API while Zotero runs. For
    SQLite, the CLI handles this; for direct queries follow the snapshot
    recipe in `references/api-recipes.md`.
-   **Prefer the CLI** (`scripts/zotero_search.py`) for standard operations.
    For advanced queries not covered by the CLI, use the direct API recipes
    in `references/api-recipes.md`.
-   **JSON processing**: Use `jq` to filter and transform JSON output to prevent
    context overflow.
-   **Citation output**: Always return the `citationKey` field alongside results
    so the user can reference sources in their documents (e.g. `@citationKey`).
-   **No fabrication**: Never invent Zotero keys or citation keys. Use `search`
    to look them up. Report empty results accurately.

## Context Management

-   **Slim fulltext output**: Fulltext can be 100k+ characters. Always pipe
    through `head -500` for preview, or use `grep -i "KEYWORD"` to extract
    relevant passages. Never read raw fulltext into context without truncation.
-   **Limit search results**: Use `--limit 10` for overview queries. Only
    increase when explicitly searching for completeness.
-   **Filter early**: Use `jq` to extract only needed fields before reading
    JSON into context (e.g. `jq '.[] | {key, title, citationKey}'`).
-   **Search termination**: If 3 varied search queries return no results,
    conclude that no items match rather than continuing to iterate.

## CLI Usage

```bash
uv run scripts/zotero_search.py <command> [args]
```

All commands are run from **this skill's directory**.

### Commands

#### `search` — Find items by author, title, year, or keyword

```bash
uv run scripts/zotero_search.py search "QUERY" [--limit N] [--fulltext] [--zotero-dir PATH]
```

**Arguments:**

-   `QUERY` (str, required) — Search term (author name, title fragment, year).
-   `--limit N` (int, default 15) — Maximum number of results.
-   `--fulltext` (flag) — Search inside PDF/document content instead of
    title/creator/year. Needs Zotero's Local API: if Zotero is closed, the
    CLI starts it and waits up to 45 s (progress on stderr). Only if that
    fails does it fall back to title/creator/year via SQLite, with a warning.
-   `--no-start` (global flag, before the command) — Never start Zotero.
-   `--zotero-dir PATH` (Path, optional) — Override Zotero data directory.

**Output:** JSON array of matching items:

```json
[
  {
    "key": "P3XQNZ6V",
    "title": "Manual of tree statics and tree inspection",
    "citationKey": "wessolly2016ManualTreeStatics",
    "creators": "Wessolly, Erb",
    "date": "2016",
    "attachmentKey": "QMZB6VWH"
  }
]
```

**Recipes:**
```bash
# Basic search — slim output
uv run scripts/zotero_search.py search "Wessolly" | jq '.[] | {key, title, citationKey}'

# Search INSIDE document content (PDFs, HTML snapshots)
uv run scripts/zotero_search.py search "Windlast" --fulltext --limit 20

# Search with higher limit
uv run scripts/zotero_search.py search "Kronensicherung" --limit 30
```

---

#### `get-text` — Retrieve fulltext for an item

```bash
uv run scripts/zotero_search.py get-text "KEY_OR_CITATION_KEY" [--zotero-dir PATH]
```

**Arguments:**

-   `KEY_OR_CITATION_KEY` (str, required) — Either an 8-char Zotero key
    (`YVHV6XLI`) or a Better BibTeX citation key (`wessolly2014Baumstatik`).
    Citation keys are resolved via the REST API (exact `citationKey` match),
    falling back to SQLite.
-   `--zotero-dir PATH` (Path, optional) — Override Zotero data directory.

**Output:** Plain text on stdout. Can be very large (100k+ chars for books).

**Fulltext priority chain:**
1. REST API `/fulltext` endpoint (Zotero running, item indexed)
2. `.zotero-ft-cache` plaintext file (fastest offline method)
3. `pdftotext` extraction from PDF (requires `poppler-utils`)
4. HTML snapshot text extraction (for web page snapshots)

If all methods fail, exit code 1 with diagnostic on stderr. In this case, use
the agent's `view_file` tool directly on the PDF for built-in OCR.

**Recipes:**
```bash
# Preview first 500 lines (ALWAYS do this first)
uv run scripts/zotero_search.py get-text "YVHV6XLI" | head -500

# Search for specific content within a document
uv run scripts/zotero_search.py get-text "wessolly2014Baumstatik" | grep -i "kronensicherung" -A 5

# Search then get text for the first result
KEY=$(uv run scripts/zotero_search.py search "Wessolly" | jq -r '.[0].key')
uv run scripts/zotero_search.py get-text "$KEY" | head -500
```

---

#### `get-metadata` — Read full item metadata (local, no API key needed)

```bash
uv run scripts/zotero_search.py get-metadata "KEY_OR_CITATION_KEY" [--zotero-dir PATH]
```

**Arguments:**

-   `KEY_OR_CITATION_KEY` (str, required) — Zotero key or citation key.
-   `--zotero-dir PATH` (Path, optional) — Override Zotero data directory.

**Output:** JSON object with all metadata fields:

```json
{
  "key": "P3XQNZ6V",
  "itemType": "book",
  "title": "Manual of tree statics and tree inspection",
  "creators": [{"creatorType": "author", "firstName": "Lothar", "lastName": "Wessolly"}, ...],
  "date": "2016",
  "publisher": "Patzer Verlag",
  "ISBN": "978-3-87617-143-2",
  "citationKey": "wessolly2016ManualTreeStatics",
  "tags": [{"tag": "citable"}, ...],
  "attachments": [{"key": "QMZB6VWH", "contentType": "application/pdf", "path": "storage:...pdf"}]
}
```

**Recipes:**
```bash
# Get compact metadata
uv run scripts/zotero_search.py get-metadata "P3XQNZ6V" | jq '{title, date, DOI, citationKey, creators: [.creators[] | "\(.firstName) \(.lastName)"]}'

# Get metadata for a citation key
uv run scripts/zotero_search.py get-metadata "wessolly2016ManualTreeStatics"

# Find the PDF path for an item
uv run scripts/zotero_search.py get-metadata "P3XQNZ6V" | jq '.attachments[] | select(.contentType == "application/pdf") | .path'
```

---

#### `status` — Check Zotero availability and library stats

```bash
uv run scripts/zotero_search.py status [--zotero-dir PATH]
```

**Arguments:**

-   `--zotero-dir PATH` (Path, optional) — Override Zotero data directory.

**Output:** JSON object with availability info:

```json
{
  "rest_api": true,
  "zotero_running": true,
  "sqlite": true,
  "zotero_dir": "/home/user/Zotero",
  "item_count": 3600,
  "attachment_count": 4200
}
```

`zotero_running: true` with `rest_api: false` means the Local API is off in
Zotero's settings (Settings → Advanced → "Allow other applications on this
computer to communicate with Zotero"). Tell the user; do not work around it.

---

#### `start` — Start Zotero and wait for its Local API

```bash
uv run scripts/zotero_search.py start
```

Starts the Zotero desktop app if it is closed (detached — it keeps running)
and waits up to 45 s for the Local API. Exit code 0 when the API answers,
1 otherwise, with the reason on stderr. Run it before a series of queries
that should see the live library; `search --fulltext` does it on its own.
It cannot start Zotero without a graphical session (e.g. over SSH).

---

## Common Workflows

### Find a Source and Read It

```bash
# 1. Search for the item
uv run scripts/zotero_search.py search "Wessolly Baumstatik" | jq '.[] | {key, title, citationKey}'

# 2. Read the fulltext (preview first 500 lines)
uv run scripts/zotero_search.py get-text "wessolly2016ManualTreeStatics" | head -500

# 3. Search for specific content within the document
uv run scripts/zotero_search.py get-text "wessolly2016ManualTreeStatics" | grep -i "kronensicherung" -A 10
```

### Look Up a Citation Key for Typst/LaTeX

```bash
# Search → extract citation key → use in document as @citationKey
uv run scripts/zotero_search.py search "Detter Zugversuch" | jq -r '.[0].citationKey'
# Output: detter2025AktuelleEntwicklungenZur → use as @detter2025AktuelleEntwicklungenZur
```

### Check Metadata Before Citing

```bash
# Verify metadata is correct before citing
uv run scripts/zotero_search.py get-metadata "P3XQNZ6V" | jq '{title, date, creators, DOI, ISBN}'
```

### Find All Items by Tag

```bash
# Direct API recipe (not covered by CLI)
curl -s "http://localhost:23119/api/users/0/items?tag=citable&format=json&limit=100" \
  | jq '[.[].data | {key, title, citationKey, date}]'
```

### Audit PDF Attachment Quality

When an item has multiple attachments, use this pipeline to compare them
and identify the best version for agent fulltext access and manual copy-paste.
Requires `poppler-utils` (`pdfinfo`, `pdffonts`, `pdftotext`).

```bash
# 1. List all attachment keys and filenames for an item
uv run scripts/zotero_search.py get-metadata "CITATION_KEY" \
  | jq '.attachments[] | {key, contentType, filename}'

# 2. For each attachment key, run the one-shot audit:
ATT_DIR=~/Zotero/storage/ATTACHMENT_KEY
PDF="$ATT_DIR"/*.pdf
echo "=== $(basename "$PDF") ===" \
  && pdfinfo "$PDF" | grep -E 'Creator|Producer|Pages|Encrypted|Page size|File size|Optimized' \
  && echo "--- Fonts (first 5) ---" \
  && pdffonts "$PDF" 2>&1 | head -7 \
  && echo "--- Text extraction ---" \
  && pdftotext "$PDF" /dev/null && pdftotext "$PDF" - | wc -w | xargs -I{} echo "Words: {}"

# 3. If the best PDF is encrypted (copy:no), decrypt + linearize:
# qpdf --decrypt INPUT.pdf /tmp/decrypted.pdf
# qpdf --linearize /tmp/decrypted.pdf ~/OUTPUT_unprotected.pdf
# Then add the optimized file as new attachment in Zotero (drag & drop).
```

**Red flags to watch for:**
-   `Encrypted: yes` with `copy:no` → user cannot copy text; decrypt with `qpdf`
-   `GlyphLessFont` in fonts → OCR-only text layer (may have errors)
-   `Producer: Microsoft: Print To PDF` → re-printed scan, often garbled on graphics pages
-   Word count far below or above sibling attachments → incomplete or inflated with OCR artifacts

## Error Handling

| Situation | Behavior | Action |
|---|---|---|
| Zotero not running | Falls back to SQLite + filesystem | No action needed — automatic |
| `--fulltext` without Zotero | Starts Zotero and waits up to 45 s | No action needed — automatic |
| Zotero cannot start (SSH, no launcher, timeout) | Warning on stderr, falls back to title/creator search | Say that content matches are missing |
| Local API disabled in Zotero | `status` shows `zotero_running: true`, `rest_api: false` | Ask the user to enable it in Zotero's settings |
| Citation key not found | Exit code 1, error on stderr | Verify key with `search` first |
| Item added recently, missing offline | CLI copies `zotero.sqlite` + `-wal` to `/var/tmp` and reads the copy | No action needed — automatic |
| No attachment found | Exit code 1, diagnostic on stderr | Use `get-metadata` to check attachments |
| PDF not text-indexed | `get-text` fails, suggests `view_file` | Use agent's `view_file` tool on the PDF directly |
| SQLite DB not found | Error on stderr, empty results | Check `--zotero-dir` path |

## Advanced Recipes (Direct API Access)

For operations not covered by the CLI, agents can use `curl` and `sqlite3`
directly. The Zotero Local REST API (port 23119) is **physically read-only** —
there is no risk of data corruption.

> ⚠️ Read the full reference: **[references/api-recipes.md](references/api-recipes.md)**

### Quick Reference

```bash
# List all collections
curl -s "http://localhost:23119/api/users/0/collections?format=json" | jq '.[].data | {key, name}'

# Export item as BibTeX
curl -s "http://localhost:23119/api/users/0/items/KEY?format=bibtex"

# Filter items by tag
curl -s "http://localhost:23119/api/users/0/items?tag=citable&format=json&limit=50" | jq '.[].data | {key, title}'

# Get all items in a collection
curl -s "http://localhost:23119/api/users/0/collections/COLL_KEY/items?format=json" | jq '.[].data | {key, title}'

# Find PDF path for an attachment key
ls ~/Zotero/storage/ATTACHMENT_KEY/*.pdf

# Read fulltext cache directly
cat ~/Zotero/storage/ATTACHMENT_KEY/.zotero-ft-cache | head -500
```

## How It Works

The CLI automatically detects whether the Zotero Local REST API is running
and falls back to direct SQLite + filesystem access if not. Only the
fulltext search has no offline equivalent, so only `search --fulltext` (and
`start`) launch Zotero; every other command leaves a closed Zotero closed.

| Method | Requires Zotero? | Speed | Scope |
|---|---|---|---|
| REST API search | ✅ Yes | Fast | Full Zotero search |
| REST API fulltext search | ✅ Yes (started if closed) | Fast | PDF/document content |
| SQLite search | ❌ No | Fast | Title/creator/date only |
| REST API fulltext retrieval | ✅ Yes | Fast | Pre-indexed content |
| `.zotero-ft-cache` | ❌ No | Instant | Cached plaintext |
| `pdftotext` | ❌ No | Medium | PDF text layer |
| HTML parsing | ❌ No | Fast | Web snapshots |

Citation keys and attachment keys are resolved via the REST API first, then
via SQLite.

**SQLite and the WAL.** Zotero keeps its database in WAL mode under an
exclusive lock; new and edited items live in `zotero.sqlite-wal` until the
next checkpoint. The CLI therefore opens the database in one of two ways,
never touching Zotero's files beyond reading them:

| WAL state | How the CLI opens it | Trade-off |
|---|---|---|
| Missing or empty | `zotero.sqlite?mode=ro&immutable=1` in place | Instant, nothing pending to miss |
| Non-empty | Copies `zotero.sqlite` + `zotero.sqlite-wal` into `/var/tmp/zotero-agent-skill-*`, opens the copy with `mode=ro`, deletes it at exit | One file copy per run (~20 MB); sees every committed write. If Zotero writes during the copy, the CLI retries and may lag a few seconds (warning on stderr) |

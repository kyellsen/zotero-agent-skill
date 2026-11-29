# LOGBOOK — zotero-agent-skill

What belongs here is decided by one question: does it need a date?
Then it is an incident and belongs here — a rule does not, and belongs in
[`AGENTS.md`](AGENTS.md) with its one-sentence why.

Every entry opens with its date and says what happened, how it was diagnosed,
and the command that proves the finding, so the next reader can check it
instead of believing it.

## 2026-11-27 — a bulk correction through the Web API took over an hour

**What happened:** an audit wrote 2951 metadata fields with v1's
`zotero_update.py`: one field per call through `api.zotero.org`, each call a
fresh `uv run`. About 1.5 s per field, 80 minutes in all. The desktop app saw
none of it until its next sync and at one point lagged 249 changes behind for
three minutes; a stale check against the local API had to wait for it.

**Second finding:** Better BibTeX fills an emptied citation key only once
changes stop arriving. 327 keys cleared during a running write batch stayed
empty for ten minutes and were all filled within a minute of its end.

**What it led to:** v2 writes through the local API, where a change is in the
app at once and several fields of an item are one request
(`zotero-agent bulk`), and `keys regenerate` waits for the new key instead of
assuming it.

**Proof:** `git show v1.0.0:skills/zotero_local_write/scripts/zotero_update.py`
is the one-field-per-call writer; the timings are from that session's runs.

## 2026-11-27 — replacing a PDF meant writing into Zotero's storage folder

**What happened:** two scanned PDFs got a readable OCR layer. v1 could attach
a file only to an item it created itself, so the new files were copied over
the old ones in `~/Zotero/storage/<key>/` — the folder v1's own rules forbade
touching. Zotero noticed the changed files and synced them, but kept its old
full-text index: on 2026-11-29 `pyzotero fulltext 35R352FL` still returned the
garbled text of the replaced file.

**What it led to:** v2 attaches through the local API (`add_attachment`), which
adds a second attachment and never rewrites a file. Replacing content stays a
manual step in Zotero.

## 2026-11-29 — write test of the local API on Zotero 10.0.8

**What was tested**, on an item made for it and moved to the trash afterwards:
`create_item`, `update_item`, `add_attachment`, `create_note` through the MCP
server; `zotero-agent bulk plan` and `apply` with a stale and a missing change;
an item-type change; `zotero-agent keys regenerate`; `{"deleted": 1}`.

**Findings:** all of it worked. Changing `itemType` from `journalArticle` to
`bookSection` in one PATCH was accepted with `publicationTitle` still set:
Zotero mapped it to `bookTitle` itself. A cleared citation key came back from
Better BibTeX within seconds (`agent2026ZZZoteroagentWritea` →
`agent2025ZZWriteTest`). An MCP client that closes stdin right after sending
`tools/call` gets no answer although the write happens — a test driver must
wait for the response before closing.

**Proof:** `uv run zotero-agent status` shows `write_key: true`; the two test
items are in Zotero's trash under "ZZ … write test".

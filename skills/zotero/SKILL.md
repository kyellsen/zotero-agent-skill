---
name: zotero
description: >-
  Read and change Kyell's local Zotero library through Zotero's own local API:
  search, read metadata, full text, notes and PDF annotations, resolve citation
  keys, find duplicates; correct metadata, change an item type, add items by
  DOI or ISBN, attach files, write notes, merge duplicates, regenerate citation
  keys, and apply bulk changes from a file. Use when the user asks for a
  reference, a paper, a citation key, a PDF's text, or wants anything in Zotero
  added, fixed, tidied or audited. Trigger on: Zotero, literature search,
  reference lookup, citation key, BibTeX key, fulltext, paper, PDF content,
  bibliography, Quelle, Literatur, add to Zotero, in Zotero einpflegen, Zotero
  fix, metadata correction, fix title, fix author, fix DOI, Eintragstyp,
  Dublette, duplicate, merge, bulk, Massenänderung, audit.
---

# Zotero

Everything goes through Zotero's local API on `localhost:23119`, which the
desktop app serves while it runs. Three ways in, all on the same API and the
same write authorisation:

| For | Use |
|---|---|
| Reading, and changing one item at a time | the MCP server `zotero` (its tools describe themselves) |
| Reading from a shell or a script | `pyzotero <command> --json` |
| Changing many items | `zotero-agent bulk` with a bulk file |

Commands run from anywhere as
`uv run --project ~/code/infra/zotero-agent-skill <command>`; below, `zotero-agent`
and `pyzotero` stand for that.

## If Zotero is not running

The MCP server starts Zotero itself, and so does every `zotero-agent` command.
A cold start takes longer than an MCP client waits, so the first tool calls
after one may fail with a connection error: wait a few seconds and call again.
`zotero-agent start` waits until the API answers; `zotero-agent status` reports
`local_api` and `write_key`.

Zotero cannot start without a graphical session (over SSH). Say so; there is
no offline way in. Never read `~/Zotero/zotero.sqlite` or `~/Zotero/storage/`
instead.
**Why:** neither is an interface. The database is locked while Zotero runs and
misses what sits in its write-ahead log; the storage layout is Zotero's own.

## Reading

MCP tools: `search` (metadata, or full text with `fulltext`), `get_item`,
`get_children` (attachments and notes), `get_fulltext` (takes an attachment
key), `get_notes`, `get_annotations`, `find_by_citation_key`, `export_bibtex`,
`find_duplicates`, `list_collections`, `list_tags`.

```bash
pyzotero search -q "Windlast" --json            # metadata; add --fulltext for PDF text
pyzotero item GTTRPV4J --json
pyzotero children GTTRPV4J --json               # attachment keys, file paths
pyzotero fulltext 35R352FL                      # an ATTACHMENT key
```

- Full text can exceed 100 000 characters: pipe it through `head` or `grep`,
  never into context whole.
- Return the `citationKey` with every source you name, so it can be cited as
  `@citationKey`. Never invent a key; look it up.
- `find_related`, `get_citations`, `get_references` and
  `search_semantic_scholar` send the query to Semantic Scholar. Use them only
  when the user asks for literature beyond the library.

## Changing one item

Show the user what will change — field, old value, new value — and wait for
approval before any write. One approval may cover a reviewed list.
**Why:** the write key is not scoped; nothing but this step stands between a
misread PDF and the library.

- **Fields:** `update_item` with only the fields that change. Take values from
  the document itself (`get_fulltext`, the title page), never from memory.
- **Item type:** set `itemType` with `update_item`. Zotero carries the fields
  over that the new type shares and maps the container (`publicationTitle` ↔
  `bookTitle`); a field the new type lacks is dropped. Read the item first
  and name what will be lost.
- **New item:** `add_by_identifier` for a DOI, ISBN or arXiv ID,
  `import_items` for BibTeX or CSL JSON, `create_item` otherwise. Follow a
  sibling item's type, fields and tags.
- **File:** `add_attachment` with an absolute path. It never replaces a file:
  different content becomes a second attachment.
- **Notes:** `create_note`, `update_note`.
- **Duplicates:** `find_duplicates`, then `merge_items` — first without
  `confirm` to see the result, which you show, then with it. The duplicates go
  to Zotero's trash.
- **Trash:** `update_item` with `{"deleted": 1}`; `{"deleted": 0}` restores.
- **Citation key:** `zotero-agent keys regenerate KEY...` has Better BibTeX
  build it afresh. A key never changes on its own, so do this only when the
  author, year or title changed and the user wants the key to follow — and
  first grep `~/code` for the old key: every `@key` that cites it breaks.

There is no delete tool and none is wanted: the trash is the way out.
Only attach files the task is about.
**Why:** an attached file syncs to the user's WebDAV storage.

## Changing many items

A bulk file is a JSON list (or an object with a `changes` list):

```json
[
  {"id": "P0042", "key": "GTTRPV4J", "field": "pages", "value": "164-170", "expect": ""},
  {"key": "GTTRPV4J", "field": "creators", "value": [
    {"creatorType": "author", "firstName": "Hanns-Christof", "lastName": "Spatz"}]}
]
```

`value` is what the field gets; `expect`, when given, is what it held when the
change was decided; `id` is yours, for the report.

```bash
zotero-agent bulk plan changes.json     # compares, writes nothing
zotero-agent bulk apply changes.json    # one request per item
```

Both print one step per change: `write`/`written`, `same`, `stale` (the field
no longer holds `expect` — not written), `missing`, `failed`. Exit code 2
means some step is stale, missing or failed. Always run `plan`, show its
counts and anything that is not `write` or `same`, and wait for approval
before `apply`.

Write the bulk file to a scratch folder, not into a repository.

## Authorisation

Writes need a local API key, granted once: `zotero-agent authorize`, then
"Always Allow" in Zotero's dialog. pyzotero stores it in
`~/.config/pyzotero/local-api-key.json`; the MCP server and both command
lines read it there. Never print, copy or move that file. Revoking is the
user's: Zotero → Settings → Advanced → "Clear Write Authorizations".

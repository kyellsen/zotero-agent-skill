# zotero-agent-skill

> Zotero for agents: the pyzotero MCP server, a launcher that starts Zotero on demand, and bulk processing of a local library

**Author:** Kyell Jensen

Agents read and change a Zotero library through the one interface Zotero
documents for that: its [local API](https://www.zotero.org/support/dev/web_api/v3/local_api)
on `localhost:23119`, which writes too since Zotero 10. The client, its
command line and its MCP server are [pyzotero](https://pyzotero.readthedocs.io/)'s.
This repository pins pyzotero and adds what it leaves out:

- **a launcher** — `zotero-mcp` runs pyzotero's MCP server and starts Zotero
  at the first tool call, when its API is down;
- **bulk changes** — `zotero-agent bulk` applies a file of field changes with a
  dry run and a stale check, one request per item;
- **citation keys** — `zotero-agent keys regenerate` has Better BibTeX build a
  key afresh;
- **the skill** — [`skills/zotero/SKILL.md`](skills/zotero/SKILL.md) tells an
  agent which of these to use, and when to ask first.

The state before this design — a local read path with an SQLite fallback,
writes through the Zotero Web API — is the tag `v1.0.0`.

## 🚀 Quickstart

Built with [uv](https://github.com/astral-sh/uv) and [just](https://github.com/casey/just).
Needs Zotero 10 or later with Settings → Advanced → "Allow other applications
on this computer to communicate with Zotero" switched on.

```bash
just setup       # venv, dependencies, git hooks
just status      # is Zotero reachable, may we write?
just authorize   # once: choose "Always Allow" in Zotero's dialog
```

`authorize` stores a local API key in `~/.config/pyzotero/local-api-key.json`.
It permits every write to the library, deletion included, from this machine
only; Zotero's "Clear Write Authorizations" revokes it.

## 🔌 The MCP server

An agent's harness starts the server over stdio with:

```bash
uv run --project ~/code/infra/zotero-agent-skill zotero-mcp --enable-writes
```

Without `--enable-writes` the server only reads. `--enable-deletes` is left
out on purpose: `merge_items` and `{"deleted": 1}` move items to Zotero's
trash, which can be undone. `--zotero-wait SECONDS` (default 45) is this
repository's own flag: how long the first tool call waits for a Zotero it had
to start; every other argument goes to `pyzotero-mcp`. `just serve` runs it by
hand.

The server starts without Zotero and lists its tools: a harness starts it with
every session, and most never call it. Zotero is started before the first tool
call reaches pyzotero (`src/zotero_agent/relay.py`).

On Kyell's machines `linux_aurora_dx` registers the server and links the skill.

## 🧰 The command line

```bash
uv run zotero-agent status
uv run zotero-agent start                    # start Zotero, wait for the API
uv run zotero-agent bulk plan changes.json   # compare, write nothing
uv run zotero-agent bulk apply changes.json
uv run zotero-agent keys regenerate GTTRPV4J
uv run pyzotero search -q "Windlast" --json  # pyzotero's own CLI, for reads
```

The bulk file's format is in the skill.

## 📂 Structure

- `src/zotero_agent/` - launcher (`app`), key lookup (`config`), clients, `bulk`, `keys`, `cli`
- `skills/zotero/` - the agent skill
- `tests/` - Pytest suite; the unit tier needs no Zotero
- `scripts/`, `justfile` - the template's lifecycle; `local.just` holds this project's recipes
- `docs/` - Documentation

## 🧪 Quality checks

```bash
just fix      # format and autofix lint issues
just check    # lockfile, formatting, linting, typing
just test     # unit + integration tests
just ci       # full local CI (runs all tests)
```

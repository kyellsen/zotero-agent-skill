# The project's own recipes. The template renders this file once and never
# touches it again, so everything a project invents lives here and the justfile
# stays byte-identical to the template's -- an update never has to merge around
# it. A recipe the justfile also defines cannot be overridden from here: just
# takes the importing file's definition. Pick a new name instead.

# === Zotero ===

# Is Zotero reachable, and may we write?
[group('app')]
status:
    uv run zotero-agent status

# Ask Zotero for the local API key that permits writes (choose "Always Allow")
[group('app')]
authorize:
    uv run zotero-agent authorize

# Run the MCP server by hand, as an agent's harness would: just serve --enable-writes
[group('app')]
serve *args:
    uv run zotero-mcp {{args}}

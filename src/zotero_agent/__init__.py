"""Zotero for agents.

The pyzotero MCP server and CLI do the reading and the single writes. This
package adds what they leave out: starting Zotero when its local API is down,
and bulk changes with a dry run and a stale check.
"""

__version__ = "2.0.0"

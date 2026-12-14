"""Start Zotero at the first tool call, not when the MCP server starts.

A harness starts every registered MCP server with each session, and most
sessions never touch Zotero. pyzotero's tool list is fixed in its code and
each tool opens its own connection, so the server can start, list its tools
and wait without Zotero. Only a tool call needs the app.

The hook sits between the harness and pyzotero's server, on stdin: a thread
reads the harness's messages and hands them on through a pipe, and before the
first ``tools/call`` it runs the given start. That keeps to pyzotero's public
entry point (``pyzotero.mcp_server.main``) and leaves its internals alone.
"""

from __future__ import annotations

import contextlib
import json
import os
import threading
from collections.abc import Callable
from typing import BinaryIO


def calls_a_tool(line: bytes) -> bool:
    """Return True if one line of MCP over stdio holds a ``tools/call``.

    Args:
        line: One newline-delimited JSON-RPC message, or a batch of them.

    Returns:
        True if any request in the line is a tool call. A line that is not
        JSON is no tool call: the server answers it with its own error.
    """
    try:
        message = json.loads(line)
    except ValueError:
        return False
    messages = message if isinstance(message, list) else [message]
    return any(isinstance(m, dict) and m.get("method") == "tools/call" for m in messages)


def relay(source: BinaryIO, sink: BinaryIO, before_call: Callable[[], bool]) -> None:
    """Copy lines from source to sink, running before_call ahead of tool calls.

    before_call runs ahead of each tool call until it has once returned True,
    so a Zotero that was not there for one call is looked for again at the
    next. Messages queue behind it while it runs.

    Args:
        source: The harness's side, read line by line.
        sink: The server's side; closed when source ends, which ends the server.
        before_call: Makes Zotero reachable; True once it is.
    """
    ready = False
    try:
        for line in source:
            if not ready and calls_a_tool(line):
                ready = before_call()
            sink.write(line)
            sink.flush()
    except BrokenPipeError:
        return  # the server is gone; the process ends with it
    finally:
        with contextlib.suppress(BrokenPipeError):
            sink.close()


def hook_stdin(before_call: Callable[[], bool]) -> threading.Thread:
    """Put a relay between this process's stdin and whoever reads it next.

    File descriptor 0 becomes the read end of a pipe, so a server that reads
    ``sys.stdin`` afterwards sees only what the relay passed on. Call it
    before the server first reads.

    Args:
        before_call: Runs ahead of the first tool call (see :func:`relay`).

    Returns:
        The relay thread, a daemon: it dies with the server.
    """
    source = os.fdopen(os.dup(0), "rb")
    read_end, write_end = os.pipe()
    os.dup2(read_end, 0)
    os.close(read_end)
    sink = os.fdopen(write_end, "wb")
    thread = threading.Thread(
        target=relay, args=(source, sink, before_call), name="zotero-start", daemon=True
    )
    thread.start()
    return thread

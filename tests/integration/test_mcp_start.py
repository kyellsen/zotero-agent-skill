"""The real ``zotero-mcp`` over stdio: tools listed without Zotero, start at a call.

The server runs as the harness runs it, without a graphical session, so the
launcher can never start Zotero here. What its stderr says tells whether it
looked for Zotero at all. The one probe it makes goes to Zotero's port on the
loopback interface; nothing is read from a library.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from zotero_agent.cli import START_MESSAGES

pytestmark = pytest.mark.integration

ZOTERO_MCP = Path(sys.executable).with_name("zotero-mcp")


def request(method: str, msg_id: int | None, params: dict[str, object] | None = None) -> str:
    message: dict[str, object] = {"jsonrpc": "2.0", "method": method}
    if msg_id is not None:
        message["id"] = msg_id
    if params is not None:
        message["params"] = params
    return json.dumps(message) + "\n"


@pytest.fixture(autouse=True)
def no_graphical_session(monkeypatch: pytest.MonkeyPatch) -> None:
    """The server inherits the environment: without a display it starts nothing."""
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)


def session(*calls: str) -> tuple[dict[int, dict[str, object]], str]:
    """Run one MCP session through zotero-mcp; return the replies by id, and stderr."""
    handshake = request(
        "initialize",
        1,
        {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "0"},
        },
    ) + request("notifications/initialized", None)
    result = subprocess.run(
        [str(ZOTERO_MCP)],
        input=handshake + "".join(calls),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    replies = {}
    for out in result.stdout.splitlines():
        message = json.loads(out)
        replies[message["id"]] = message
    return replies, result.stderr


def said_anything_about_zotero(stderr: str) -> bool:
    return any(text in stderr for text in START_MESSAGES.values())


def test_tools_are_listed_without_looking_for_zotero() -> None:
    replies, stderr = session(request("tools/list", 2))

    tools = {tool["name"] for tool in replies[2]["result"]["tools"]}  # type: ignore[index]
    assert {"search", "get_item"} <= tools
    assert not said_anything_about_zotero(stderr)


def test_a_tool_call_looks_for_zotero_first() -> None:
    call = request("tools/call", 2, {"name": "no_such_tool", "arguments": {}})
    replies, stderr = session(call)

    assert 2 in replies
    assert said_anything_about_zotero(stderr)

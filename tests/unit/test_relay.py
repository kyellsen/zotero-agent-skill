"""The stdin relay: Zotero is started at the first tool call and no earlier."""

import io
import json

import pytest

from zotero_agent import relay

pytestmark = pytest.mark.unit


def line(method: str, msg_id: int | None = 1) -> bytes:
    message: dict[str, object] = {"jsonrpc": "2.0", "method": method}
    if msg_id is not None:
        message["id"] = msg_id
    return json.dumps(message).encode() + b"\n"


class Sink(io.BytesIO):
    """A BytesIO that keeps its content readable after close()."""

    def close(self) -> None:
        self.closed_by_relay = True
        self.kept = self.getvalue()


def run(lines: list[bytes], results: list[bool]) -> tuple[Sink, list[int]]:
    """Relay lines; before_call answers from results and records where it ran."""
    sink = Sink()
    passed_at: list[int] = []
    answers = iter(results)

    def before_call() -> bool:
        passed_at.append(sink.getvalue().count(b"\n"))
        return next(answers)

    relay.relay(io.BytesIO(b"".join(lines)), sink, before_call)
    return sink, passed_at


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (line("tools/call"), True),
        (line("tools/list"), False),
        (line("initialize"), False),
        (line("notifications/initialized", None), False),
        (b"[" + line("ping").strip() + b"," + line("tools/call").strip() + b"]\n", True),
        (b"not json\n", False),
        (b'"tools/call"\n', False),
    ],
)
def test_only_a_tool_call_counts(text: bytes, expected: bool) -> None:
    assert relay.calls_a_tool(text) is expected


def test_a_session_without_a_tool_call_never_starts_zotero() -> None:
    lines = [line("initialize"), line("notifications/initialized", None), line("tools/list", 2)]
    sink, passed_at = run(lines, [])
    assert passed_at == []
    assert sink.kept == b"".join(lines)
    assert sink.closed_by_relay


def test_the_start_runs_before_the_first_call_reaches_the_server() -> None:
    lines = [line("initialize"), line("tools/list", 2), line("tools/call", 3)]
    _, passed_at = run(lines, [True])
    assert passed_at == [2]


def test_once_zotero_is_up_later_calls_go_straight_through() -> None:
    lines = [line("tools/call", 1), line("tools/call", 2), line("tools/call", 3)]
    sink, passed_at = run(lines, [True])
    assert passed_at == [0]
    assert sink.kept == b"".join(lines)


def test_a_failed_start_is_tried_again_at_the_next_call() -> None:
    lines = [line("tools/call", 1), line("tools/call", 2), line("tools/call", 3)]
    _, passed_at = run(lines, [False, True])
    assert passed_at == [0, 1]


def test_a_server_that_went_away_ends_the_relay_quietly() -> None:
    class Gone(io.BytesIO):
        def write(self, _data: object) -> int:
            raise BrokenPipeError

        def close(self) -> None:
            if not self.closed:
                super().close()
                raise BrokenPipeError

    gone = Gone()
    relay.relay(io.BytesIO(line("ping")), gone, lambda: True)
    assert gone.closed

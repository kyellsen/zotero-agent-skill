"""Starting Zotero: every outcome of ensure_running, without a real app."""

from collections.abc import Callable

import pytest

from zotero_agent import app

pytestmark = pytest.mark.unit


class Clock:
    """A clock that advances only when someone sleeps."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def run(
    *,
    api: Callable[[], bool],
    app_answers: bool = False,
    launcher: list[str] | None = None,
    spawn: Callable[[list[str]], None] = lambda _command: None,
    wait_s: float = 5.0,
) -> app.Start:
    clock = Clock()
    return app.ensure_running(
        has_display=True,
        wait_s=wait_s,
        probe_api=api,
        probe_app=lambda: app_answers,
        find_launcher=lambda **_kwargs: launcher,
        spawn=spawn,
        sleep=clock.sleep,
        clock=clock,
    )


def test_an_api_that_answers_needs_no_start() -> None:
    started: list[list[str]] = []
    outcome = run(api=lambda: True, launcher=["zotero"], spawn=started.append)
    assert outcome is app.Start.UP
    assert outcome.ok
    assert started == []


def test_a_running_app_with_the_api_off_is_not_restarted() -> None:
    started: list[list[str]] = []
    outcome = run(api=lambda: False, app_answers=True, launcher=["zotero"], spawn=started.append)
    assert outcome is app.Start.API_OFF
    assert not outcome.ok
    assert started == []


def test_without_a_launcher_nothing_is_started() -> None:
    assert run(api=lambda: False, launcher=None) is app.Start.NO_LAUNCHER


def test_a_closed_zotero_is_started_and_waited_for() -> None:
    answers = iter([False, False, False, True])
    started: list[list[str]] = []
    outcome = run(api=lambda: next(answers), launcher=["zotero"], spawn=started.append)
    assert outcome is app.Start.STARTED
    assert started == [["zotero"]]


def test_an_api_that_never_answers_times_out() -> None:
    assert run(api=lambda: False, launcher=["zotero"], wait_s=2.0) is app.Start.TIMEOUT


def test_zero_wait_starts_and_returns_at_once() -> None:
    started: list[list[str]] = []
    outcome = run(api=lambda: False, launcher=["zotero"], spawn=started.append, wait_s=0.0)
    assert outcome is app.Start.TIMEOUT
    assert started == [["zotero"]]


def test_a_launcher_that_cannot_run_is_reported() -> None:
    def broken(_command: list[str]) -> None:
        raise OSError("exec format error")

    assert run(api=lambda: False, launcher=["zotero"], spawn=broken) is app.Start.FAILED


def test_linux_without_a_display_has_no_launcher(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app.sys, "platform", "linux")
    assert app.launch_command(has_display=False) is None


def test_a_zotero_on_the_path_is_the_launcher(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app.sys, "platform", "linux")
    monkeypatch.setattr(
        app.shutil, "which", lambda name: "/usr/bin/zotero" if name == "zotero" else None
    )
    assert app.launch_command(has_display=True) == ["/usr/bin/zotero"]

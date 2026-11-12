"""Zotero is started only when the Local API is needed and can start."""

import pytest

import zotero_search as zs


class FakeZotero:
    """Stands in for the desktop app: comes up some polls after Popen."""

    def __init__(self, polls_until_up: int, local_api: bool = True):
        self.started_with = None
        self.polls_left = polls_until_up
        self.local_api = local_api

    def popen(self, command, **_kwargs):
        self.started_with = command

    def running(self) -> bool:
        if self.started_with is None:
            return False
        self.polls_left -= 1
        return self.polls_left <= 0

    def api(self) -> bool:
        return self.local_api and self.running()


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch):
    def install(zotero: FakeZotero, command=("zotero",)):
        monkeypatch.setattr(zs.subprocess, "Popen", zotero.popen)
        monkeypatch.setattr(zs, "is_api_running", zotero.api)
        monkeypatch.setattr(zs, "is_zotero_running", zotero.running)
        monkeypatch.setattr(
            zs, "zotero_launch_command", lambda: list(command) if command else None
        )
        monkeypatch.setattr(zs, "START_POLL_S", 0)
        return zotero

    return install


@pytest.mark.unit
def test_starts_zotero_and_waits_for_the_api(fake):
    zotero = fake(FakeZotero(polls_until_up=3))

    assert zs.ensure_api_running(timeout=5) is True
    assert zotero.started_with == ["zotero"]


@pytest.mark.unit
def test_running_api_is_left_alone(fake, monkeypatch):
    zotero = fake(FakeZotero(polls_until_up=0))
    monkeypatch.setattr(zs, "is_api_running", lambda: True)

    assert zs.ensure_api_running(timeout=5) is True
    assert zotero.started_with is None


@pytest.mark.unit
def test_disabled_local_api_is_reported_not_restarted(fake, monkeypatch, capsys):
    zotero = fake(FakeZotero(polls_until_up=0))
    monkeypatch.setattr(zs, "is_zotero_running", lambda: True)

    assert zs.ensure_api_running(timeout=5) is False
    assert zotero.started_with is None
    assert "Local API is off" in capsys.readouterr().err


@pytest.mark.unit
def test_no_launcher_means_no_start(fake, capsys):
    zotero = fake(FakeZotero(polls_until_up=0), command=None)

    assert zs.ensure_api_running(timeout=5) is False
    assert zotero.started_with is None
    assert "cannot be started here" in capsys.readouterr().err


@pytest.mark.unit
def test_gives_up_after_the_timeout(fake, capsys):
    fake(FakeZotero(polls_until_up=10**9))

    assert zs.ensure_api_running(timeout=0.05) is False
    assert "did not answer" in capsys.readouterr().err


@pytest.mark.unit
def test_no_graphical_session_means_no_launcher(monkeypatch):
    monkeypatch.setattr(zs.sys, "platform", "linux")
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)

    assert zs.zotero_launch_command() is None


@pytest.mark.unit
def test_only_fulltext_search_starts_zotero(monkeypatch, tmp_path, capsys):
    calls = []
    monkeypatch.setattr(zs, "ensure_api_running", lambda: calls.append(1) or False)
    monkeypatch.setattr(zs, "is_api_running", lambda: False)
    monkeypatch.setattr(zs, "search_sqlite", lambda *a, **k: [])
    base = ["zotero_search.py", "--zotero-dir", str(tmp_path)]

    for argv in (
        base + ["search", "x"],
        base + ["--no-start", "search", "x", "--fulltext"],
        base + ["search", "x", "--fulltext"],
    ):
        monkeypatch.setattr(zs.sys, "argv", argv)
        zs.main()

    assert calls == [1]

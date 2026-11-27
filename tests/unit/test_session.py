"""The write key comes from the RAM session and from nowhere else.

No test here holds a real key or reaches zotero.org: the session directory
is a temp dir, and the local API is a file URL.
"""

import json

import pytest

import zotero_session as zs

pytestmark = pytest.mark.unit


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    return tmp_path / zs.SESSION_NAME


def test_no_session_names_the_login_command(runtime):
    with pytest.raises(zs.SessionError) as error:
        zs.read_api_key()
    assert "zotero_session.py login" in str(error.value)


def test_empty_key_file_is_no_session(runtime):
    runtime.mkdir()
    (runtime / "api_key").write_text("\n")
    with pytest.raises(zs.SessionError):
        zs.read_api_key()


def test_key_is_read_from_the_session(runtime):
    runtime.mkdir()
    (runtime / "api_key").write_text("dummykey\n")
    assert zs.read_api_key() == "dummykey"


def test_library_id_comes_from_the_local_api(tmp_path):
    answer = tmp_path / "items.json"
    answer.write_text(json.dumps([{"key": "A", "library": {"type": "user", "id": 42}}]))
    assert zs.read_library_id(answer.as_uri()) == "42"


def test_zotero_not_running_says_so(tmp_path):
    with pytest.raises(zs.SessionError) as error:
        zs.read_library_id((tmp_path / "absent.json").as_uri())
    assert "Zotero is not running" in str(error.value)


def test_empty_library_is_reported(tmp_path):
    answer = tmp_path / "items.json"
    answer.write_text("[]")
    with pytest.raises(zs.SessionError) as error:
        zs.read_library_id(answer.as_uri())
    assert "no item" in str(error.value)


def test_login_refuses_without_a_terminal(runtime, monkeypatch, capsys):
    monkeypatch.setattr(zs.sys.stdin, "isatty", lambda: False, raising=False)
    assert zs.cmd_login(3) == 1
    assert not runtime.exists()
    assert "terminal" in capsys.readouterr().err


def test_login_refuses_hours_out_of_range(runtime):
    assert zs.cmd_login(0) == 1
    assert zs.cmd_login(zs.MAX_HOURS + 1) == 1


def test_status_without_a_session(runtime, capsys):
    assert zs.cmd_status() == 1
    assert "no session" in capsys.readouterr().out

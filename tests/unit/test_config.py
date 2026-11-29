"""The local API key: where it is found and what counts as one."""

import json
from pathlib import Path

import pytest

from zotero_agent import config

pytestmark = pytest.mark.unit


def test_a_key_file_yields_key_and_server_id(tmp_path: Path) -> None:
    path = tmp_path / "local-api-key.json"
    path.write_text(json.dumps({"key": "abc", "server_id": "db-1"}))
    assert config.read_key_file(path) == config.LocalKey(key="abc", server_id="db-1")


@pytest.mark.parametrize("content", ["", "not json", "[]", '{"server_id": "db-1"}', '{"key": ""}'])
def test_a_file_without_a_key_is_no_key(tmp_path: Path, content: str) -> None:
    path = tmp_path / "local-api-key.json"
    path.write_text(content)
    assert config.read_key_file(path) is None


def test_a_missing_file_is_no_key(tmp_path: Path) -> None:
    assert config.read_key_file(tmp_path / "absent.json") is None


def test_the_environment_wins_over_the_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "pyzotero").mkdir()
    (tmp_path / "pyzotero" / "local-api-key.json").write_text(json.dumps({"key": "from-file"}))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.delenv(config.KEY_ENV, raising=False)
    assert config.local_key() == config.LocalKey(key="from-file", server_id=None)
    monkeypatch.setenv(config.KEY_ENV, "from-env")
    monkeypatch.setenv(config.SERVER_ID_ENV, "db-2")
    assert config.local_key() == config.LocalKey(key="from-env", server_id="db-2")


def test_the_key_file_follows_xdg_config_home(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert config.key_file() == tmp_path / "pyzotero" / "local-api-key.json"

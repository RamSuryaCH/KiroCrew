"""``POST /api/mcp/apply`` when a settings file cannot be written part way.

The answer names the file, the system's reason and each change that was left out, and
what the batch did save still reaches the sessions.
"""

from __future__ import annotations

import errno
import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from test_mcp_apply import _make_request

from kiro_crew.dashboard.handlers import mcp as mcp_mod

NO_SPACE = "could not write ~/{} (No space left on device)."


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A home whose every server but ``unknown`` can be found, with nothing saved yet."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(mcp_mod, "_MCP_LOCK_PATH", tmp_path / "mcp.lock")
    monkeypatch.setattr(mcp_mod, "_KIROCREW_MCP_JSON", tmp_path / "mc.json")
    monkeypatch.setattr(mcp_mod, "_GLOBAL_MCP_JSON", tmp_path / "kiro.json")
    monkeypatch.setattr(mcp_mod, "_extra_mcp_scopes", lambda: [])
    monkeypatch.setattr(
        mcp_mod,
        "_find_server_spec_anywhere",
        lambda n: None if n == "unknown" else {"command": n},
    )
    monkeypatch.setattr(
        mcp_mod, "rebuild_agent_config_reporting", MagicMock(return_value=(Path(), True))
    )
    monkeypatch.setattr(mcp_mod, "_mark_live_sessions", MagicMock())
    return tmp_path


def _disk_full_for(monkeypatch, file: str, server: str) -> None:
    """The disk is full once *server* is about to be saved in *file*."""
    publish = mcp_mod._publish

    def full(path, data):
        if path.name == file and server in data["mcpServers"]:
            raise OSError(errno.ENOSPC, "No space left on device", f"{path}.tmp")
        return publish(path, data)

    monkeypatch.setattr(mcp_mod, "_publish", full)


async def _apply(*changes: dict) -> tuple[int, dict]:
    resp = await mcp_mod.api_mcp_apply(_make_request({"changes": list(changes)}))
    return resp.status, json.loads(resp.body)


def _saved(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))["mcpServers"] if path.exists() else {}


@pytest.mark.asyncio
async def test_the_file_and_every_change_left_out_are_named(home, monkeypatch):
    """The disk fills up on the second of three: the first still reaches the sessions."""
    _disk_full_for(monkeypatch, "mc.json", "b")

    answer = await _apply(*({"name": n, "kirocrew": True} for n in "abc"))

    assert answer == (
        500,
        {
            "error": f"Not saved for b, c: {NO_SPACE.format('mc.json')}",
            "code": "config_write_failed",
        },
    )
    assert set(_saved(home / "mc.json")) == {"a"}
    assert mcp_mod.rebuild_agent_config_reporting.call_count == 1
    assert mcp_mod._mark_live_sessions.call_count == 1


@pytest.mark.asyncio
async def test_a_second_change_for_the_same_server_is_not_hidden_by_the_first(home, monkeypatch):
    _disk_full_for(monkeypatch, "kiro.json", "a")

    status, body = await _apply({"name": "a", "kirocrew": True}, {"name": "a", "kiroGlobal": True})

    assert (status, body.get("error")) == (500, f"Not saved for a: {NO_SPACE.format('kiro.json')}")


@pytest.mark.asyncio
async def test_a_change_refused_before_the_failure_keeps_its_own_reason(home, monkeypatch):
    _disk_full_for(monkeypatch, "mc.json", "b")

    status, body = await _apply(
        {"name": "unknown", "kiroGlobal": True}, {"name": "b", "kirocrew": True}
    )

    assert (status, body["error"]) == (
        500,
        f"Not saved for b: {NO_SPACE.format('mc.json')} Not saved for unknown: the entry "
        "changed in a file. Check the list, then try again.",
    )


@pytest.mark.asyncio
async def test_a_change_saved_in_part_still_reaches_the_open_chats(home, monkeypatch):
    """Switched off here, then the shared file fails: an open chat must drop the server."""
    entry = {"mcpServers": {"a": {"command": "a"}}}
    (home / "mc.json").write_text(json.dumps(entry), encoding="utf-8")
    _disk_full_for(monkeypatch, "kiro.json", "a")

    status, _body = await _apply({"name": "a", "kirocrew": False, "kiroGlobal": True})

    assert status == 500
    assert _saved(home / "mc.json")["a"]["disabled"] is True
    assert mcp_mod._mark_live_sessions.call_count == 1

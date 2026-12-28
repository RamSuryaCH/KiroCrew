"""A pressed Update asks once for what the new version gains at once (``apps.update_ask``).

``test/fixtures/app_update_added.json`` names every such permission. The dashboard's test
reads the same file and pins that each has words, so a new permission cannot be added
without someone deciding whether an update waits for it and what the person reads.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.apps import update_ask, update_consent
from kiro_crew.apps.manifest import AppManifest

_ADDED = json.loads(
    (Path(__file__).parent / "fixtures" / "app_update_added.json").read_text(encoding="utf-8")
)
_BASE: dict[str, Any] = {
    "name": "demo",
    "version": "1.0.0",
    "displayName": "Demo",
    "description": "x",
    "author": "x",
}


def _manifest(version: str = "1.0.0", **extra: Any) -> AppManifest:
    return AppManifest.from_dict({**_BASE, "version": version, **extra})


class TestWhatCounts:
    def test_the_fixture_names_every_permission_that_works_at_once(self):
        from kiro_crew.apps.manager_records import STAGED_GRANT_FAMILIES

        compared = {
            *update_consent._LIST_FIELDS,
            *update_consent._BOOL_FIELDS,
            *("browserRecipes", "chatLaunch", "memory"),
        }
        at_once = compared - set(STAGED_GRANT_FAMILIES) - set(update_ask._SESSION_CONTROL)
        assert set(_ADDED["permissions"]) == at_once

    def test_everything_new_is_listed_and_nothing_else(self):
        # A named ``mcpTools`` list widens only against another list.
        old = _manifest(permissions={"mcpTools": ["list_skills"]})
        added = update_ask.additions(old, _manifest("2.0.0", **_ADDED))
        assert added["permissions"] == _ADDED["permissions"]
        assert [w["id"] for w in added["desktop"]["windows"]] == ["pet"]
        assert [s["id"] for s in added["desktop"]["shortcuts"]] == ["grab"]
        assert update_ask.additions(_manifest(**_ADDED), _manifest("2.0.0", **_ADDED)) == {}

    def test_a_grant_that_waits_on_the_apps_page_is_not_asked_twice(self):
        new = _manifest(
            "2.0.0", permissions={"api": ["/api/chat"], "pods": True, "sessionApproval": True}
        )
        assert update_ask.additions(_manifest(), new) == {}

    @pytest.mark.parametrize("value", [False, None])
    def test_memory_turned_off_in_words_asks_nothing(self, value):
        assert update_ask.additions(_manifest(), _manifest(permissions={"memory": value})) == {}

    def test_only_the_new_entries_and_windows_are_named(self):
        window = {"id": "pet", "entry": "pet.mjs", "kind": "overlay"}
        old = _manifest(permissions={"exposeToApps": ["a"]}, desktop={"windows": [window]})
        second = {"id": "chat", "entry": "c.mjs", "kind": "panel", "width": 400, "height": 500}
        new = _manifest(
            permissions={"exposeToApps": ["a", "b"]}, desktop={"windows": [window, second]}
        )
        added = update_ask.additions(old, new)
        assert added["permissions"] == {"exposeToApps": ["b"]}
        assert [w["id"] for w in added["desktop"]["windows"]] == ["chat"]

    def test_every_added_thing_has_a_line_for_the_terminal(self):
        lines = update_ask.added_lines(_ADDED)
        whole = [line for line in lines if not line.startswith("  ")]
        assert len(whole) == len(_ADDED["permissions"]) + 2
        assert not set(lines) & set(_ADDED["permissions"])

    def test_a_line_leaves_out_nothing_of_a_long_list(self):
        tools = [f"tool_{n}_{'x' * 200}" for n in range(40)]
        lines = update_ask.added_lines({"permissions": {"mcpTools": tools}})
        assert all(len(line) < 2_000 for line in lines)
        assert all(any(tool in line for line in lines) for tool in tools)

    def test_a_line_says_what_about_a_known_thing_is_new(self):
        shortcut = {"id": "s", "accelerator": "Alt+M", "platformAccelerators": {"macos": "Cmd+M"}}
        windows = [{"id": "pet", "openOnEnable": True, "displays": "all"}, {"id": "chat"}]
        launch = {"keyPrefix": "demo-", "agents": ["a"], "folder": "F", "memoryModes": ["off"]}
        lines = update_ask.added_lines(
            {
                "permissions": {"chatLaunch": {**launch, "ownKey": True}},
                "desktop": {"windows": windows, "shortcuts": [shortcut]},
            }
        )
        assert lines == [
            "Open chats for you with: a",
            "  under the chat key demo or demo-...",
            "  in the folder F",
            "  memory: off",
            "Desktop windows: pet (opens by itself, over every display), chat",
            "Keyboard shortcuts that work in every program: Alt+M / Cmd+M on macos",
        ]


class TestTheYes:
    def test_it_covers_one_version_and_one_list(self):
        old, new = _manifest(), _manifest("2.0.0", permissions={"cron": True})
        assert update_ask.question(old, new) is None  # nobody pressed Update
        with update_ask.asking(None):
            asks = update_ask.question(old, new)
        assert asks is not None and asks["added"] == {"permissions": {"cron": True}}
        with update_ask.asking(asks["consent"]):
            assert update_ask.question(old, new) is None
            later = _manifest("2.0.1", permissions={"cron": True})
            more = _manifest("2.0.0", permissions={"cron": True, "spawn": True})
            assert update_ask.question(old, later) is not None
            assert update_ask.question(old, more) is not None

    def test_an_installed_manifest_that_cannot_be_read_makes_all_of_it_new(self):
        with update_ask.asking(None):
            asks = update_ask.question(None, _manifest(permissions={"cron": True}))
        # Its tool list too: an empty one means every tool, and what it was is not known.
        assert asks is not None and asks["added"] == {"permissions": {"cron": True, "mcpTools": []}}

    def test_an_early_look_leaves_a_request_with_a_digest_to_the_last_check(self):
        old, new = _manifest(), _manifest("2.0.0", permissions={"cron": True})
        with update_ask.asking(None):
            assert update_ask.question(old, new, early=True) is not None
        with update_ask.asking("of another list"):
            assert update_ask.question(old, new, early=True) is None
            assert update_ask.question(old, new) is not None


@pytest.fixture()
def home(tmp_path, monkeypatch):
    from apps_routes_coverage_helpers import _setup_env

    return _setup_env(tmp_path, monkeypatch)


@pytest.fixture()
def stopped(monkeypatch):
    """The backend stops an update made, in order."""
    import kiro_crew.apps.routes as routes_mod

    calls: list[str] = []
    monkeypatch.setattr(routes_mod, "stop_app_backend", calls.append)
    monkeypatch.setattr(routes_mod, "start_app_backend", lambda n: None)
    return calls


def _installed_version() -> str:
    from apps_routes_coverage_helpers import APP

    from kiro_crew.apps.manager import get_app_manifest

    manifest = get_app_manifest(APP)
    assert manifest is not None
    return manifest.version


class TestALocalFolder:
    @staticmethod
    def _publish(tmp_path, **changes: Any) -> None:
        from apps_routes_coverage_helpers import APP

        path = tmp_path / "source" / APP / "app.json"
        manifest = json.loads(path.read_text(encoding="utf-8"))
        path.write_text(json.dumps({**manifest, **changes}), encoding="utf-8")

    @pytest.mark.asyncio
    async def test_it_asks_before_the_app_is_stopped_then_updates(self, tmp_path, home, stopped):
        from apps_routes_coverage_helpers import APP, _install

        from kiro_crew.apps.routes_install import apply_app_update

        _install(tmp_path)
        self._publish(tmp_path, version="1.1.0", permissions={"network": True})

        status, body = await apply_app_update(APP)
        assert (status, body["code"]) == (409, update_ask.ASK_CODE)
        assert (body["version"], body["added"]) == ("1.1.0", {"permissions": {"network": True}})
        assert (stopped, _installed_version()) == ([], "1.0.0")

        status, body = await apply_app_update(APP, permissions_consent=body["consent"])
        assert status == 200, body
        assert _installed_version() == "1.1.0"

    @pytest.mark.asyncio
    async def test_a_yes_to_an_older_list_asks_again(self, tmp_path, home, stopped):
        from apps_routes_coverage_helpers import APP, _install

        from kiro_crew.apps.routes_install import apply_app_update

        _install(tmp_path)
        self._publish(tmp_path, version="1.1.0", permissions={"network": True})
        _, first = await apply_app_update(APP)
        self._publish(tmp_path, version="1.1.0", permissions={"network": True, "cron": True})

        status, body = await apply_app_update(APP, permissions_consent=first["consent"])
        assert (status, body["code"]) == (409, update_ask.ASK_CODE)
        assert body["added"] == {"permissions": {"network": True, "cron": True}}
        assert (stopped, _installed_version()) == ([], "1.0.0")

    @pytest.mark.asyncio
    async def test_an_update_that_adds_nothing_does_not_ask(self, tmp_path, home, stopped):
        from apps_routes_coverage_helpers import APP, _install

        from kiro_crew.apps.routes_install import apply_app_update

        _install(tmp_path, permissions={"network": True})
        self._publish(tmp_path, version="1.1.0")
        status, body = await apply_app_update(APP)
        assert status == 200, body
        assert _installed_version() == "1.1.0"

    @pytest.mark.asyncio
    async def test_update_app_has_the_last_word(self, tmp_path, home, stopped, monkeypatch):
        """A folder that changes after the first look is asked for in ``update_app`` itself."""
        from apps_routes_coverage_helpers import APP, _install

        from kiro_crew.apps.routes_install import apply_app_update

        _install(tmp_path)
        self._publish(tmp_path, version="1.1.0", permissions={"network": True})
        monkeypatch.setattr(update_ask, "folder_question", lambda name, source: None)
        status, body = await apply_app_update(APP)
        assert (status, body["code"]) == (409, update_ask.ASK_CODE)
        assert body["consent"] and _installed_version() == "1.0.0"


class TestARegistry:
    @pytest.fixture()
    def published(self, monkeypatch):
        """A registry whose newest version adds a schedule; the clone is recorded."""
        from apps_routes_coverage_helpers import APP

        import kiro_crew.apps.registry as registry
        import kiro_crew.apps.routes as routes_mod

        entry = {"name": APP, "repo": "https://example.com/cov-test-app.git", "branch": "main"}
        manifest = {**_BASE, "name": APP, "version": "1.1.0", "permissions": {"cron": True}}
        cloned: list[str] = []

        async def _fetch(*args: Any, **kwargs: Any) -> dict:
            return manifest

        async def _clone(*args: Any, **kwargs: Any) -> dict:
            cloned.append("clone")
            return {"ok": False, "name": APP, "error": "stop here"}

        monkeypatch.setattr(routes_mod, "git_unavailable_refusal", lambda n: None)
        monkeypatch.setattr(registry, "git_unavailable_refusal", lambda n: None)
        monkeypatch.setattr(registry, "_resolve_install_entry", lambda n: (entry, ""))
        monkeypatch.setattr(registry, "repository_bound_grant_denied", lambda n, **k: "")
        monkeypatch.setattr(registry, "_fetch_app_manifest", _fetch)
        monkeypatch.setattr(registry, "_clone_build_app", _clone)
        return cloned

    @pytest.mark.asyncio
    async def test_it_asks_before_the_clone(self, tmp_path, home, stopped, published):
        from apps_routes_coverage_helpers import APP, _install

        from kiro_crew.apps.routes_install import apply_app_update

        _install(tmp_path)
        source = f"registry:{APP}"
        status, body = await apply_app_update(APP, source=source)
        assert (status, body["code"]) == (409, update_ask.ASK_CODE)
        assert (published, stopped) == ([], [])

        _, body = await apply_app_update(APP, source=source, permissions_consent=body["consent"])
        assert (published, body["error"]) == (["clone"], "stop here")

    @pytest.mark.asyncio
    async def test_a_missing_trust_is_answered_with_the_same_list(
        self, tmp_path, home, stopped, published, monkeypatch
    ):
        """So one window can ask for the trust and for what is new."""
        from apps_routes_coverage_helpers import APP, _install

        import kiro_crew.apps.registry as registry
        from kiro_crew.apps.routes_install import apply_app_update

        _install(tmp_path)
        monkeypatch.setattr(registry, "app_execution_denied", lambda n, **k: "not trusted")
        _, body = await apply_app_update(APP, source=f"registry:{APP}")
        assert body["code"] == "app_execution_denied"
        assert body["added"] == {"permissions": {"cron": True}} and body["consent"]

    @pytest.mark.asyncio
    async def test_the_store_routes_ask_too(self, tmp_path, home, stopped, published, monkeypatch):
        from aiohttp.test_utils import TestClient, TestServer
        from apps_routes_coverage_helpers import APP, _install, _make_app

        _install(tmp_path)
        async with TestClient(TestServer(_make_app(dashboard_user="owner"))) as client:
            reply = await client.post("/api/apps/registry/install", json={"name": APP})
            body = await reply.json()
            assert (reply.status, body["code"]) == (409, update_ask.ASK_CODE)

            stream = await client.post("/api/apps/registry/install-stream", json={"name": APP})
            assert update_ask.ASK_CODE in await stream.text()

            yes = {"name": APP, "permissionsConsent": body["consent"]}
            await client.post("/api/apps/registry/install", json=yes)
            await (await client.post("/api/apps/registry/install-stream", json=yes)).text()
        assert published == ["clone", "clone"]


@pytest.mark.asyncio
async def test_a_row_without_a_pin_is_asked_on_the_clone_before_the_build(
    tmp_path, home, monkeypatch
):
    """Its earlier answer can come from the installed checkout, which names nothing new."""
    from unittest.mock import MagicMock

    from apps_routes_coverage_helpers import APP, _install

    import kiro_crew.apps.registry as registry

    _install(tmp_path)
    monkeypatch.setattr(registry, "sel", lambda: MagicMock())
    monkeypatch.setattr(registry, "app_source_dir", lambda n: tmp_path / "app-sources" / n)

    async def _clone(git_url, branch, dest, log_lines, **kwargs):
        dest.mkdir(parents=True, exist_ok=True)
        manifest = {**_BASE, "name": APP, "version": "1.1.0", "permissions": {"cron": True}}
        (dest / "app.json").write_text(json.dumps(manifest), encoding="utf-8")
        return None

    built: list[str] = []

    async def _build(*args: Any, **kwargs: Any) -> dict:
        built.append("build")
        return {"ok": True}

    monkeypatch.setattr(registry, "_git_clone_or_pull", _clone)
    monkeypatch.setattr(registry, "_run_app_build", _build)
    with update_ask.asking(None):
        result = await registry._clone_build_app("https://example.com/demo.git", APP, [])
    assert (result["code"], built) == (update_ask.ASK_CODE, [])
    with update_ask.asking(result["consent"]):
        result = await registry._clone_build_app("https://example.com/demo.git", APP, [])
    assert (result["ok"], built) == (True, ["build"])


class TestTheTerminal:
    @pytest.fixture()
    def gateway(self, monkeypatch):
        """A gateway that waits for the yes ``abc``; what it was sent."""
        import kiro_crew.app_lifecycle_client as client

        sent: list[Any] = []

        def _toggle(name, action, *, payload=None):
            sent.append(payload)
            if (payload or {}).get("permissionsConsent") == "abc":
                return {"ok": True, "name": name, "message": "updated"}
            asks = {"version": "2.0.0", "added": {"permissions": {"cron": True}}, "consent": "abc"}
            raise client.AppGatewayError("asks for more", code=update_ask.ASK_CODE, asks=asks)

        monkeypatch.setattr(client, "toggle_app", _toggle)
        monkeypatch.setattr("kiro_crew.sandbox_launch_mark.launched_in_sandbox", lambda: False)
        monkeypatch.setattr("kiro_crew.cli_app_update.agent_confinement_evidence", lambda: None)
        return sent

    @staticmethod
    def _update(approved: bool = False) -> Any:
        from kiro_crew import cli_app_update

        return cli_app_update.update("demo", {"source": "/x"}, approved=approved)

    @pytest.mark.parametrize("typed, goes_on", [("y", True), ("", False), ("n", False)])
    def test_it_lists_and_asks(self, gateway, monkeypatch, capsys, typed, goes_on):
        monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)
        monkeypatch.setattr("builtins.input", lambda prompt: typed)
        if goes_on:
            assert self._update() is not None
            assert gateway[-1] == {"source": "/x", "permissionsConsent": "abc"}
        else:
            with pytest.raises(SystemExit):
                self._update()
            assert gateway == [{"source": "/x"}]
        assert "demo 2.0.0 can also:\n  - Run on a schedule" in capsys.readouterr().out

    def test_the_flag_stands_for_the_yes(self, gateway, capsys):
        assert self._update(approved=True) is not None
        assert "Run on a schedule" in capsys.readouterr().out

    def test_with_no_terminal_and_no_flag_nothing_is_updated(self, gateway, monkeypatch, capsys):
        monkeypatch.setattr("sys.stdin.isatty", lambda: False, raising=False)
        with pytest.raises(SystemExit):
            self._update()
        assert "--approve-permissions" in capsys.readouterr().err
        assert gateway == [{"source": "/x"}]

    def test_a_hidden_character_in_a_name_is_shown(self, gateway, capsys):
        from kiro_crew import cli_app_update

        added = {"permissions": {"exposeToApps": ["a\u202eb"]}}
        cli_app_update._list("demo", {"version": "2.0.0", "added": added})
        assert "a[U+202E]b" in capsys.readouterr().out

    def test_more_about_an_entry_has_no_dash_of_its_own(self, capsys):
        from kiro_crew import cli_app_update

        added = {"permissions": {"chatLaunch": {"agents": ["demo"], "keyPrefix": "demo-"}}}
        cli_app_update._list("demo", {"version": "2.0.0", "added": added})
        shown = capsys.readouterr().out
        assert "  - Open chats for you with: demo\n      under the chat key demo-...\n" in shown

    @pytest.mark.parametrize("mark, evidence", [(True, None), (False, "in the agents' slice")])
    def test_an_agent_cannot_say_yes_even_with_the_flag(
        self, gateway, monkeypatch, capsys, mark, evidence
    ):
        monkeypatch.setattr("kiro_crew.sandbox_launch_mark.launched_in_sandbox", lambda: mark)
        monkeypatch.setattr("kiro_crew.cli_app_update.agent_confinement_evidence", lambda: evidence)
        with pytest.raises(SystemExit):
            self._update(approved=True)
        assert "An agent cannot allow this" in capsys.readouterr().err
        assert gateway == [{"source": "/x"}]

"""A turn whose grant ended, was paused or ran out is stopped until it has really ended.

The first stop can have no effect: the engine takes it and the turn runs on, never answers
it, or the stop itself raises. Each way a grant's turn is stopped tries again. The routes
and ``stop_slot_turn`` are the real ones; the session manager's ``stop_turn`` is a stand-in.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest
from test_crew_api_pause_stops_turns import _view
from test_crew_api_response_cancel import _read, _Running, _running
from test_crew_api_responses import _hermetic_home  # noqa: F401  (autouse: its own data home)
from test_crew_api_responses import AS_OWNER
from test_crew_api_responses import client as _responses_client

from kiro_crew.dashboard import crew_api_response_cancel as cancel
from kiro_crew.dashboard import crew_api_responses as responses
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard.crew_api_auth import APP_CREDENTIAL_APP_PREFIX
from kiro_crew.dashboard.crew_api_response_records import STORE_KEY
from kiro_crew.testing.wait import async_wait_until, await_until

client = _responses_client  # the route fixture of the POST tests
GRANT = "grt_0123456789abcdef"
DELETED = {"id": GRANT, "object": "grant", "deleted": True}


@pytest.fixture(autouse=True)
def _soon(_floor_monkeypatch) -> None:
    _floor_monkeypatch.setattr(  # flake-ok: a pause, no deadline
        cancel, "STOP_RETRY_SECS", 0.01, raising=False
    )
    _floor_monkeypatch.setattr(  # flake-ok: a pause, no deadline
        cancel, "STOP_RETRY_MAX_SECS", 0.02, raising=False
    )


@pytest.fixture
def _no_budget(monkeypatch) -> None:
    """No wait for a stop: the next one is a hard one."""
    monkeypatch.setattr(  # flake-ok: no wait is the case; the turn ends only when stopped
        cancel, "native_cancel_ack_timeout_secs", lambda: 0
    )


@pytest.fixture
def grants(monkeypatch) -> Mock:
    store = Mock(spec=["revoke_grant", "update", "ends_at"])
    store.revoke_grant.return_value = True
    store.update.return_value = (_view(), True)
    store.ends_at.return_value = 0
    monkeypatch.setattr(la, "gateway_local_authorization", lambda: store)
    return store


async def _revoke(client, _running: _Running) -> None:
    answer = await client.delete(f"/v1/crew/owner/grants/{GRANT}", headers=AS_OWNER)
    assert (answer.status, await answer.json()) == (200, DELETED)


async def _pause(client, _running: _Running) -> None:
    answer = await client.patch(
        f"/v1/crew/owner/grants/{GRANT}", json={"status": "paused"}, headers=AS_OWNER
    )
    assert answer.status == 200
    assert (await answer.json())["status"] == "paused"


async def _run_out(client, running: _Running) -> None:
    store = client.app[STORE_KEY]
    remote = SimpleNamespace(grant_id=GRANT, expires_at=0)
    await responses._stop_when_expired(client.state, store, store.live[running.id], remote)


WAYS = [_revoke, _pause, _run_out]


class _Engine:
    """The session manager's stop: *first* is what the first call does, and a later one
    ends the turn once :attr:`ends` is set."""

    def __init__(self, running: _Running, first: str) -> None:
        self.running, self.first = running, first
        self.forced: list[bool] = []
        self.ends = asyncio.Event()
        sessions = running.client.state.sessions
        sessions.stop_turn = self
        sessions.compaction_in_flight = lambda _key: False

    async def __call__(self, _key: str, *, force: bool = False, **kwargs: Any) -> str:
        self.forced.append(force)
        if len(self.forced) == 1:
            if self.first == "raises":
                raise RuntimeError("the stop failed")
            if self.first == "taken":  # acknowledged, and the turn runs on
                await kwargs["on_soft"]()
            return "soft"
        await self.ends.wait()
        self.running.slot.task.cancel()
        return "hard" if force else "soft"


async def _stopped_once(client, first: str) -> tuple[_Running, _Engine]:
    running = await _running(client)
    running.slot._app = f"{APP_CREDENTIAL_APP_PREFIX}{GRANT}"
    return running, _Engine(running, first)


@pytest.mark.asyncio
@pytest.mark.parametrize("first", ["taken", "unanswered", "raises"])
@pytest.mark.parametrize("way", WAYS)
async def test_a_stop_without_effect_is_tried_again_until_the_turn_has_ended(
    client, grants, _no_budget, way, first
) -> None:
    running, engine = await _stopped_once(client, first)
    await way(client, running)
    await async_wait_until(lambda: len(engine.forced) > 1)
    # Nothing says it stopped while it runs.
    assert client.app[STORE_KEY].live[running.id]["response"]["status"] == "in_progress"
    assert engine.forced == [False, True]
    engine.ends.set()
    assert (await running.answer())["status"] == "cancelled"
    assert (await _read(client, running.id))["status"] == "cancelled"
    assert client.app[STORE_KEY].live == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("way", WAYS)
async def test_a_turn_with_time_left_is_asked_again_and_not_killed(client, grants, way) -> None:
    running, engine = await _stopped_once(client, "taken")
    engine.ends.set()
    await way(client, running)
    assert (await running.answer())["status"] == "cancelled"
    assert engine.forced == [False, False]


@pytest.mark.asyncio
async def test_a_kill_that_raises_is_tried_again(client, grants, _no_budget) -> None:
    running, engine = await _stopped_once(client, "unanswered")

    async def _fails_once(key: str, *, force: bool = False, **kwargs: Any) -> str:
        if engine.forced == [False]:
            engine.forced.append(force)
            raise RuntimeError("the kill failed")
        return await engine(key, force=force, **kwargs)

    client.state.sessions.stop_turn = _fails_once
    engine.ends.set()
    await _revoke(client, running)
    assert (await running.answer())["status"] == "cancelled"
    assert engine.forced == [False, True, True]


# -- the stop alone ------------------------------------------------------------------------


def _entry(key: str) -> dict[str, Any]:
    slot = SimpleNamespace(key=key, _app=f"{APP_CREDENTIAL_APP_PREFIX}{GRANT}", turn_running=True)
    return {"slot": slot, "stream": None, "ended": asyncio.get_running_loop().create_future()}


def _stops(monkeypatch, stop: Any) -> list[str]:
    asked: list[str] = []

    async def _stop(_state, _request, key, _stop_turn, *, refused=None) -> None:
        asked.append(key)
        await stop(key, asked.count(key))

    monkeypatch.setattr(cancel, "stop_turn_refusing_its_approvals", _stop)
    return asked


async def _stop_all(state: Any, *entries: dict[str, Any]) -> int:
    store = SimpleNamespace(live={})
    return await cancel._stop_turns_of_grant(state, store, GRANT, entries=list(entries))


@pytest.mark.asyncio
async def test_a_stop_that_hangs_holds_up_no_other_turn_and_no_harder_stop(
    monkeypatch, _no_budget
) -> None:
    hung, other = _entry("resp-hung"), _entry("resp-other")
    never = asyncio.Event()

    async def _stop(key: str, times: int) -> None:
        if key == "resp-hung" and times == 1:
            await never.wait()
        (hung if key == "resp-hung" else other)["ended"].set_result(None)

    asked = _stops(monkeypatch, _stop)
    assert await _stop_all(None, hung, other) == 2
    await await_until(other["ended"], what="the other turn's stop")
    await await_until(hung["ended"], what="the harder stop of the hung one")
    never.set()
    assert (asked.count("resp-hung"), asked.count("resp-other")) == (2, 1)


@pytest.mark.asyncio
async def test_a_turn_stopped_twice_is_tried_again_by_one_of_them(monkeypatch, _no_budget) -> None:
    entry = _entry("resp-a")
    started: list[Any] = []
    retry = cancel._stop_until_ended

    async def _counted(*args: Any) -> None:
        started.append(args)
        await retry(*args)

    async def _stop(_key: str, times: int) -> None:
        if times == 4:
            entry["ended"].set_result(None)

    monkeypatch.setattr(cancel, "_stop_until_ended", _counted)
    asked = _stops(monkeypatch, _stop)
    assert await _stop_all(None, entry) == await _stop_all(None, entry) == 1
    await await_until(entry["ended"], what="the end of the turn")
    assert (len(started), len(asked)) == (1, 4)


@pytest.mark.asyncio
async def test_a_gateway_that_stops_tries_no_more(monkeypatch, _no_budget) -> None:
    entry = _entry("resp-a")

    async def _stop(_key: str, _times: int) -> None:
        return None

    asked = _stops(monkeypatch, _stop)
    state = SimpleNamespace(_crew_api_bot_wakes=SimpleNamespace(stopping=True))
    tried = asyncio.get_running_loop().create_future()
    tried.set_result(None)
    retrying = asyncio.ensure_future(cancel._stop_until_ended(state, None, entry, tried))
    await await_until(retrying, what="the end of the retry")
    assert asked == [] and not entry["ended"].done()


@pytest.mark.asyncio
async def test_a_turn_between_two_attempts_is_not_stopped_again(monkeypatch, _no_budget) -> None:
    entry = _entry("resp-a")
    entry["slot"].turn_running = False
    waits: list[float] = []
    wait = asyncio.wait

    async def _wait(of: Any, *, timeout: float | None = None) -> Any:
        waits.append(timeout or 0)
        if len(waits) == 4:
            entry["ended"].set_result(None)
        return await wait(of, timeout=timeout)

    async def _stop(_key: str, _times: int) -> None:
        return None

    asked = _stops(monkeypatch, _stop)
    monkeypatch.setattr(cancel, "asyncio", SimpleNamespace(**{**vars(asyncio), "wait": _wait}))
    tried = asyncio.get_running_loop().create_future()
    tried.set_result(None)
    await cancel._stop_until_ended(None, None, entry, tried)
    assert asked == []
    # Twice as long each time, up to the limit.
    assert waits == [0.01, 0.02, 0.02, 0.02]

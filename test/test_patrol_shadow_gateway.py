"""The gateway's half of the patrol shadow: off by default, read-only on the loop table.

Fakes stand in for the AutoNudge service and its loops; the shadow's own source is the
real one or a recorder. Nothing here starts a gateway.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from kiro_crew.dashboard import patrol_shadow
from kiro_crew.events.ledger_source import OldFire


@pytest.fixture(autouse=True)
def _isolated(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    _floor_monkeypatch.delenv(patrol_shadow.ENV, raising=False)
    yield
    patrol_shadow.stop()


def _loop(loop_id="nl-1", board="chat-conductor", **over):
    monitor = SimpleNamespace(
        kind="work-ledger",
        version=1,
        wakes=over.pop("wakes", 0),
        floor_ticks=over.pop("floor_ticks", 0),
        gate_fallbacks=over.pop("gate_fallbacks", 0),
        quiet_streak=over.pop("quiet_streak", 0),
        ledger_delivered_revision="",
    )
    fields = dict(
        id=loop_id,
        slot_key=board,
        active=True,
        stopped_reason="",
        approval_stalled=False,
        last_fire_ts=100.0,
        created_ts=50.0,
        ledger_seen_fp="",
        consecutive_start_failures=0,
        consecutive_failed_cycles=0,
        monitor=monitor,
    )
    fields.update(over)
    return SimpleNamespace(**fields)


class _Svc:
    def __init__(self, loops):
        self.loops = loops
        self.observers = []

    _memory_held: dict = {}

    def list_all(self):
        return list(self.loops)

    def subscribe(self, cb):
        self.observers.append(cb)


class _Recorder:
    def __init__(self):
        self.fires: list[OldFire] = []

    def note_old_fire(self, fire):
        self.fires.append(fire)

    def note_old_charge(self, *_args):
        pass


def test_off_by_default_nothing_is_made(tmp_path):
    svc = _Svc([_loop()])

    async def run():
        patrol_shadow.start(svc)

    asyncio.run(run())
    assert svc.observers == []
    assert patrol_shadow._ACTIVE is None
    assert not (tmp_path / "home" / "events").exists()


def test_a_delivered_turn_is_named_by_the_counters_that_moved():
    loop = _loop(wakes=2, floor_ticks=1)
    recorder = _Recorder()
    shadow = patrol_shadow.PatrolShadow(_Svc([loop]), recorder)  # type: ignore[arg-type]
    loop.monitor.wakes, loop.last_fire_ts = 3, 400.0
    shadow.on_event("fired", loop)
    loop.monitor.floor_ticks, loop.monitor.gate_fallbacks, loop.last_fire_ts = 2, 1, 900.0
    shadow.on_event("fired", loop)
    shadow.on_event("updated", loop)
    shadow._pool.shutdown(wait=True)
    assert recorder.fires == [
        OldFire("chat-conductor", 400.0, 100.0, frozenset({"wake"})),
        OldFire("chat-conductor", 900.0, 400.0, frozenset({"floor", "fallback"})),
    ]


def test_a_loop_made_after_the_start_counts_from_zero():
    recorder = _Recorder()
    svc = _Svc([])
    shadow = patrol_shadow.PatrolShadow(svc, recorder)  # type: ignore[arg-type]
    shadow.on_event("fired", _loop(wakes=1, last_fire_ts=70.0))
    shadow.on_event("fired", _loop(loop_id="nl-2", monitor=SimpleNamespace(kind="gh-pr")))
    shadow._pool.shutdown(wait=True)
    assert recorder.fires == [OldFire("chat-conductor", 70.0, 50.0, frozenset({"wake"}))]


def test_the_old_patrols_state_is_read_not_written():
    svc = _Svc(
        [
            _loop(),
            _loop(loop_id="nl-2", board="chat-b", active=False, stopped_reason="user-stopped"),
            _loop(loop_id="nl-3", board="chat-c", approval_stalled=True),
            _loop(loop_id="nl-4", board="chat-d", consecutive_failed_cycles=2),
        ]
    )
    svc._memory_held = {"nl-4": "critical"}
    before = [vars(loop).copy() for loop in svc.loops]
    shadow = patrol_shadow.PatrolShadow(svc, _Recorder())  # type: ignore[arg-type]
    patrols = shadow.patrols()
    shadow.close()
    assert {board: (old.state, old.loop_id) for board, old in patrols.items()} == {
        "chat-conductor": ("active", "nl-1"),
        "chat-b": ("stopped:user-stopped", "nl-2"),
        "chat-c": ("held:approval", "nl-3"),
        "chat-d": ("held:memory", "nl-4"),
    }
    assert patrols["chat-d"].failures == 2
    assert [vars(loop) for loop in svc.loops] == before


def test_closing_removes_the_charge_observer():
    from kiro_crew import ledger_wake

    shadow = patrol_shadow.PatrolShadow(_Svc([]), _Recorder())  # type: ignore[arg-type]
    assert len(ledger_wake._CHARGE_OBSERVERS) == 1
    shadow.close()
    assert ledger_wake._CHARGE_OBSERVERS == []


def test_an_observer_fault_never_reaches_the_service(monkeypatch):
    class _Broken:
        def on_event(self, *_args):
            raise RuntimeError("shadow defect")

    monkeypatch.setattr(patrol_shadow, "_ACTIVE", _Broken())
    patrol_shadow._observe("fired", _loop())


def test_on_it_installs_one_observer_and_one_task_and_stops(monkeypatch):
    monkeypatch.setenv(patrol_shadow.ENV, "1")
    svc = _Svc([_loop()])
    svc._worker_running = svc._worker_closed = lambda _k: False
    svc._worker_looping = svc._worker_loop_held = lambda _k: False
    svc._worker_background = lambda _k: None

    async def run():
        patrol_shadow.start(svc)
        patrol_shadow.start(svc)
        task = patrol_shadow._ACTIVE.task
        patrol_shadow.stop()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())
    assert len(svc.observers) == 1
    assert patrol_shadow._ACTIVE is None

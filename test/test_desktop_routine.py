"""A scheduled job that works in apps: who may make one, and how a run of it goes.

The cron tool and the turn are stand-ins; the hold runs on fakes; the chats are real
slots.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, Iterator

import pytest

from kiro_crew.computer_use.desktop_agent import hold as hold_mod
from kiro_crew.computer_use.desktop_agent.hold import Hold
from kiro_crew.dashboard import desktop_routine as routine
from kiro_crew.dashboard import mate_welcome
from kiro_crew.dashboard.desktop_run import Ask
from kiro_crew.dashboard.handlers import computer_use_desktop_agent as desk
from kiro_crew.dashboard.handlers import desktop_agent_sessions_routes as panel_routes
from kiro_crew.dashboard.state_parts.chat_slot import _ChatSlot
from kiro_crew.dashboard.state_parts.slot_directory import SlotOrigin
from kiro_crew.testing.wait import async_wait_until

JOB = SimpleNamespace(id="job1", name="Weekday summary", message="Write my summary in Notes.")
ARGS = {
    "name": "Weekday summary",
    "message": "Write my summary in Notes.",
    "cron_expr": "0 9 * * 1-5",
    "works_in_apps": True,
}


class _State:
    def __init__(self) -> None:
        self._slots: dict[str, _ChatSlot] = {}
        self._background_tasks: set[asyncio.Task[Any]] = set()
        self.subagents = None

    def get_slot(self, name: str) -> Any:
        return self._slots.get(name)

    def get_or_create_slot(self, name: str, *, origin: Any = None) -> _ChatSlot:
        slot = self._slots.setdefault(name, _ChatSlot(name))
        slot._origin = origin
        return slot

    def push_slots_update(self) -> None:
        pass


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> Iterator[SimpleNamespace]:
    hold = Hold(idle_reader=lambda _t: 3600.0, frontmost=lambda _p: True)
    monkeypatch.setattr(hold, "_start_poller_locked", lambda: None)
    monkeypatch.setattr(hold_mod, "_HOLD", hold)
    monkeypatch.setattr(routine, "_LOOK_SECS", 0.0)
    state = _State()
    agent = desk.DesktopAgent(state, is_macos=lambda: True, hold=hold)
    agent.read_facts = lambda: desk.Facts(computer_use_on=True, preview=True)
    state._desktop_agent = agent  # type: ignore[attr-defined]
    chat = state.get_or_create_slot("desk", origin=SlotOrigin.DESKTOP_AGENT)
    made = SimpleNamespace(state=state, agent=agent, hold=hold, chat=chat, turns=[], here=True)

    def dispatch(_state: Any, slot: Any, prompt: str, **_kw: Any) -> bool:
        made.turns.append((slot, prompt))
        slot._task = asyncio.get_running_loop().create_future()
        return True

    async def takes_run(_state: Any) -> bool:
        return made.here

    monkeypatch.setattr(mate_welcome, "dispatch_hidden_turn", dispatch)
    monkeypatch.setattr(
        "kiro_crew.dashboard.state.append_and_surface", lambda *_a, **_k: {}, raising=True
    )
    monkeypatch.setattr(panel_routes, "panel_takes_run", takes_run)
    monkeypatch.setattr(routine, "_screen_locked", lambda: False)
    yield made
    for slot in state._slots.values():
        slot._task = None
    hold.reset()


async def _running(world: SimpleNamespace) -> _ChatSlot:
    await async_wait_until(lambda: bool(world.turns), describe=lambda: "the routine's turn")
    return world.turns[0][0]


# ── making one ──


@pytest.fixture
def stored(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    calls: list[Any] = []
    monkeypatch.setattr(
        routine, "_store", lambda key, args: calls.append((key, args)) or "Added job: job1."
    )
    return calls


def _person_asks(world: SimpleNamespace) -> None:
    """The panel's chat does the person's own request."""
    world.hold.start_run("dashboard:desk")
    world.chat._turn_owner_sent = True


@pytest.mark.asyncio
async def test_the_persons_request_makes_one_with_no_card_and_the_reply_says_what(
    world, stored
) -> None:
    """The state has no way to ask: a card would raise. The chat's own mode asks before the
    tool is called at all."""
    _person_asks(world)
    answer = await routine.add(world.state, "dashboard:desk", dict(ARGS))
    assert [key for key, _args in stored] == ["dashboard:desk"]
    assert answer.startswith("Added job: job1.")
    for said in ("routine's name", "when it runs", "the app it will work in", "remove it"):
        assert said in answer


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "source",
    [
        "a sub-agent",
        "a job",
        "a routine",
        "another chat",
        "an app",
        "a channel",
        "nobody named",
        "the panel's chat, no request going",
        "the panel's chat, its request paused",
        "the panel's chat, its request stopped",
        "the panel's chat, a request of its other chat",
        "the panel's chat, a report or someone else's words",
    ],
)
async def test_nothing_else_makes_one(world, stored, source: str) -> None:
    keys = {
        "a sub-agent": "subagent:a1",
        "a job": "cron:job1",
        "a routine": f"dashboard:{routine.CHAT_PREFIX}job1",
        "another chat": "dashboard:chat-1",
        "an app": "dashboard:app-1",
        "a channel": "slack:C1:1.0",
        "nobody named": "",
    }
    key = keys.get(source, "dashboard:desk")
    # Everything but the source is as in the person's own request.
    world.hold.start_run(key)
    world.chat._turn_owner_sent = True
    origins = {"a routine": SlotOrigin.DESKTOP_AGENT, "an app": SlotOrigin.APP}
    if key.startswith("dashboard:") and source in keys:
        other = world.state.get_or_create_slot(
            key.removeprefix("dashboard:"), origin=origins.get(source, SlotOrigin.USER)
        )
        other._turn_owner_sent = True
    if source.endswith("no request going"):
        world.hold.turn_ended("dashboard:desk")
    elif source.endswith("paused"):
        world.hold.pause()
    elif source.endswith("stopped"):
        world.hold.stop()
    elif source.endswith("other chat"):
        world.hold.start_run("dashboard:desk-2")
    elif source.endswith("words"):
        world.chat._turn_owner_sent = False
    assert await routine.add(world.state, key, dict(ARGS)) == routine.NOT_FROM_HERE
    assert stored == []


@pytest.mark.asyncio
async def test_it_takes_only_words_and_a_time(world, stored) -> None:
    _person_asks(world)
    for extra in ({"command": "ls"}, {"approval_mode": "auto"}, {"agent": "x"}):
        answer = await routine.add(world.state, "dashboard:desk", {**ARGS, **extra})
        assert answer.startswith("Error") and next(iter(extra)) in answer
    assert stored == []


def test_the_tools_answer_names_the_routine_and_its_time_and_no_other_place(
    tmp_path, monkeypatch
) -> None:
    from kiro_crew import mcp_cron
    from kiro_crew.cron import CronService

    monkeypatch.setattr(mcp_cron, "config_dir", lambda: tmp_path)
    answer = routine._store("dashboard:desk", dict(ARGS))
    assert not answer.startswith("Error"), answer
    [job] = CronService(tmp_path).list_jobs()
    assert routine.is_routine(job)
    assert "Weekday summary" in answer and "9:00" in answer
    assert "chat tab" not in answer and "bell" not in answer
    refused = routine._store("dashboard:desk", {**ARGS, "cron_expr": "not a time"})
    assert refused.startswith("Error") and len(CronService(tmp_path).list_jobs()) == 1


@pytest.mark.asyncio
async def test_the_field_survives_the_store(tmp_path) -> None:
    from kiro_crew.cron import CronService

    crons = CronService(tmp_path)
    kwargs = {"every_secs": 3600, "session_key": "dashboard:desk"}
    job = await asyncio.to_thread(
        lambda: crons.add_job("r", "do it", desktop_agent=routine.ROUTINE, **kwargs)
    )
    again = CronService(tmp_path).get_job(job.id)
    assert again is not None and routine.is_routine(again)


def test_the_job_is_stored_as_a_routine_at_its_very_time(monkeypatch) -> None:
    from kiro_crew import mcp_cron
    from kiro_crew.mcp_caller import current_caller

    seen: list[Any] = []

    def call(name: str, args: dict[str, Any]) -> str:
        caller = current_caller()
        assert caller is not None
        seen.append((name, args["strict_schedule"], caller.session_key, caller.desktop_job))
        return "Added"

    monkeypatch.setattr(mcp_cron, "_call_tool_locally", call)
    before = current_caller()
    routine._store("dashboard:desk", dict(ARGS))
    assert seen == [("cron_add", True, "dashboard:desk", routine.ROUTINE)]
    assert current_caller() is before


# ── running one ──


@pytest.mark.asyncio
async def test_a_routine_is_a_run_in_a_chat_of_its_own(world) -> None:
    world.agent.slot_name = "desk"
    fired = asyncio.create_task(routine.fire(world.state, JOB))
    slot = await _running(world)
    run = world.hold.snapshot()
    assert slot.key == "desktop-routine-job1" and slot._origin == SlotOrigin.DESKTOP_AGENT
    assert run.state == "running" and run.session_key == desk._session_key(slot)
    assert JOB.message in world.turns[0][1]
    # The panel shows it while it goes on, and the person's own chat after it.
    assert world.agent.current_slot() is slot
    slot._task = None
    world.hold.turn_ended(run.session_key)
    assert await fired == "Done"
    assert world.agent.current_slot() is world.chat


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("what", "why"),
    [
        ("preview", "Ask Kiro Crew is off"),
        ("computer use", "Computer Use is off"),
        ("locked", "the Mac was locked"),
        ("no panel", "Kiro Crew's window was closed"),
        ("stop", "you pressed Stop"),
        ("busy", "your own request was going"),
    ],
)
async def test_it_does_not_start_and_says_why(world, monkeypatch, what: str, why: str) -> None:
    if what == "preview":
        world.agent.read_facts = lambda: desk.Facts(computer_use_on=True)
    elif what == "computer use":
        world.agent.read_facts = lambda: desk.Facts(preview=True)
    elif what == "locked":
        monkeypatch.setattr(routine, "_screen_locked", lambda: True)
    elif what == "no panel":
        world.here = False
    elif what == "stop":

        async def stopped_meanwhile(_state: Any) -> bool:
            world.hold.stop()
            return True

        monkeypatch.setattr(panel_routes, "panel_takes_run", stopped_meanwhile)
    else:
        monkeypatch.setattr(routine, "WAIT_FOR_PERSON_SECS", 0.0)
        world.hold.start_run("dashboard:desk")
    assert await routine.fire(world.state, JOB) == f"Not run: {why}"
    assert world.turns == []


@pytest.mark.asyncio
@pytest.mark.parametrize("person", ["a run", "a turn", "words on their way"])
async def test_the_persons_own_request_comes_first(world, person: str) -> None:
    if person == "a run":
        world.hold.start_run("dashboard:desk")
    elif person == "a turn":
        world.chat._task = asyncio.get_running_loop().create_future()
    else:
        now = world.hold.snapshot()
        at = asyncio.get_running_loop().time()
        world.chat._desktop_ask = Ask(None, "desktop-1", (now.stops, now.pauses), at)
    fired = asyncio.create_task(routine.fire(world.state, JOB))
    for _ in range(20):
        await asyncio.sleep(0.0)
    assert world.turns == []
    world.hold.turn_ended("dashboard:desk")
    world.chat._task, world.chat._desktop_ask = None, None
    slot = await _running(world)
    slot._task = None
    world.hold.turn_ended(desk._session_key(slot))
    await fired


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["old", "stopped since"])
async def test_an_ask_whose_words_never_came_holds_no_routine_up(world, why: str) -> None:
    at = asyncio.get_running_loop().time() - (routine._ASK_SECS + 1 if why == "old" else 0)
    world.chat._desktop_ask = Ask(None, "desktop-1", (0, 0), at)
    if why != "old":
        world.hold.stop()
    fired = asyncio.create_task(routine.fire(world.state, JOB))
    slot = await _running(world)
    slot._task = None
    world.hold.turn_ended(desk._session_key(slot))
    await fired


@pytest.mark.asyncio
async def test_the_persons_stop_is_no_failure_of_the_job(world) -> None:
    fired = asyncio.create_task(routine.fire(world.state, JOB))
    slot = await _running(world)
    run = world.hold.stop(ending=True)
    slot._task = None
    world.hold.stop_done(run.run_id)
    assert await fired == "Stopped"


@pytest.mark.asyncio
async def test_the_schedulers_deadline_stops_the_run(world, monkeypatch) -> None:
    stopped: list[Any] = []
    monkeypatch.setattr(desk, "begin_stop", lambda _agent, run: stopped.append(run))
    fired = asyncio.create_task(routine.fire(world.state, JOB))
    await _running(world)
    fired.cancel()
    with pytest.raises(asyncio.CancelledError):
        await fired
    assert [run.state for run in stopped] == ["stopped"]


def test_a_job_the_desktop_chat_made_is_a_desktop_session_no_run_is_for(world) -> None:
    jobs = {
        "made": SimpleNamespace(desktop_agent=routine.MADE_HERE),
        "plain": SimpleNamespace(desktop_agent=""),
    }
    world.state.crons = SimpleNamespace(get_job=jobs.get)
    origin = desk.slot_origin_lookup(world.state)
    assert origin("cron:made") == SlotOrigin.DESKTOP_AGENT
    assert origin("cron:plain") == "" and origin("cron:gone") == ""
    world.hold.start_run("dashboard:desk")
    assert world.hold.refusal_for("computer_click", "cron:made") == hold_mod.REFUSAL_NOT_RUNNING

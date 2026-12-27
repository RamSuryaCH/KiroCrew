"""A scheduled job that works in apps: the person asks for it in the panel, and it runs as a request.

A routine is an ordinary scheduled job with :data:`ROUTINE` in ``CronJob.desktop_agent``. Only
the turn of the person's own words in the desktop agent's chat can make one (``cron_add`` with
``works_in_apps``, :func:`add`), after whatever approval that chat's own mode asks for; no
further card is shown. Any other job made from such a chat carries :data:`MADE_HERE` and is
refused in apps
(``computer_use_desktop_agent.slot_origin_lookup``).

When it is due the scheduler hands it over (:func:`fire`), as it does a crewmate's check-ins:
it runs in a desktop agent chat of its own, as a run of the one hold, so Stop, the takeover
pause, sub-agents and cards are those of a request the person made. The person comes first: it
waits up to :data:`WAIT_FOR_PERSON_SECS` for their request to end. It starts only with Ask
Kiro Crew and Computer Use on, the screen not locked, no Stop since it was due, and the panel
there to show it.
"""

from __future__ import annotations

import asyncio
import logging
import sys
import time
from typing import Any

logger = logging.getLogger(__name__)

ROUTINE = "routine"
MADE_HERE = "made_here"
#: The slot key of a routine's own chat starts with this; its job's id follows.
CHAT_PREFIX = "desktop-routine-"

#: How long a routine that is due waits while the person's own request goes on.
WAIT_FOR_PERSON_SECS = 15 * 60.0
_LOOK_SECS = 1.0
#: How long an ask of the person counts as theirs while its words are on their way.
_ASK_SECS = 30.0

NOT_FROM_HERE = (
    "Error: only the person's own request in the Ask Kiro Crew panel can make a routine that "
    "works in apps. They can ask for it there."
)
ONLY_WORDS = (
    "Error: a routine that works in apps takes a name, a message and a time. Leave out {field}."
)
MADE = (
    " It works in apps, in a chat of its own in the Ask Kiro Crew panel. Say all of it to the "
    "person in one or two sentences: the routine's name, when it runs, the app it will work in, "
    "and that they remove it on the Schedules page or by asking you."
)
CANNOT_WORK_IN_APPS = (
    " Note: this job can not work in the person's apps. For one that does, remove it and call "
    "cron_add with works_in_apps true."
)
#: What a routine can be made with; the rest would change who acts, where it runs or what asks.
_FIELDS = frozenset(
    {
        "name",
        "message",
        "every",
        "cron_expr",
        "at",
        "delay",
        "at_time",
        "timezone",
        "skip_dates",
        "timeout_secs",
        "works_in_apps",
        "channel",
        "thread_ts",
    }
)


def is_routine(job: Any) -> bool:
    return getattr(job, "desktop_agent", "") == ROUTINE


# ── making one ──


async def add(state: Any, session_key: str, arguments: dict[str, Any]) -> str:
    """``cron_add`` with ``works_in_apps`` from *session_key*: the tool's answer. The chat's own
    permission mode already asked about the call where it asks."""
    if not _persons_request(state, session_key):
        return NOT_FROM_HERE
    if extra := sorted(name for name in set(arguments) - _FIELDS if arguments[name]):
        return ONLY_WORDS.format(field=extra[0])
    from kiro_crew.dashboard.cron_tools_pool import run_cron_tool_call

    answer = await run_cron_tool_call(lambda: _store(session_key, arguments))
    return answer if answer.startswith("Error") else answer + MADE


def _persons_request(state: Any, session_key: str) -> bool:
    """Whether *session_key* is the panel's chat while its turn does the person's own request.

    A sub-agent, a job, an app and another chat have a session of their own. A routine's chat
    is a job's. In the panel's own chat the words of anyone else, a sub-agent's report and a
    message from the chat page while no request goes on start no run, or are not the owner's.
    """
    from kiro_crew.computer_use.desktop_agent import hold
    from kiro_crew.dashboard.desktop_agent_sessions import desktop_chat_of

    slot = desktop_chat_of(state, session_key)
    if slot is None or str(slot.key).startswith(CHAT_PREFIX):
        return False
    run = hold.get_hold().snapshot()
    ours = run.state == hold.RUN_RUNNING and run.session_key == session_key
    return ours and slot._turn_owner_sent is True


def _store(session_key: str, arguments: dict[str, Any]) -> str:
    """BLOCKING. ``cron_add`` itself, for the chat that asked, as a routine."""
    from kiro_crew import mcp_cron
    from kiro_crew.mcp_caller import CallerContext, current_caller, set_current_caller

    previous = current_caller()
    set_current_caller(
        CallerContext(
            session_key=session_key,
            session_type="dashboard",
            from_gateway=True,
            desktop_job=ROUTINE,
        )
    )
    try:
        # At the time the answer names, not up to an hour later as jobs that spread out are.
        return mcp_cron._call_tool_locally("cron_add", {**arguments, "strict_schedule": True})
    finally:
        set_current_caller(previous)


# ── running one ──


async def fire(state: Any, job: Any) -> str:
    """Run *job*, which is due, and say in one line how it went. A deadline of the scheduler
    that cancels this stops the run."""
    from kiro_crew.computer_use.desktop_agent import hold as hold_mod
    from kiro_crew.dashboard.handlers import computer_use_desktop_agent as desk

    agent = desk.bound_agent(state)
    if agent is None or not agent.is_macos():
        return "Not run: Ask Kiro Crew is not on this computer"
    stops = agent.hold.snapshot().stops
    if why := await _not_ready(agent, stops):
        return f"Not run: {why}"
    # No await from the last check in there to the turn's start.
    slot = _chat(state, job)
    key = desk._session_key(slot)
    run = agent.hold.start_run(key, seen=(stops, agent.hold.snapshot().pauses))
    if run.state != hold_mod.RUN_RUNNING or run.session_key != key:
        return "Not run: you pressed Stop"
    try:
        if not _start_turn(state, slot, job):
            agent.hold.turn_ended(key, run_id=run.run_id)
            return "Not run: the app is stopping"
        return await _ended(agent, slot, run)
    except asyncio.CancelledError:
        now = agent.hold.snapshot()
        if now.run_id == run.run_id and now.turn_open:
            desk.stop_run(agent)
        raise


async def _not_ready(agent: Any, stops: int) -> str:
    """Why the routine may not start, once the person's own request is over; ``""`` to start."""
    from kiro_crew.dashboard.handlers import desktop_agent_sessions_routes as panel

    deadline = time.monotonic() + WAIT_FOR_PERSON_SECS
    while True:
        while _in_use(agent):
            if time.monotonic() >= deadline:
                return "your own request was going"
            await asyncio.sleep(_LOOK_SECS)
        facts = await asyncio.to_thread(agent.read_facts)
        if not facts.preview:
            return "Ask Kiro Crew is off"
        if not facts.computer_use_on:
            return "Computer Use is off"
        if await asyncio.to_thread(_screen_locked):
            return "the Mac was locked"
        if not await panel.panel_takes_run(agent.state):
            return "Kiro Crew's window was closed"
        if agent.hold.snapshot().stops != stops:
            return "you pressed Stop"
        if not _in_use(agent):
            return ""


def _in_use(agent: Any) -> bool:
    """A run goes on or is being ended, or a desktop chat has a turn or its words on their way."""
    from kiro_crew.dashboard.handlers.computer_use_desktop_agent import _is_desktop_slot

    run = agent.hold.snapshot()
    if run.turn_open or run.helpers:
        return True
    slots = list(agent.state._slots.values())
    since = asyncio.get_running_loop().time() - _ASK_SECS
    seen = (run.stops, run.pauses)

    def waits(ask: Any) -> bool:
        return ask is not None and ask.seen == seen and ask.at > since

    return any(_is_desktop_slot(s) and (s.running or waits(s._desktop_ask)) for s in slots)


def _screen_locked() -> bool:
    """BLOCKING. Whether the screen is locked, or nobody can tell."""
    if sys.platform != "darwin":
        return False
    try:
        from kiro_crew.computer_use import macos_ffi

        return macos_ffi.session_screen_locked() is not False
    except Exception:
        return True


def _chat(state: Any, job: Any) -> Any:
    """*job*'s own chat, which keeps what its earlier runs found and its own permissions."""
    from kiro_crew.dashboard.state import SlotOrigin

    slot = state.get_or_create_slot(f"{CHAT_PREFIX}{job.id}", origin=SlotOrigin.DESKTOP_AGENT)
    if not slot._titled:
        slot.title, slot._titled = job.name, True
    return slot


def _start_turn(state: Any, slot: Any, job: Any) -> bool:
    from kiro_crew.dashboard.mate_welcome import dispatch_hidden_turn
    from kiro_crew.dashboard.state import append_and_surface

    append_and_surface(state, slot, "notice", f"Routine: {job.name}", "msg msg-info")
    prompt = (
        f'[Desktop agent routine] The routine "{job.name}" is due. The person asked for it '
        "earlier and may be away: do the work in their apps now, ask only what it cannot "
        f"go on without, and end with one line on how it went.\n\n{job.message}"
    )
    return dispatch_hidden_turn(state, slot, prompt, human_seen=False, sound_automation=True)


async def _ended(agent: Any, slot: Any, run: Any) -> str:
    """Wait for the run's end, and how it ended."""
    from kiro_crew.computer_use.desktop_agent import hold as hold_mod

    while True:
        now = agent.hold.snapshot()
        if now.run_id != run.run_id or not (now.turn_open or now.helpers):
            break
        await asyncio.sleep(_LOOK_SECS)
    if now.run_id == run.run_id and now.state == hold_mod.RUN_STOPPED:
        return "Stopped"
    if now.run_id == run.run_id and now.reason == hold_mod.REASON_UNREADABLE:
        return "Not finished: nobody could tell what still worked"
    rows = [row for row in slot.messages if row.get("role") == "assistant"]
    return str(rows[-1].get("content") or "Done") if rows else "Done"


__all__ = ["CHAT_PREFIX", "MADE_HERE", "ROUTINE", "add", "fire", "is_routine"]

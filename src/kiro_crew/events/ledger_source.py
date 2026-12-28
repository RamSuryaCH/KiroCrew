"""The Event service's work-ledger source, in shadow: the patrol's wakes, worked out.

A conductor's patrol (``conductor_patrol``, ticked by the AutoNudge gate) wakes it on a
worker's report, a stale worker, the quiet floor after its code check, and the two-hour
backstop. This source works out each of those wakes on its own tick, from the same code
(:class:`kiro_crew.probes.work_ledger.WorkLedgerProbe`, ``floor_facts`` and
``ledger_floor_check.decide``, ``person_wait_fingerprint``), and RECORDS it next to the
wake the old patrol really gave. It wakes nobody and sends nothing.

What keeps it apart from the old patrol:

* The probe spends a wake budget and a seen set per item (``ledger_wake``'s rate file).
  The shadow passes its own (:class:`ShadowBudget`): the same file format under a
  board key of its own, so neither side can use up or mask the other's wakes.
* The old side is read, never written: the loop table for its state, and after each
  delivered turn the counters it already keeps (``wakes``, ``floor_ticks``,
  ``gate_fallbacks``) and its own rate file (``ledger_wake.charges_between``).
* Both sides name a wake the same way, by the item and the token it was charged under
  (:func:`reason_of`), so the report (:mod:`kiro_crew.events.ledger_report`) can pair
  them.

Every call blocks. Nothing here imports the gateway: the gateway hands in the
liveness answers and the old patrols' state (:mod:`kiro_crew.dashboard.patrol_shadow`).
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from kiro_crew import irq, ledger_wake, work_ledger
from kiro_crew.autonudge_service.gate import _IDLE_LEDGER_QUIET_FLOOR, _MAX_QUIET_STREAK
from kiro_crew.autonudge_service.patrol_floor import _PATROL_BACKSTOP_SECS, _STAMP_SKEW_SECS
from kiro_crew.conductor_patrol import PATROL_INTERVAL_SECS
from kiro_crew.events.ledger_shadow_store import (
    SIDE_OLD,
    SIDE_SHADOW,
    STATE_PREFIX,
    Board,
    ShadowStore,
    Wake,
)
from kiro_crew.probes import ledger_floor_check
from kiro_crew.probes import work_ledger as ledger_probe

logger = logging.getLogger(__name__)

#: The source kind a ledger row will carry once the patrol moves onto Event.
SOURCE_LEDGER = "ledger"
#: The shadow's tick: the patrol's own interval.
TICK_SECS = PATROL_INTERVAL_SECS
#: The soonest a first tick runs after a start.
FIRST_TICK_MIN_SECS = 10.0
#: The board key the shadow's wake budget is filed under, before the conductor's key.
BUDGET_PREFIX = "patrol-shadow:"
#: The probe's watcher identity on the shadow's ticks.
WATCHER = "patrol-shadow"

#: Old patrol states. Any other value is ``stopped:<reason>`` or ``held:<reason>``.
OLD_ACTIVE = "active"
OLD_NONE = "none"

#: Board-level wake reasons: no single item caused them.
REASON_FLOOR = "floor"
REASON_BACKSTOP = "backstop"
REASON_FALLBACK = "fallback"
#: A wake whose charge could not be read back, and an old turn none of its counters
#: explains (a retry of a failed turn, a person's Nudge now).
REASON_WAKE = "wake"
REASON_OTHER = "other"

#: A charge token's prefix, and the reason it stands for. A token with none of these is a
#: report's event id.
_TOKEN_REASONS = {
    ledger_probe._STALL_KEY: "stale",
    ledger_probe._DELIVERABLE_KEY: "deliverable",
    ledger_probe._UNDELIVERED_KEY: "undelivered",
    ledger_probe._RECHECK_KEY: "recheck",
    ledger_probe._POSTURE_KEY: "posture",
    ledger_probe._WORSE_KEY: "posture",
    ledger_probe._GROWTH_KEY: "growth",
    ledger_probe.ACCEPTED_KEY: "all-closed",
    ledger_probe.CLOSED_KEY: "all-closed",
}


class ShadowBudget:
    """``ledger_wake``'s budget, filed under :data:`BUDGET_PREFIX` + the board key."""

    @staticmethod
    def key(conductor_key: str) -> str:
        return BUDGET_PREFIX + conductor_key

    def already_woke(self, conductor_key: str, *args: Any, **kwargs: Any) -> bool:
        return ledger_wake.already_woke(self.key(conductor_key), *args, **kwargs)

    def within_rate_limit(self, conductor_key: str, *args: Any, **kwargs: Any) -> bool:
        return ledger_wake.within_rate_limit(self.key(conductor_key), *args, **kwargs)

    def note_wake(self, conductor_key: str, *args: Any, **kwargs: Any) -> bool:
        return ledger_wake.note_wake(self.key(conductor_key), *args, **kwargs)

    def delivered_seq(self, conductor_key: str, *args: Any, **kwargs: Any) -> int:
        return ledger_wake.delivered_seq(self.key(conductor_key), *args, **kwargs)

    def forget_items(self, conductor_key: str, *args: Any, **kwargs: Any) -> bool:
        return ledger_wake.forget_items(self.key(conductor_key), *args, **kwargs)


def _never(_key: str) -> bool:
    return False


@dataclass(frozen=True)
class Liveness:
    """The gateway's answers about a worker session, as the old patrol's gate reads them."""

    running: Callable[[str], bool] = _never
    closed: Callable[[str], bool] = _never
    looping: Callable[[str], bool] = _never
    held: Callable[[str], bool] = _never
    failing: Callable[[str], bool] = _never
    background: Callable[[str], float | None] | None = None


@dataclass(frozen=True)
class OldPatrol:
    """One board's old patrol as the loop table shows it, read on the gateway's loop."""

    state: str = OLD_NONE
    last_fire: float = 0.0
    created: float = 0.0
    streak: int = 0
    delivered_rev: str = ""
    seen_fp: str = ""


@dataclass(frozen=True)
class OldFire:
    """One turn the old patrol delivered, and which of its counters moved for it."""

    board: str
    fired_at: float
    previous_fire: float
    kinds: frozenset[str] = field(default_factory=frozenset)


@dataclass(frozen=True)
class _Job:
    id: str


@dataclass(frozen=True)
class _Ctx:
    message: str
    job: _Job


def reason_of(token: str, item_id: str, statuses: Callable[[str], dict[str, str]]) -> str:
    """The reason a charge token stands for. A report's status is read from
    ``statuses(item_id)``, only when the token is a report's."""
    head = token.split(":", 1)[0] if ":" in token else ""
    if head in _TOKEN_REASONS:
        return _TOKEN_REASONS[head]
    if not token:
        return REASON_WAKE
    status = statuses(item_id).get(token, "")
    return f"report:{status}" if status else "report"


def _event_statuses(board: str, item_id: str) -> dict[str, str]:
    """*item_id*'s recent event ids and their statuses. Read-only; ``{}`` on any doubt."""
    if item_id.startswith("_"):
        return {}
    try:
        events = work_ledger.read_events(board, item_id, limit=ledger_probe._EVENT_TAIL + 1)
    except Exception:  # noqa: BLE001 - a lookup for a label must not fail the record
        return {}
    return {str(e.id): str(e.status or "") for e in events}


def charged_wakes(board: str, rate_key: str, since: float, until: float, side: str) -> list[Wake]:
    """The wakes *rate_key*'s file charged in ``(since, until]``, one row per charge."""
    memo: dict[str, dict[str, str]] = {}

    def statuses(item_id: str) -> dict[str, str]:
        if item_id not in memo:
            memo[item_id] = _event_statuses(board, item_id)
        return memo[item_id]

    return [
        Wake(until, board, side, item_id, reason_of(token, item_id, statuses))
        for item_id, tokens in sorted(ledger_wake.charges_between(rate_key, since, until).items())
        for token in tokens
    ]


def _backstop(board: Board, now: float) -> str:
    """``patrol_floor._patrol_backstop`` on the shadow's own last wake (else its start)."""
    stamp = board.last_wake if board.last_wake else board.created
    if not stamp or stamp != stamp or stamp > now + _STAMP_SKEW_SECS:
        return "unknown"
    return "due" if now - stamp >= _PATROL_BACKSTOP_SECS else "clear"


class LedgerShadow:
    """Each watched board's patrol, worked out and recorded in *store*."""

    def __init__(
        self,
        store: ShadowStore,
        liveness: Liveness,
        *,
        clock: Callable[[], float] = time.time,
    ):
        self._store = store
        self._live = liveness
        self._clock = clock
        self._budget = ShadowBudget()

    def next_delay(self) -> float:
        """Seconds to the next tick: one interval after the last stored one, so a restart
        keeps the cadence, at least :data:`FIRST_TICK_MIN_SECS` after a start."""
        ticks = [b.last_tick for b in self._store.boards().values() if b.last_tick]
        if not ticks:
            return float(TICK_SECS)
        due = max(ticks) + TICK_SECS - self._clock()
        return min(float(TICK_SECS), max(FIRST_TICK_MIN_SECS, due))

    # -- the old side ---------------------------------------------------------

    def note_old_fire(self, fire: OldFire) -> None:
        """Record one turn the old patrol delivered: what its counters say it was for."""
        rows: list[Wake] = []
        since = fire.previous_fire if fire.previous_fire > 0 else fire.fired_at - 3600.0
        if "wake" in fire.kinds:
            rows += charged_wakes(fire.board, fire.board, since, fire.fired_at, SIDE_OLD)
            if not rows:
                rows.append(Wake(fire.fired_at, fire.board, SIDE_OLD, "", REASON_WAKE))
        if "floor" in fire.kinds:
            gap = fire.fired_at - fire.previous_fire if fire.previous_fire > 0 else 0.0
            reason = REASON_BACKSTOP if gap >= _PATROL_BACKSTOP_SECS else REASON_FLOOR
            rows.append(Wake(fire.fired_at, fire.board, SIDE_OLD, "", reason))
        if "fallback" in fire.kinds:
            rows.append(Wake(fire.fired_at, fire.board, SIDE_OLD, "", REASON_FALLBACK))
        if not rows:
            rows.append(Wake(fire.fired_at, fire.board, SIDE_OLD, "", REASON_OTHER))
        self._store.save([], rows, now=self._clock())

    # -- the shadow side ------------------------------------------------------

    def tick(self, patrols: dict[str, OldPatrol]) -> list[Wake]:
        """One shadow tick over every watched board; the rows it recorded.

        *patrols* is every board with a work-ledger loop in the old loop table. A board
        the shadow already holds keeps being ticked when its old loop stops or goes, so
        a person-resumed or never-resumed old loop shows as ``old`` state rows, not as
        wakes missing on one side. A board one side raises on is skipped this tick.
        """
        boards = self._store.boards()
        now = self._clock()
        rows: list[Wake] = []
        touched: list[Board] = []
        for key in sorted(set(boards) | set(patrols)):
            old = patrols.get(key, OldPatrol())
            board = boards.get(key)
            if board is not None and board.old_state != old.state:
                rows.append(Wake(now, key, SIDE_OLD, "", STATE_PREFIX + old.state))
                was, board.old_state = board.old_state, old.state
                if board.ended:
                    touched.append(board)
                    if old.state == OLD_ACTIVE and was != OLD_ACTIVE:
                        # A new bind armed the old patrol again: start over, as it did.
                        board = None
            if board is None:
                if old.state != OLD_ACTIVE:
                    continue
                board = self._start(key, old, now)
                rows.append(Wake(now, key, SIDE_SHADOW, "", STATE_PREFIX + "started"))
            elif board.ended:
                continue
            try:
                rows += self._tick_board(board, old, now)
            except Exception:  # noqa: BLE001 - one board's fault must not stop the others
                logger.warning("patrol shadow: tick failed for one board", exc_info=True)
            touched.append(board)
        self._store.save(touched, rows, now=now)
        return rows

    def _start(self, key: str, old: OldPatrol, now: float) -> Board:
        """A board the shadow starts on, where the old patrol stands now."""
        return Board(
            board=key,
            created=old.created or now,
            streak=old.streak,
            last_wake=old.last_fire or None,
            delivered_rev=old.delivered_rev,
            seen_fp=old.seen_fp,
            old_state=old.state,
        )

    def _tick_board(self, board: Board, old: OldPatrol, now: float) -> list[Wake]:
        key = board.board
        board.last_tick = now
        if old.state != OLD_ACTIVE and not ledger_probe.has_open_items(key):
            # Nothing left to patrol and no old loop to compare with: the board ends.
            board.ended = True
            return [Wake(now, key, SIDE_SHADOW, "", STATE_PREFIX + "ended")]
        # The person-wait hold (``firing._holds_for_person_wait``): no turn, no streak.
        fp = ledger_probe.person_wait_fingerprint(key, worker_closed=self._live.closed) or ""
        if fp and fp == board.seen_fp and ledger_probe.person_wait_asked(key):
            return []
        probe = ledger_probe.WorkLedgerProbe(
            worker_running=self._live.running,
            worker_closed=self._live.closed,
            worker_looping=self._live.looping,
            worker_loop_held=self._live.held,
            worker_background=self._live.background,
            budget=self._budget,
        )
        ctx = _Ctx(json.dumps({"conductor": key}), _Job(WATCHER))
        probe.identity(ctx)
        # The charge window is on ``ledger_wake``'s own clock, whatever *clock* says.
        started = time.time()
        seen = probe.observe(ctx)
        finished = time.time()
        rows: list[Wake] = []
        if not seen.fetch_ok:
            rows = [Wake(now, key, SIDE_SHADOW, "", REASON_FALLBACK)]
        elif any(o.severity is irq.Severity.TERMINAL for o in seen.observations):
            board.ended = True
            return [Wake(now, key, SIDE_SHADOW, "", STATE_PREFIX + "ended")]
        elif seen.observations:
            rows = charged_wakes(key, self._budget.key(key), started - 1e-6, finished, SIDE_SHADOW)
            rows = [Wake(now, w.board, w.side, w.item, w.reason) for w in rows] or [
                Wake(now, key, SIDE_SHADOW, "", REASON_WAKE)
            ]
        else:
            rows = self._quiet(board, probe.revision, now)
        if rows:
            board.streak = 0
            board.last_wake = now
            if isinstance(probe.revision, str):
                board.delivered_rev = probe.revision
            board.seen_fp = fp
        return rows

    def _quiet(self, board: Board, revision: str | None, now: float) -> list[Wake]:
        """A quiet tick: the streak, the floor and its code check, and the backstop."""
        board.streak += 1
        idle = bool(board.delivered_rev) and revision == board.delivered_rev
        floor = _IDLE_LEDGER_QUIET_FLOOR if idle else _MAX_QUIET_STREAK
        reached = board.streak >= floor
        backstop = _backstop(board, now)
        if reached and backstop == "clear" and self._floor_is_quiet(board.board, idle):
            board.streak = 0
            return []
        if backstop == "due":
            return [Wake(now, board.board, SIDE_SHADOW, "", REASON_BACKSTOP)]
        if reached:
            return [Wake(now, board.board, SIDE_SHADOW, "", REASON_FLOOR)]
        return []

    def _floor_is_quiet(self, key: str, idle: bool) -> bool:
        """``patrol_floor._floor_check_is_quiet`` with the shadow's own idle answer."""
        facts = ledger_probe.floor_facts(
            key,
            ledger_idle=idle,
            running=self._live.running,
            closed=self._live.closed,
            looping=self._live.looping,
            held=self._live.held,
            failing=self._live.failing,
        )
        return not ledger_floor_check.decide(facts).wake

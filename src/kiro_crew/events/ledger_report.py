"""Pair the patrol shadow's wakes with the old patrol's, and list what only one side has.

Read-only: it opens the shadow's records (:mod:`kiro_crew.events.ledger_shadow_store`)
with SQLite's read-only mode and writes nothing. Two wakes pair when they name the same
board, item and reason and lie at most :data:`TOLERANCE_SECS` apart, nearest first. A
wake on a board while its old patrol was not active (stopped, held or gone, a
``state:`` row) is counted as ``old side stopped``, not as a wake only one side has.

Run it where the gateway's data home is readable (an agent's sandbox hides the
``events`` folder): ``python -m kiro_crew.events.ledger_report [--hours N] [--json]``.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from kiro_crew.conductor_patrol import PATROL_INTERVAL_SECS as TICK_SECS
from kiro_crew.events.ledger_shadow_store import (
    SIDE_OLD,
    SIDE_SHADOW,
    STATE_PREFIX,
    Wake,
    read_wakes,
    store_path,
)

#: The farthest apart two wakes may be and still pair: one patrol tick.
TOLERANCE_SECS = float(TICK_SECS)
#: The old states that mean its patrol is running.
_ACTIVE = STATE_PREFIX + "active"


@dataclass
class Pairing:
    """What :func:`pair` found."""

    paired: list[tuple[Wake, Wake]] = field(default_factory=list)
    only_old: list[Wake] = field(default_factory=list)
    only_shadow: list[Wake] = field(default_factory=list)
    old_stopped: list[Wake] = field(default_factory=list)

    def summary(self) -> dict[str, object]:
        gaps = [abs(s.ts - o.ts) for o, s in self.paired]
        return {
            "paired": len(self.paired),
            "only_old": len(self.only_old),
            "only_shadow": len(self.only_shadow),
            "old_stopped": len(self.old_stopped),
            "max_gap_secs": round(max(gaps), 1) if gaps else 0.0,
        }


def _old_down(states: list[Wake], ts: float) -> bool:
    """Whether the board's old patrol was not active at *ts*, by its last state row."""
    last = None
    for row in states:
        if row.ts > ts:
            break
        last = row
    return last is not None and last.reason != _ACTIVE


def pair(rows: list[Wake], *, tolerance: float = TOLERANCE_SECS) -> Pairing:
    """Pair *rows* (oldest first). Pure."""
    result = Pairing()
    states: dict[str, list[Wake]] = {}
    wakes: dict[tuple[str, str, str], dict[str, list[Wake]]] = {}
    for row in rows:
        if row.reason.startswith(STATE_PREFIX):
            if row.side == SIDE_OLD:
                states.setdefault(row.board, []).append(row)
            continue
        sides = wakes.setdefault((row.board, row.item, row.reason), {SIDE_OLD: [], SIDE_SHADOW: []})
        sides.setdefault(row.side, []).append(row)
    for (board, _item, _reason), sides in sorted(wakes.items()):
        shadow = list(sides.get(SIDE_SHADOW, []))
        for old in sides.get(SIDE_OLD, []):
            near = min(shadow, key=lambda s: abs(s.ts - old.ts), default=None)
            if near is not None and abs(near.ts - old.ts) <= tolerance:
                shadow.remove(near)
                result.paired.append((old, near))
            else:
                result.only_old.append(old)
        for left in shadow:
            if _old_down(states.get(board, []), left.ts):
                result.old_stopped.append(left)
            else:
                result.only_shadow.append(left)
    return result


def _line(row: Wake) -> str:
    stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(row.ts))
    return f"  {stamp}Z  {row.board}  {row.item or '-'}  {row.reason}"


def render(result: Pairing) -> str:
    """The pairing as plain text: the counts, then each list."""
    lines = [" ".join(f"{k}={v}" for k, v in result.summary().items())]
    for title, items in (
        ("only old", result.only_old),
        ("only shadow", result.only_shadow),
        ("old side stopped", result.old_stopped),
    ):
        lines.append(f"{title}: {len(items)}")
        lines.extend(_line(row) for row in items)
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    from kiro_crew.config.paths import data_home

    parser = argparse.ArgumentParser(prog="python -m kiro_crew.events.ledger_report")
    parser.add_argument("--hours", type=float, default=24.0, help="how far back to read")
    parser.add_argument("--json", action="store_true", help="print the counts as JSON")
    parser.add_argument("--path", type=Path, default=None, help="the records file")
    args = parser.parse_args(argv)
    path = args.path or store_path(data_home())
    result = pair(read_wakes(path, since=time.time() - args.hours * 3600.0))
    print(json.dumps(result.summary()) if args.json else render(result))
    return 0


if __name__ == "__main__":  # pragma: no cover - the command line
    sys.exit(main())

"""Where the patrol shadow keeps its records: one small SQLite file, bounded.

Two tables. ``wake`` holds one row per wake either side gave, or a change in the old
patrol's state: when, which board, which side, which item and why. Ids and short reason
words only, never a message's text. ``board`` holds what the shadow needs to carry a
board's patrol across a restart: its quiet streak, its last wake, the revision and the
person-wait fingerprint that wake was given at, and the old patrol's last seen state.

Every call blocks and opens its own connection; the shadow calls it from one worker
thread (:mod:`kiro_crew.dashboard.patrol_shadow`).
"""

from __future__ import annotations

import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any

#: The records file, under ``<data home>/events`` beside ``events.db``: the gateway's own
#: folder, hidden from an agent's sandbox.
STORE_DIRNAME = "events"
STORE_FILENAME = "patrol-shadow.db"

#: The two sides a wake row names.
SIDE_OLD = "old"
SIDE_SHADOW = "shadow"
#: A ``wake`` row whose reason starts with this records the old patrol's state, not a wake.
STATE_PREFIX = "state:"

#: Wake rows kept, newest kept first. About two weeks of a busy board at one wake a tick.
MAX_WAKE_ROWS = 20_000
#: Wake rows older than this are dropped.
MAX_AGE_SECS = 30 * 24 * 3600.0
#: Boards kept; the least recently ticked go first.
MAX_BOARDS = 256
#: The longest board, item and reason text kept.
TEXT_MAX = 200

_SCHEMA = """
CREATE TABLE IF NOT EXISTS wake(
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  board TEXT NOT NULL,
  side TEXT NOT NULL,
  item TEXT NOT NULL,
  reason TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS wake_ts ON wake(ts);
CREATE TABLE IF NOT EXISTS board(
  board TEXT PRIMARY KEY,
  created REAL NOT NULL,
  streak INTEGER NOT NULL DEFAULT 0,
  last_wake REAL,
  delivered_rev TEXT NOT NULL DEFAULT '',
  seen_fp TEXT NOT NULL DEFAULT '',
  last_tick REAL,
  old_state TEXT NOT NULL DEFAULT '',
  ended INTEGER NOT NULL DEFAULT 0
);
"""


@dataclass
class Board:
    """One board's shadow patrol state."""

    board: str
    created: float
    streak: int = 0
    last_wake: float | None = None
    delivered_rev: str = ""
    seen_fp: str = ""
    last_tick: float | None = None
    old_state: str = ""
    ended: bool = False


@dataclass(frozen=True)
class Wake:
    """One row of ``wake``."""

    ts: float
    board: str
    side: str
    item: str
    reason: str


def _cut(value: Any) -> str:
    return str(value or "")[:TEXT_MAX]


class ShadowStore:
    """The records at *path*. Nothing is created until the first write."""

    def __init__(self, path: Path):
        self.path = Path(path)

    def _open(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(str(self.path), timeout=5.0)
        db.executescript(_SCHEMA)
        return db

    def boards(self) -> dict[str, Board]:
        if not self.path.exists():
            return {}
        with closing(self._open()) as db:
            rows = db.execute(
                "SELECT board, created, streak, last_wake, delivered_rev, seen_fp,"
                " last_tick, old_state, ended FROM board"
            ).fetchall()
        return {
            row[0]: Board(
                row[0], row[1], row[2], row[3], row[4], row[5], row[6], row[7], bool(row[8])
            )
            for row in rows
        }

    def save(self, boards: list[Board], wakes: list[Wake], *, now: float | None = None) -> None:
        """Write *boards* and append *wakes* in one transaction, then trim to the bounds."""
        moment = time.time() if now is None else now
        with closing(self._open()) as db, db:
            db.executemany(
                "INSERT OR REPLACE INTO board(board, created, streak, last_wake, delivered_rev,"
                " seen_fp, last_tick, old_state, ended) VALUES (?,?,?,?,?,?,?,?,?)",
                [
                    (
                        _cut(b.board),
                        b.created,
                        b.streak,
                        b.last_wake,
                        b.delivered_rev[:TEXT_MAX],
                        b.seen_fp[:TEXT_MAX],
                        b.last_tick,
                        _cut(b.old_state),
                        int(b.ended),
                    )
                    for b in boards
                ],
            )
            db.executemany(
                "INSERT INTO wake(ts, board, side, item, reason) VALUES (?,?,?,?,?)",
                [(w.ts, _cut(w.board), _cut(w.side), _cut(w.item), _cut(w.reason)) for w in wakes],
            )
            db.execute("DELETE FROM wake WHERE ts < ?", (moment - MAX_AGE_SECS,))
            db.execute(
                "DELETE FROM wake WHERE seq <= (SELECT seq FROM wake ORDER BY seq DESC"
                " LIMIT 1 OFFSET ?)",
                (MAX_WAKE_ROWS,),
            )
            db.execute(
                "DELETE FROM board WHERE board NOT IN (SELECT board FROM board"
                " ORDER BY COALESCE(last_tick, created) DESC LIMIT ?)",
                (MAX_BOARDS,),
            )


def store_path(home: Path) -> Path:
    return Path(home) / STORE_DIRNAME / STORE_FILENAME


def read_wakes(path: Path, *, since: float = 0.0) -> list[Wake]:
    """Every ``wake`` row at or after *since*, oldest first. Opens the file read-only."""
    path = Path(path)
    if not path.exists():
        return []
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as db:
        rows = db.execute(
            "SELECT ts, board, side, item, reason FROM wake WHERE ts >= ? ORDER BY ts, seq",
            (since,),
        ).fetchall()
    return [Wake(*row) for row in rows]

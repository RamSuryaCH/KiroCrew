"""A list that is slow to read out of its view: the walk then reads what is in view, and no more.

An app can build a list row only when it is read. In Notes, hidden, a row out of view took
560 ms and one in view 6 ms, so a walk in order spent all its time on the list and never
reached the open note. So a list is read in one of two ways:

* whole, in order, as every other container. This is the default;
* its rows in view only (:class:`View`), when the list says which those are and others were slow
  (:func:`_is_slow`). The row on each side is read for its texts, which can say
  what the row in view holds (``credential_fields``). It is not listed and has no index.

The first read of a window decides, and ``SnapshotRequest.lists`` keeps what it decided. A
later walk for one of its indices follows that and measures nothing, so an index names the
same row however fast the app is by then and wherever the list was scrolled to.
"""

from __future__ import annotations

import time
from dataclasses import replace
from itertools import chain, islice
from typing import Any, Callable, NamedTuple

from kiro_crew.computer_use import macos_ffi, policy
from kiro_crew.computer_use.credential_fields import text_key
from kiro_crew.computer_use.rows_beside import says_something
from kiro_crew.computer_use.types import (
    AX_CHILDREN,
    AX_DESCRIPTION,
    AX_ROLE,
    AX_ROWS,
    AX_TITLE,
    AX_VALUE,
    AX_VISIBLE_CHILDREN,
    AX_VISIBLE_ROWS,
    ListRows,
    RowsBeside,
)

#: A row out of view is slow when it takes longer than this and :data:`SLOW_TIMES` as long as
#: one in view. The first read of an app that just woke up is slow for any row.
SLOW_SECS = 0.05
SLOW_TIMES = 10
#: How many rows out of view are looked at to tell.
ROWS_LOOKED_AT = 3
#: The most elements of one row that are read for its texts.
MAX_ROW_ELEMENTS = 200
AX_COLUMN_ROLE = "AXColumn"
AX_IDENTIFIER = "AXIdentifier"
AX_HEADER = "AXHeader"


#: Reads a part that is not listed: its texts, or ``None`` when it was not read to its end. A
#: timeout in it ends no other read.
Texts = Callable[[Any], "tuple[str, ...] | None"]


class ListChanged(Exception):
    """The list that an index was given in is another one now, or has fewer rows."""


class Mark(NamedTuple):
    """A place on the walk's stack that is no element: a row of *view* starts, or its end."""

    view: "View"


class View:
    """The rows in view of one list, while the walk goes through them."""

    def __init__(self, rows: ListRows, children: list[Any]) -> None:
        self.rows = rows
        #: The rows, each a +1 reference of the walk's.
        self.children = children
        self.count = rows.stop - rows.start
        self.above: "tuple[str, ...] | None" = ()
        self.below: "tuple[str, ...] | None" = ()
        self.last: tuple[str, ...] = ()
        #: The index of the first record of each row that was reached, then that of the end.
        self.starts: list[int] = []
        self._cut: "int | None" = None

    def reached(self, index: int, *, full: bool) -> None:
        """The walk stands at *index*, before the next row or after the last one. *full*: no
        more records are made, so the row before is not all there."""
        self.starts.append(index)
        if full and self._cut is None:
            self._cut = max(len(self.starts) - 2, 0)

    def beside(self, end: int) -> RowsBeside:
        """What stands around the rows the walk listed. It stopped before *end*."""
        cut = self._cut
        if len(self.starts) <= self.count:
            cut = max(len(self.starts) - 1, 0) if cut is None else cut
            self.starts.append(end)
        below = self.below if cut is None else None
        return RowsBeside(
            tuple(self.starts),
            self.above,
            below,
            unread_above=self.rows.start > (self.above is not None),
            unread_below=cut is not None or self.rows.stop + (below is not None) < self.rows.total,
            last=self.last,
            cut=cut,
        )

    @property
    def unread(self) -> int:
        return self.rows.total - self.count


class Lists:
    """How one walk reads each list it comes to, in the order it comes to them."""

    def __init__(self, known: "tuple[ListRows, ...] | None") -> None:
        self._known = None if known is None else {rows.at: rows for rows in known}
        self._at = -1
        self.views: list[View] = []

    def view(self, element: Any, name: str, texts: "Texts") -> "View | None":
        """The rows of the list *element* to read, or ``None`` to read it whole.

        *name* is what the walk knows the list by, and *texts* reads a part that is not listed.
        Raises :class:`ListChanged`.
        """
        self._at += 1
        who = text_key(f"{name}|{macos_ffi.ax_str(element, AX_IDENTIFIER)}")
        if self._known is None:
            view = self._decided(element, who, texts)
        elif rows := self._known.get(self._at):
            view = _as_before(element, who, rows)
        else:
            return None
        if view is not None:
            self.views.append(view)
        return view

    def _decided(self, element: Any, who: str, texts: "Texts") -> "View | None":
        seen = _in_view(element)
        if seen is None or policy.may_need_the_row_above():
            return None
        name, run = seen
        if not _is_slow(element, name, run, texts) or not _has_only_rows(element, name):
            return None
        last = _last_said(element, name, run.total, texts)
        if last is None:
            return None
        first = max(run.start - 1, 0)
        total, near = macos_ffi.ax_array_part(element, name, first, run.stop + 1)
        above, rest = near[: run.start - first], near[run.start - first :]
        taken, below = rest[: run.stop - run.start], rest[run.stop - run.start :]
        if (total, len(taken)) != (run.total, run.stop - run.start):
            macos_ffi.release_all(near)
            return None
        view = View(ListRows(self._at, who, name, run.start, run.stop, total, _ends(taken)), taken)
        view.last = last
        try:
            view.above = _said(texts(above[0])) if above else ()
            view.below = _said(texts(below[0])) if below else ()
        finally:
            macos_ffi.release_all([*above, *below])
        return view


def _as_before(element: Any, who: str, rows: ListRows) -> View:
    """The part *rows* of the list *element*, which has to be the one it was read from."""
    total, taken = macos_ffi.ax_array_part(element, rows.name, rows.start, rows.stop)
    found = replace(rows, who=who, total=total, ends=_ends(taken))
    if found != rows or len(taken) != rows.stop - rows.start:
        macos_ffi.release_all(taken)
        raise ListChanged
    return View(rows, taken)


def _ends(taken: list[Any]) -> tuple[str, str]:
    """What the app calls the first and the last row of *taken*, where it says so."""
    first, last = (
        (text_key(macos_ffi.ax_str(row, AX_IDENTIFIER)) for row in (taken[0], taken[-1]))
        if taken
        else ("", "")
    )
    return first, last


def _last_said(element: Any, name: str, total: int, texts: "Texts") -> "tuple[str, ...] | None":
    """The texts of the last row of the list that says something, out of :data:`ROWS_LOOKED_AT`.
    ``None`` when that is not known."""
    for at in range(total - 1, max(total - 1 - ROWS_LOOKED_AT, -1), -1):
        _, rows = macos_ffi.ax_array_part(element, name, at, at + 1)
        said = texts(rows[0]) if rows else None
        macos_ffi.release_all(rows)
        if said is None or says_something(said):
            return said
    return None


def _said(texts: "tuple[str, ...] | None") -> "tuple[str, ...] | None":
    """*texts* of the row beside a view, ``None`` when they say nothing: what stands before
    them is not known then."""
    return texts if says_something(texts) else None


def _has_only_rows(element: Any, name: str) -> bool:
    """Has the list *element* nothing but its rows, and columns that say nothing?

    A header or the name of a column can say what a cell in it holds, and a control can stand
    in a column alone. Such a list is read whole.
    """
    if name != AX_ROWS:
        return True  # its children are its rows
    rest = macos_ffi.ax_array_rest(element, AX_CHILDREN, AX_ROWS)
    if rest is None:
        return False
    rows, _ = macos_ffi.ax_array_part(element, AX_ROWS, 0, 0)
    try:
        return not _has(element, AX_HEADER) and all(_is_a_plain_column(one, rows) for one in rest)
    finally:
        macos_ffi.release_all(rest)


def _is_a_plain_column(child: Any, rows: int) -> bool:
    """Is *child* a column without a name or a header, that holds the *rows* again or nothing?"""
    held, _ = macos_ffi.ax_array_part(child, AX_CHILDREN, 0, 0)
    return (
        macos_ffi.ax_str(child, AX_ROLE) == AX_COLUMN_ROLE
        and held in (0, rows)
        and not _has(child, AX_HEADER)
        and not any(macos_ffi.ax_str(child, text) for text in (AX_TITLE, AX_VALUE, AX_DESCRIPTION))
    )


def _has(element: Any, name: str) -> bool:
    """Has *element* something at *name*? An answer that is neither counts as yes."""
    there, err = macos_ffi.ax_attr_error(element, name)
    return there or err not in (macos_ffi.AX_ERR_NO_VALUE, macos_ffi.AX_ERR_ATTRIBUTE_UNSUPPORTED)


def _in_view(element: Any) -> "tuple[str, macos_ffi.AxRun] | None":
    """Which rows of *element* are in view, when it says so and others are not."""
    for name in (AX_ROWS, AX_CHILDREN):
        for shown in (AX_VISIBLE_ROWS, AX_VISIBLE_CHILDREN):
            run = macos_ffi.ax_visible_run(element, name, shown)
            if run is not None:
                return (name, run) if run.stop - run.start < run.total else None
    return None


def _is_slow(element: Any, name: str, run: "macos_ffi.AxRun", texts: "Texts") -> bool:
    """Do rows out of view take far longer to read than one in view?

    Two of :data:`ROWS_LOOKED_AT` have to. The row right beside the view is none of them: an
    app builds that one ahead, and it is as quick as those in view. Any other can be too, when
    it was in view not long ago.
    """
    further = chain(range(run.stop + 1, run.total), range(run.start - 2, -1, -1))
    away = tuple(islice(further, ROWS_LOOKED_AT))
    shown = _secs(element, name, run.start, texts) if len(away) >= 2 else 0.0
    slow = 0
    for left, at in enumerate(away, start=1):
        took = _secs(element, name, at, texts)
        slow += took > SLOW_SECS and took >= SLOW_TIMES * shown
        if slow >= 2 or slow + len(away) - left < 2:
            break
    return slow >= 2


def _secs(element: Any, name: str, at: int, texts: "Texts") -> float:
    """How long row *at* takes to be read to its end. The row itself can answer at once while
    every text below it is slow."""
    _, rows = macos_ffi.ax_array_part(element, name, at, at + 1)
    started = time.monotonic()
    for row in rows:
        texts(row)
    took = time.monotonic() - started
    macos_ffi.release_all(rows)
    return took


__all__ = [
    "MAX_ROW_ELEMENTS",
    "SLOW_SECS",
    "SLOW_TIMES",
    "ListChanged",
    "Lists",
    "Mark",
    "View",
]

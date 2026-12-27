"""A list that is slow to read out of its view is read in view only, with an index that holds.

An app can build a list row only when it is read, so a walk that reads every row of a long
list spends its time limit there and never reaches the open item. What these tests pin:
when a list is read that way and when it is read whole; that no text is shown when what can
say what it holds was not read; and that an index names the same row in a later walk.
"""

from __future__ import annotations

import base64
import random
from dataclasses import replace

import pytest
from computer_use_snapshot_macos_helpers import (  # noqa: F401
    _APP,
    _req,
    _stage_element,
    _stage_window,
    fakes_fixture,
)
from test_computer_use_ffi import _Fakes
from test_computer_use_macos_read_timeout import _stall_attribute

from kiro_crew.computer_use import (
    macos_driver,
    macos_ffi,
    macos_ffi_ax,
    render,
    snapshot_macos,
    type_text_macos,
    walk_stop,
)
from kiro_crew.computer_use.index import SnapshotIndex
from kiro_crew.computer_use.service import ComputerUseService
from kiro_crew.computer_use.types import ElementRec, Snapshot, SnapshotRequest
from kiro_crew.platform.context import current_context, scoped_context
from kiro_crew.platform.defaults import DefaultCredentialPolicy
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.synthetic_credentials import aws_secret

pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

_NOT_READ = "[not shown: the row beside it was not read]"
_DASHES, _KIND = "-" * 5, "PRIVATE" + " KEY"
_BEGIN, _END = f"{_DASHES}BEGIN {_KIND}{_DASHES}", f"{_DASHES}END {_KIND}{_DASHES}"


def _row(fakes: _Fakes, name: str) -> int:
    return _stage_element(
        fakes, {"role": "AXRow", "children": [{"role": "AXStaticText", "value": name}]}
    )


def _key_line(seed: int) -> str:
    """A line as a private key has them."""
    return base64.b64encode(random.Random(seed).randbytes(48)).decode()


def _see(fakes: _Fakes, table: int, rows: list[int], attribute: str = "AXVisibleRows") -> None:
    fakes.ax.attrs[(table, attribute)] = fakes.new_array(rows)


def _table(fakes: _Fakes, rows: list[int], visible: list[int], *beside: int) -> int:
    table = _stage_element(fakes, {"role": "AXTable", "title": "Items"})
    fakes.ax.attrs[(table, "AXRows")] = fakes.new_array(rows)
    fakes.ax.attrs[(table, "AXChildren")] = fakes.new_array([*rows, *beside])
    if visible:
        _see(fakes, table, visible)
    return table


def _beside(fakes: _Fakes, *first: int) -> int:
    """A window of the elements *first* with a text after them. Returns the window."""
    text = _stage_element(fakes, {"role": "AXTextArea", "value": "The open item"})
    window = _stage_window(fakes)
    fakes.ax.attrs[(window, "AXChildren")] = fakes.new_array([*first, text])
    return window


def _texts(records: "tuple[ElementRec, ...]") -> list[str]:
    return [rec.value for rec in records if rec.value]


def _walked(window: int, **budget: int) -> "tuple[list[str], object]":
    records, stats, _ = snapshot_macos._walk(window, _req(**budget))
    return _texts(records), stats


def _read(**budget: int) -> Snapshot:
    return render.cleaned(snapshot_macos.build_snapshot(_APP, _req(**budget)))


def _budget(snap: Snapshot) -> SnapshotRequest:
    """What the service keeps of a read for the walks that follow it."""
    return replace(_req(), lists=snap.lists)


class _Slow:
    """The clock moves on by what each look at a row takes: 6 ms, or what *secs* says."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.clock = ManualClock()
        self.clock.install(monkeypatch, snapshot_macos)
        if hasattr(snapshot_macos, "walk_view_macos"):
            self.clock.install(monkeypatch, snapshot_macos.walk_view_macos)
        self.secs: dict[int, float] = {}
        self.asked: list[int] = []
        self.window = 0
        read = macos_ffi.ax_str

        def ax_str(element: int, name: str) -> str:
            if name == "AXRole":
                self.asked.append(element)
                self.clock.advance(self.secs.get(element, 0.0))
            return read(element, name)

        monkeypatch.setattr(macos_ffi, "ax_str", ax_str)

    def take(self, rows: list[int], secs: float) -> None:
        self.secs.update(dict.fromkeys(rows, secs))


@pytest.fixture(name="slow")
def slow_fixture(monkeypatch: pytest.MonkeyPatch) -> _Slow:
    return _Slow(monkeypatch)


def _slow_list(fakes: _Fakes, slow: _Slow, lines: list[str], first: int, stop: int) -> list[int]:
    """A window with a list of *lines*, in view from *first* to before *stop*. Those are quick,
    and so is the row on each side of them, which an app builds ahead."""
    rows = [_row(fakes, line) for line in lines]
    slow.take(rows, 0.56)
    slow.take(rows[max(first - 1, 0) : stop + 1], 0.006)
    slow.window = _beside(fakes, _table(fakes, rows, rows[first:stop]))
    return rows


def _names(count: int) -> list[str]:
    return [f"Row {i}" for i in range(count)]


class TestWhichWayAListIsRead:
    def test_a_slow_one_gives_its_rows_in_view_and_then_the_open_item(
        self, fakes: _Fakes, slow: _Slow
    ):
        rows = _slow_list(fakes, slow, _names(40), 20, 24)
        started = slow.clock.monotonic()
        snapshot_macos._walk(slow.window, _req())
        took = slow.clock.monotonic() - started
        snap = _read()
        assert _texts(snap.elements) == ["Row 20", "Row 21", "Row 22", "Row 23", "The open item"]
        assert [rec.index for rec in snap.elements] == list(range(len(snap.elements)))
        assert took < 4 * 0.56
        # Two rows are looked at to tell, and one more that is quick can stand between them.
        asked = {*rows[:19], *rows[27:]} & set(slow.asked)
        assert asked == {rows[39]}, "the last row, and no other, was asked anything"
        assert (snap.truncated, snap.walk_stop, snap.rows_unread) == (True, walk_stop.ROWS, 36)
        tree = render.render_tree(snap, text_limit=200)
        assert "[36 list rows that are scrolled out of view are not shown" in tree
        assert "out of view, not gone" in tree and "Row 19" not in tree and "Row 24" not in tree

    @pytest.mark.parametrize(
        ("shown", "out"),
        [(0.006, 0.006), (0.001, 0.04), (0.02, 0.15), (0.5, 0.56)],
        ids=[
            "quick",
            "under a twentieth of a second",
            "not ten times",
            "an app that is slow anyway",
        ],
    )
    def test_any_other_is_read_whole(self, fakes: _Fakes, slow: _Slow, shown: float, out: float):
        rows = _slow_list(fakes, slow, _names(8), 3, 5)
        slow.take(rows, out)
        slow.take(rows[3:5], shown)
        snap = _read()
        assert _texts(snap.elements) == [*_names(8), "The open item"]
        assert (snap.truncated, snap.rows_unread) == (False, 0)

    @pytest.mark.parametrize(("quick", "whole"), [([25], False), ([25, 26], True)])
    def test_two_of_three_rows_have_to_be_slow(
        self, fakes: _Fakes, slow: _Slow, quick: list[int], whole: bool
    ):
        """One that was in view not long ago is quick still."""
        rows = _slow_list(fakes, slow, _names(40), 20, 24)
        slow.take([rows[at] for at in quick], 0.006)
        assert (_read().rows_unread == 0) is whole

    @pytest.mark.parametrize("why", ["all in view", "none named", "in two parts", "foreign"])
    def test_one_that_does_not_say_which_part_is_in_view_is_read_whole(
        self, fakes: _Fakes, slow: _Slow, why: str
    ):
        rows = [_row(fakes, name) for name in _names(6)]
        slow.take(rows, 0.3)
        seen = {"all in view": rows, "none named": [], "in two parts": [rows[1], rows[4]]}
        other = [_row(fakes, "Elsewhere")]
        _beside(fakes, _table(fakes, rows, seen.get(why, other)))
        assert _texts(_read().elements)[:6] == _names(6)

    @pytest.mark.parametrize("attribute", ["AXVisibleRows", "AXVisibleChildren"])
    def test_a_list_can_name_its_rows_by_its_children(
        self, fakes: _Fakes, slow: _Slow, attribute: str
    ):
        rows = [_row(fakes, name) for name in _names(9)]
        slow.take(rows, 0.56)
        slow.take(rows[4:6], 0.006)
        box = _stage_element(fakes, {"role": "AXList", "title": "Items"})
        _see(fakes, box, rows, "AXChildren")
        _see(fakes, box, rows[4:6], attribute)
        _beside(fakes, box)
        assert _texts(_read().elements) == ["Row 4", "Row 5", "The open item"]

    @pytest.mark.parametrize(
        ("beside", "in_view_only"),
        [
            ("a column with nothing", True),
            ("a column with the rows", True),
            ("a named column", False),
            ("a column with a header", False),
            ("a column with a button of its own", False),
            ("a header", False),
            ("a header that is no child", False),
        ],
    )
    def test_a_table_whose_columns_say_something_is_read_whole(
        self, fakes: _Fakes, slow: _Slow, beside: str, in_view_only: bool
    ):
        """Notes has one column, with no name, no header and no children."""
        rows = [_row(fakes, name) for name in _names(9)]
        slow.take(rows, 0.56)
        slow.take(rows[3:7], 0.006)
        button = _stage_element(fakes, {"role": "AXButton", "title": "Sort"})
        named = beside == "a named column"
        other = _stage_element(fakes, {"role": "AXColumn", "title": "Token" if named else ""})
        if beside == "a header":
            other = button
        held = {"a column with the rows": rows, "a column with a button of its own": [button]}
        fakes.ax.attrs[(other, "AXChildren")] = fakes.new_array(held.get(beside, []))
        if beside == "a column with a header":
            fakes.ax.attrs[(other, "AXHeader")] = button
        table = _table(fakes, rows, rows[4:6], other)
        if beside == "a header that is no child":
            fakes.ax.attrs[(table, "AXHeader")] = button
        _beside(fakes, table)
        assert (_read().rows_unread > 0) is in_view_only

    def test_rows_past_the_child_cap_are_found(self, fakes: _Fakes, slow: _Slow):
        _slow_list(fakes, slow, _names(600), 580, 583)
        assert _texts(_read().elements) == ["Row 580", "Row 581", "Row 582", "The open item"]

    @pytest.mark.parametrize("first", [0, 6])
    def test_a_list_scrolled_to_an_end_has_one_neighbour(
        self, fakes: _Fakes, slow: _Slow, first: int
    ):
        _slow_list(fakes, slow, _names(8), first, first + 2)
        shown = [f"Row {first}", f"Row {first + 1}", "The open item"]
        assert _texts(_read().elements) == shown

    @pytest.mark.parametrize("declared", ["missing", False, 1, True, "raises"])
    def test_a_policy_with_rules_of_its_own_has_to_allow_it(
        self, fakes: _Fakes, slow: _Slow, declared: object
    ):
        class _Own(DefaultCredentialPolicy):
            def __getattr__(self, name: str) -> object:
                if name != "rules_read_one_text" or declared == "missing":
                    raise AttributeError(name)
                if declared == "raises":
                    raise RuntimeError("not now")
                return declared

        _slow_list(fakes, slow, _names(8), 3, 5)
        with scoped_context(replace(current_context(), credentials=_Own())):
            snap = _read()
        assert bool(snap.rows_unread) is (declared is True)

    def test_a_password_field_in_a_row_beside_them_counts(self, fakes: _Fakes, slow: _Slow):
        rows = _slow_list(fakes, slow, _names(8), 3, 5)
        secret = _stage_element(fakes, {"role": "AXTextField", "subrole": "AXSecureTextField"})
        name = _stage_element(fakes, {"role": "AXStaticText", "value": "Name"})
        fakes.ax.attrs[(rows[2], "AXChildren")] = fakes.new_array([name, secret])
        assert _read().has_secure is True


class TestWhatIsNotShown:
    @pytest.mark.parametrize("first", range(1, 9))
    @pytest.mark.parametrize("height", [1, 2, 4])
    def test_no_line_of_a_key_from_wherever_the_view_starts(
        self, fakes: _Fakes, slow: _Slow, first: int, height: int
    ):
        body = [*(_key_line(seed) for seed in range(6)), "c2hvcnQx"]
        lines = [_BEGIN, *body, _END, "After it."]
        _slow_list(fakes, slow, [*lines, "The end"], first, min(first + height, 10))
        snap = _read()
        tree = render.render_tree(snap, text_limit=500)
        shown = [line for line in body if line[:8] in tree]
        # The short last line alone says nothing, unless the END line stands below it.
        assert shown in ([], ["c2hvcnQx"]) and (not shown or first + height <= 7)
        assert '"The open item"' in tree

    @pytest.mark.parametrize("side", ["above", "below"])
    def test_a_value_that_the_row_beside_it_names(self, fakes: _Fakes, slow: _Slow, side: str):
        secret = f'"{aws_secret()}"'
        names = f"aws_access_key_id = AKIA{'QX7LM2PW9ZZT4RVB'}"
        lines = ["Top", names, secret, "Next", "End", "."]
        first = 2
        if side == "below":
            lines, first = ["Top", ".", "Next", secret, names, "End"], 2
        _slow_list(fakes, slow, lines, first, first + 2)
        snap = _read()
        tree = render.render_tree(snap, text_limit=500)
        assert secret.strip('"')[:12] not in tree and '"Next"' in tree and "AKIA" not in tree

    @pytest.mark.parametrize("away", [1, 2, 3, 5])
    @pytest.mark.parametrize("side", ["above", "below"])
    def test_an_aws_secret_whose_id_is_some_rows_away(
        self, fakes: _Fakes, slow: _Slow, side: str, away: int
    ):
        secret, key_id = aws_secret(), f"AKIA{'QX7LM2PW9ZZT4RVB'}"
        between = [f"note {i}" for i in range(away - 1)]
        lines = ["Top", "Up", key_id, *between, secret, "Next", *_names(4)]
        first = lines.index(secret)
        if side == "below":
            lines = ["Top", "Up", "Next", secret, *between, key_id, *_names(4)]
            first = 2
        _slow_list(fakes, slow, lines, first, first + 2)
        snap = _read()
        assert snap.rows_unread and secret[:12] not in str(_texts(snap.elements))
        assert "Next" in _texts(snap.elements)

    def test_a_path_as_long_as_a_secret_is_shown(self, fakes: _Fakes, slow: _Slow):
        """40 characters with no other mark: with a key ID beside it, it would be taken out."""
        paths = [
            "crew/connections/vendors/microsoft/graph",
            "SnapshotsOfWindowsKeepRowsOutsideTheView"[:40],
        ]
        assert {len(path) for path in paths} == {40}
        _slow_list(fakes, slow, [*_names(4), *paths, *_names(4)], 4, 6)
        assert _texts(_read().elements) == [*paths, "The open item"]

    @pytest.mark.parametrize("first", [1, 2, 3])
    def test_the_password_of_a_netrc_entry(self, fakes: _Fakes, slow: _Slow, first: int):
        lines = ["machine example.org", "login me", "account mine", "password hunter2xyz"]
        _slow_list(fakes, slow, [*lines, "Next", *_names(5)], first, 5)
        snap = _read()
        assert snap.rows_unread and "hunter2xyz" not in str(_texts(snap.elements))
        assert "Next" in _texts(snap.elements)

    @pytest.mark.parametrize("why", ["no text", "times out"])
    def test_the_row_next_to_one_that_was_not_read(
        self, fakes: _Fakes, slow: _Slow, monkeypatch: pytest.MonkeyPatch, why: str
    ):
        """The label can stand above an empty row, and whoever reads on would find it."""
        rows = _slow_list(fakes, slow, _names(9), 3, 6)
        blank = _stage_element(fakes, {"role": "AXRow", "children": [{"role": "AXImage"}]})
        if why == "no text":
            fakes.ax.attrs[(rows[2], "AXChildren")] = fakes.new_array([blank])
        else:
            slow.clock.install(monkeypatch, macos_ffi_ax)
            _stall_attribute(fakes, slow.clock, rows[2], "AXSubrole")
        assert _texts(_read().elements) == [_NOT_READ, "Row 4", "Row 5", "The open item"]

    @pytest.mark.parametrize("why", ["no text", "times out"])
    def test_a_list_whose_end_is_not_known_is_read_whole(
        self, fakes: _Fakes, slow: _Slow, monkeypatch: pytest.MonkeyPatch, why: str
    ):
        """What follows the list stands right below its last row, which can say what it holds."""
        rows = _slow_list(fakes, slow, _names(12), 3, 6)
        for row in rows[9:] if why == "no text" else ():
            fakes.ax.attrs[(row, "AXChildren")] = fakes.new_array([])
        if why == "times out":
            slow.clock.install(monkeypatch, macos_ffi_ax)
            _stall_attribute(fakes, slow.clock, rows[11], "AXSubrole")
        assert _read().rows_unread == 0

    @pytest.mark.parametrize("blank", [0, 2])
    def test_the_last_row_names_what_stands_below_the_list(
        self, fakes: _Fakes, slow: _Slow, blank: int
    ):
        rows = [_row(fakes, text) for text in (*_names(9), "Authorization: Bearer", *[""] * blank)]
        slow.take(rows, 0.56)
        slow.take(rows[2:6], 0.006)
        token = _stage_element(fakes, {"role": "AXStaticText", "value": "qx7-lm2.pw9zz8d7f6g5"})
        _beside(fakes, _table(fakes, rows, rows[3:5]), token)
        snap = _read()
        assert snap.rows_unread and "qx7-lm2" not in str(_texts(snap.elements))
        assert _texts(snap.elements)[-1] == "The open item"

    def test_an_edge_row_without_a_text_hands_the_doubt_on(self, fakes: _Fakes, slow: _Slow):
        rows = _slow_list(fakes, slow, _names(9), 3, 6)
        for row in rows[2:4]:
            blank = _stage_element(fakes, {"role": "AXImage"})
            fakes.ax.attrs[(row, "AXChildren")] = fakes.new_array([blank])
        assert _texts(_read().elements) == [_NOT_READ, "Row 5", "The open item"]

    def test_the_last_row_of_a_read_that_stopped_in_the_list(self, fakes: _Fakes, slow: _Slow):
        """By its node budget. The open item has a place kept for it, and is not a row."""
        _slow_list(fakes, slow, _names(12), 3, 9)
        names = [f"Row {i}" for i in range(3, 9)]
        seen = set()
        for nodes in range(3, 18):
            texts = _texts(_read(max_nodes=nodes).elements)
            rows = [text for text in texts if text != "The open item"]
            if rows:
                stopped = rows != names
                assert not stopped or rows == [*names[: len(rows) - 1], _NOT_READ]
                seen.add((stopped, "The open item" in texts))
        assert {(True, True), (False, True)} <= seen

    def test_the_last_row_of_a_read_that_ran_out_of_time(self, fakes: _Fakes, slow: _Slow):
        rows = _slow_list(fakes, slow, _names(12), 3, 9)
        slow.take(rows[5:6], 60.0)
        snap = _read()
        assert _texts(snap.elements) == ["Row 3", _NOT_READ]
        assert snap.walk_stop == walk_stop.TIME

    def test_ordinary_rows_are_shown_as_they_are(self, fakes: _Fakes, slow: _Slow):
        names = ["Screenshot", "Quarterly-planning", "Meeting notes", "IMG_20261227", "general"]
        _slow_list(fakes, slow, [*_names(9), *names, "Last"], 9, 14)
        assert _texts(_read().elements) == [*names, "The open item"]


class TestASelection:
    def _selected(self, fakes: _Fakes, slow: _Slow, text: str, source: str = "") -> str:
        key = _key_line(5)
        _slow_list(fakes, slow, ["Top", "Label above", "In view", key, "Below", "End"], 2, 4)
        snap = snapshot_macos.build_snapshot(_APP, _req())
        snap = replace(snap, selected_text=text.format(key=key), selected_from=source)
        return render.cleaned(snap).selected_text

    @pytest.mark.parametrize(
        ("text", "source", "shown"),
        [
            ("In view", "", True),
            ("open item", "The open item", True),
            ("view\n{key}", "", False),
            ("Label above\nIn view", "", False),
            ("abel ab", "", False),
            ("Below", "", False),
            ("words of a row that nobody read", "", False),
            ("words of a row that nobody read", "The words of a row that nobody read", False),
        ],
    )
    def test_it_is_shown_only_when_all_of_it_is(
        self, fakes: _Fakes, slow: _Slow, text: str, source: str, shown: bool
    ):
        assert self._selected(fakes, slow, text, source) == (
            text if shown else "[REDACTED: credential]"
        )


class TestAnIndexNamesTheSameRow:
    def _list(self, fakes: _Fakes, slow: _Slow) -> "tuple[int, list[int], Snapshot]":
        rows = _slow_list(fakes, slow, _names(20), 8, 11)
        table = next(
            element for (element, name), _ in fakes.ax.attrs.items() if name == "AXVisibleRows"
        )
        return table, rows, _read()

    def _found(self, snap: Snapshot, index: int) -> "str | None":
        rec = snap.elements[index]
        with snapshot_macos.resolve_element(_APP, rec, _budget(snap)) as (element, found):
            assert (element is None) is (found is None)
            return None if found is None else found.value

    def test_after_a_scroll_and_when_the_app_is_quick_by_then(self, fakes: _Fakes, slow: _Slow):
        table, rows, snap = self._list(fakes, slow)
        _see(fakes, table, rows[2:5])
        slow.take(rows, 0.0)
        slow.asked.clear()
        assert [self._found(snap, rec.index) for rec in snap.elements] == [
            rec.value for rec in snap.elements
        ]
        assert not {rows[7], rows[11]} & set(slow.asked), "the rows beside them are not read again"

    def test_a_fresh_read_decides_anew(self, fakes: _Fakes, slow: _Slow):
        table, rows, snap = self._list(fakes, slow)
        assert _budget(snap).lists
        _see(fakes, table, rows[2:5])
        slow.take(rows, 0.56)
        slow.take(rows[2:5], 0.006)
        again = snapshot_macos.build_snapshot(_APP, _budget(snap))
        assert _texts(again.elements)[:3] == ["Row 2", "Row 3", "Row 4"]

    @pytest.mark.parametrize(
        "change",
        [
            "fewer rows",
            "one row less above",
            "another first row",
            "another title",
            "another identifier",
        ],
    )
    def test_nothing_is_there_once_the_list_is_another_one(
        self, fakes: _Fakes, slow: _Slow, change: str
    ):
        table, rows, snap = self._list(fakes, slow)
        if change == "fewer rows":
            fakes.ax.attrs[(table, "AXRows")] = fakes.new_array(rows[:10])
        elif change == "one row less above":
            fakes.ax.attrs[(table, "AXRows")] = fakes.new_array(rows[1:])
        elif change == "another first row":
            fakes.ax.attrs[(rows[8], "AXIdentifier")] = fakes.new_string("another note")
        else:
            name = "AXTitle" if "title" in change else "AXIdentifier"
            fakes.ax.attrs[(table, name)] = fakes.new_string("Trash")
        last = next(rec.index for rec in snap.elements if rec.value == "Row 9")
        assert self._found(snap, last) is None

    def test_a_list_that_was_read_whole_stays_so(self, fakes: _Fakes, slow: _Slow):
        rows = _slow_list(fakes, slow, _names(8), 3, 5)
        slow.take(rows, 0.0)
        snap = _read()
        slow.take(rows, 0.56)
        slow.take(rows[3:5], 0.006)
        last = snap.elements[-1]
        assert last.value == "The open item" and self._found(snap, last.index) == last.value

    def test_two_readings_for_typing_read_the_same_rows(self, fakes: _Fakes, slow: _Slow):
        table, rows, snap = self._list(fakes, slow)
        before = type_text_macos._read_window(_APP, _budget(snap), "open")
        _see(fakes, table, rows[2:5])
        slow.take(rows, 0.0)
        assert before == type_text_macos._read_window(_APP, _budget(snap), "open")
        assert before is not None and before.shown == 1

    def test_every_element_is_released(self, fakes: _Fakes, slow: _Slow):
        table, rows, snap = self._list(fakes, slow)
        before = len(fakes.heap.live)
        _read()
        for rec in snap.elements:
            self._found(snap, rec.index)
        slow.take(rows[7:8], 60.0)
        _read()
        fakes.ax.attrs[(table, "AXRows")] = fakes.new_array(rows[:10])
        kept = len(fakes.heap.live) - before
        self._found(snap, snap.elements[-1].index)
        assert (kept, len(fakes.heap.live) - before) == (1, 1), "only the array staged here"

    def test_the_service_keeps_the_decision_for_the_walks_that_follow(
        self, fakes: _Fakes, slow: _Slow
    ):
        self._list(fakes, slow)
        svc = ComputerUseService(backend=macos_driver.MacOSBackend(), idx=SnapshotIndex())
        snap = svc.snapshot(_APP, _req(), session_key="s")
        assert snap.walk_budget is not None and snap.walk_budget.lists == snap.lists
        assert snap.lists and snap.beside == (), "the texts beside the view are not kept"
        assert snap.image_path == ""


def test_a_request_without_a_decision_reads_as_before():
    assert SnapshotRequest().lists is None

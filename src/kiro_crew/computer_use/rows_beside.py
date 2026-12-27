"""The rows a list has in view, searched for credentials with what stands around them.

A macOS walk can read only the rows in view of a list (``walk_view_macos``). Another row can
say what one of them holds: a header whose token stands in the row below, the ID an access key
goes with. So the walk hands over the texts of the row before and after them (``RowsBeside``).
They are searched with the rest and never shown.

What was not read can matter too, and then nothing of the row it could matter for is shown:

* a row whose neighbour was not read, or has no text, and the rows from the one on in which the
  walk stopped (:data:`BESIDE_UNREAD`);
* a part of a private key whose first line can stand further up (:meth:`Searched._keep_back_keys`);
* a value that a row further away can name: the machine of a ``.netrc`` entry, the ID of an AWS
  secret key. The rows are searched again with such a row where the unread ones are
  (:data:`_FURTHER`), and what any search takes out is not shown.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from itertools import groupby

from kiro_crew.computer_use.credential_fields import WITHHELD
from kiro_crew.computer_use.types import RowsBeside

#: Stands for a text of a row in view whose neighbour was not read.
BESIDE_UNREAD = "[not shown: the row beside it was not read]"
_BEGIN, _END = "-----BEGIN ", "-----END "
_BASE64 = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/=")
#: What an unread row can say that names a value more than one row away. The second has a
#: ``.netrc`` entry stop in the middle of a pair, whose rest is the row right beside the view.
_KEY_ID = "AKIA" + "Q7" * 8
_FURTHER = ("machine x", "machine x login", _KEY_ID)
#: How long an AWS secret key is.
_SECRET = 40
#: How many texts of a key are no lines of it: ``Proc-Type`` and ``DEK-Info``, each a name and a
#: value, and a short last line.
_HEADINGS = 5
#: From which length on a word of base64 can be a line of a key.
_CHANCE = 20

Row = tuple[str, ...]


def says_something(row: "Sequence[str] | None") -> bool:
    """Has *row* a text with a character that can be seen?"""
    return any(char.isprintable() and not char.isspace() for text in row or () for char in text)


class Searched:
    """The texts of a walk's records with those around each list's view."""

    def __init__(self, rows: Sequence[Row], beside: Sequence[RowsBeside]) -> None:
        #: What is to be searched, in the window's order.
        self.rows: list[Row] = []
        #: The record each is, or ``None``, and which of them are one row of a list.
        self._of: list["int | None"] = []
        self._line: list[int] = []
        self._kept_back: dict[tuple[int, int], str] = {}
        #: Before which of :attr:`rows` unread ones stand.
        self._unread: list[int] = []
        starts = {at for one in beside for at in one.starts}
        begun: dict[int, int] = {}
        #: Where each part below unread rows starts, and where its list ends: what follows a
        #: list with unread rows at its end is such a part too.
        views: dict[int, int] = {}
        for index in range(len(rows) + 1):
            # A list inside a row ends before the list that row is in.
            for at in reversed(range(len(beside))):
                if beside[at].starts[-1] == index and at in begun:
                    self._end(beside[at], begun[at], views)
                    del begun[at]
            for at, one in enumerate(beside):
                if one.starts[0] == index:
                    begun[at] = len(self.rows)
                    if one.unread_above:
                        self._unread.append(len(self.rows))
                    self._add(None, one.above)
                    if one.starts[-1] == index:
                        self._end(one, begun[at], views)
                        del begun[at]
            if index < len(rows):
                self._add(index, rows[index], goes_on=bool(begun) and index not in starts)
        for start, end in views.items():
            self._keep_back_keys(start, end)
        for one in beside:
            self._keep_back_edges(rows, one)

    def _end(self, one: RowsBeside, start: int, views: dict[int, int]) -> None:
        self._add(None, one.below)
        if one.unread_above:
            views[start] = len(self.rows)
        if one.unread_below:
            # A key that is still open here ends in a row that was not read.
            self._add(None, _end_of_open_key(self.rows[start:]))
            self._unread.append(len(self.rows))
            gap = len(self.rows)
            self._add(None, one.last)
            views[gap] = len(self.rows)

    def _add(self, index: "int | None", row: "Row | None", *, goes_on: bool = False) -> None:
        if row:
            self.rows.append(tuple(row))
            self._of.append(index)
            last = self._line[-1] if self._line else 0
            self._line.append(last if goes_on else last + 1)

    def _keep_back(self, index: "int | None", row: Row, mark: str) -> None:
        if index is not None:
            self._kept_back.update({(index, at): mark for at, text in enumerate(row) if text})

    def _keep_back_keys(self, start: int, end: int) -> None:
        """What from *start* on, below unread rows, can be a line of a private key.

        In the list, which ends at *end*, a row with a word that can be one
        (:func:`_is_key_line`), and the row that says something right before the END line of a
        key, whose last line can be short. A key can go on in what follows the list. There the
        look ends once :data:`_HEADINGS` texts were no such line.
        """
        stop = next((at for at in self._unread if at >= end), len(self.rows))
        before: list[int] = []
        passed = 0
        for _, found in groupby(range(start, stop), self._line.__getitem__):
            line = list(found)
            texts = [text for at in line for text in self.rows[at]]
            beyond = line[0] >= end
            if not says_something(texts) or (beyond and _is_a_number(texts)):
                continue
            # Not a line number, nor the sign that a listing sets before each line.
            words = [
                word
                for text in texts
                for word in _words(text)
                if len(word) > 3 and not word.isdecimal()
            ]
            # What follows a list can be a long text with such a word somewhere in it.
            key = any(map(_is_key_line, words[:1] if beyond else words))
            closes = any("PRIVATE KEY" in rest for text in texts for rest in text.split(_END)[1:])
            if beyond and not (closes or key):
                if passed == _HEADINGS:
                    break
                passed += 1
            for at in (*before, *line) if closes else line if key else ():
                self._keep_back(self._of[at], self.rows[at], WITHHELD)
            if beyond and closes:
                break
            before = line

    def _keep_back_edges(self, rows: Sequence[Row], one: RowsBeside) -> None:
        """The first and the last row in view that says something, when what is beside it is not
        known, and every row from the one on in which the walk stopped."""
        listed = [range(*ends) for ends in zip(one.starts, one.starts[1:])]
        cut = len(listed) if one.cut is None else one.cut
        # With no such row in view, what follows the list is next to the unknown one.
        after = (
            []
            if one.unread_below
            else [range(at, at + 1) for at in range(one.starts[-1], len(rows))]
        )
        for missing, order in ((one.above, [*listed, *after]), (one.below, listed[::-1])):
            for line in order if missing is None else ():
                for at in line:
                    self._keep_back(at, rows[at], BESIDE_UNREAD)
                if any(says_something(rows[at]) for at in line):
                    break
        for line in listed[cut:]:
            for at in line:
                self._keep_back(at, rows[at], BESIDE_UNREAD)

    def clean(self, search: "Callable[[list[Row]], list[Row]]", cleaned: list[Row]) -> list[Row]:
        """*cleaned*, what *search* leaves of :attr:`rows`, without what it finds when the
        unread rows say something."""
        for further in _FURTHER if self._unread else ():
            rows: list[Row] = []
            own: list[int] = []
            for at in range(len(self.rows) + 1):
                rows += [(further,)] * self._unread.count(at)
                if at < len(self.rows):
                    own.append(len(rows))
                    rows.append(self.rows[at])
            again = search(rows)
            only_an_id = further == _KEY_ID
            cleaned = [
                tuple(
                    one if only_an_id and _is_a_name(text) else _stricter(text, one, two)
                    for text, one, two in zip(given, before, again[at])
                )
                for given, before, at in zip(self.rows, cleaned, own)
            ]
        return cleaned

    def shown(self, cleaned: Sequence[Row]) -> list[Row]:
        """The records' rows of *cleaned*, which is :attr:`rows` without credentials."""
        return [
            tuple(
                self._kept_back.get((index, i), text) if text else text
                for i, text in enumerate(row)
            )
            for index, row in zip(self._of, cleaned)
            if index is not None
        ]

    def left(self, cleaned: Sequence[Row], *, beside: bool) -> list[Row]:
        """*cleaned* with :data:`WITHHELD` for each text that is not shown, to tell what else
        may not be. With *beside* the rows around a view are such texts."""
        return [
            tuple(
                (
                    WITHHELD
                    if text and ((index, i) in self._kept_back or (beside and index is None))
                    else text
                )
                for i, text in enumerate(row)
            )
            for index, row in zip(self._of, cleaned)
        ]


def _is_a_number(texts: Sequence[str]) -> bool:
    return "".join(texts).strip().strip(":|.").isdecimal()


def _words(text: str) -> list[str]:
    """The words of *text* without the signs that a listing sets at their ends."""
    return [word.strip("\"'`,;|\\>") for word in text.split()]


def _is_key_line(word: str) -> bool:
    """Can *word* be a line of a private key: base64 as long as one, or shorter, since some
    programs write shorter lines, that reads as no name?"""
    return len(word) >= _CHANCE and _BASE64.issuperset(word) and not _reads_as_a_name(word)


def _is_a_name(text: str) -> bool:
    """Is every word of *text* that is as long as an AWS secret key a path, a name or a hash?

    With a key ID beside it any word of that length counts as a key. Here nobody read an ID.
    """
    words = "".join(c if c in _BASE64 and c != "=" else " " for c in text).split()
    return all(_reads_as_a_name(word) for word in words if len(word) == _SECRET)


def _reads_as_a_name(word: str) -> bool:
    """Does *word* read as a path, a name or a hash, and not as chance?

    It has no capitals, or few capitals and digits that do not take turns all the time. Of
    20,000 random words of 40 characters one is like that, and of 280 of 20 characters.
    """
    capitals, digits = (sum(map(kind, word)) for kind in (str.isupper, str.isdigit))
    if capitals == 0:
        return True
    few = 7 * capitals <= 2 * len(word) and 20 * digits <= len(word)
    return few and "+" not in word and 5 * _changes(word) < 3 * len(word)


def _changes(word: str) -> int:
    """How often *word* changes between small letters, capitals, digits and signs."""
    kinds = [(c.isdigit(), c.isupper(), c.isalpha()) for c in word]
    return sum(one != two for one, two in zip(kinds, kinds[1:]))


def _stricter(given: str, one: str, other: str) -> str:
    """What is left of *given* in both of two searches."""
    if one in (given, other):
        return other
    return one if other == given else WITHHELD


def _end_of_open_key(rows: Sequence[Row]) -> Row:
    """The END line for a BEGIN line in *rows* that has none after it."""
    text = "\n".join(part for row in rows for part in row)
    _, begin, rest = text.rpartition(_BEGIN)
    kind, dashes, body = rest.partition("-----")
    return (f"{_END}{kind}-----",) if begin and dashes and _END not in body else ()


__all__ = ["BESIDE_UNREAD", "Searched", "says_something"]

"""What a list shows in view only, a whole read of the same window shows too.

Each sample of a leak with several lines in the redaction corpus, and a few more, is laid out
as the rows of a list in many ways: with line numbers, a name and a value apart, empty rows
between, a part of it before or after the list. A view of a few rows is then compared with a
whole read. The layouts are drawn with a fixed seed for each sample.
"""

from __future__ import annotations

import base64
import importlib
import itertools
import random
from typing import Any, Callable

import pytest
from redaction_verifier_corpus import LEAKS

from kiro_crew.computer_use import render
from kiro_crew.computer_use.types import AppRef, ElementRec, Snapshot
from kiro_crew.testing.synthetic_credentials import aws_secret

Record = tuple[str, str]
_DASHES, _KEY = "-" * 5, "PRIVATE" + " KEY"


def _body(count: int, width: int = 48) -> list[str]:
    return [base64.b64encode(random.Random(i).randbytes(width)).decode() for i in range(count)]


def _key(kind: str, *head: str, width: int = 48) -> str:
    begin, end = f"{_DASHES}BEGIN {kind}{_DASHES}", f"{_DASHES}END {kind}{_DASHES}"
    return "\n".join((begin, *head, *_body(6, width), "c2hvcnQx", end))


_SAMPLES = {
    **{name: text for _, name, text, _ in LEAKS if "\n" in text and len(text) < 6_000},
    "key": _key("RSA " + _KEY),
    "key with headings": _key("RSA " + _KEY, "Proc-Type: 4,ENCRYPTED", "DEK-Info: AES-128-CBC,01"),
    "key with short lines": _key(_KEY, width=30),
    "pgp key": _key(f"PGP {_KEY} BLOCK", "Version: 1", ""),
    "netrc": "machine example.org\nlogin me\naccount mine\npassword hunter2xyz9",
    "aws far": f"AKIA{'QX7LM2PW9ZZT4RVB'}\nnote\nmore\nand more\n{aws_secret()}",
    "bearer": "Authorization: Bearer\nqx7-lm2.pw9zz8d7f6g5",
    "basic": "Authorization: Basic\n" + base64.b64encode(b"me:hunter2xyz9").decode(),
}


def _apart(line: str) -> list[Record]:
    for sign in ("=", ": "):
        if sign in line[:60]:
            name, _, value = line.partition(sign)
            return [("", name.strip()), ("", value.strip())]
    return [("", line)]


_ROWS: dict[str, Callable[[int, str], list[Record]]] = {
    "text": lambda at, line: [("", line)],
    "number and text": lambda at, line: [("", str(at)), ("", line)],
    "number in the text": lambda at, line: [("", f"{at:4}  {line}")],
    "text and number": lambda at, line: [("", line), ("", str(at))],
    "title": lambda at, line: [(line, "")],
    "name and value": lambda at, line: _apart(line),
    "quoted": lambda at, line: [("", f"> {line}")],
    "halves": lambda at, line: [("", line[: len(line) // 2]), ("", line[len(line) // 2 :])],
}
#: Lines of a key that say nothing of it.
_HARMLESS = ("-----END", "Proc-Type", "ENCRYPTED", "DEK-Info", "AES-128", "Version", "Later")


def _shown(records: list[Record], beside: Any = (), **selection: str) -> tuple[list[Record], str]:
    elements = tuple(
        ElementRec(index=at, role="AXStaticText", title=title, value=value)
        for at, (title, value) in enumerate(records)
    )
    app = AppRef(name="A", pid=1, bundle_id="a")
    snap = render.cleaned(Snapshot(app=app, elements=elements, beside=beside, **selection))
    return [(rec.title, rec.value) for rec in snap.elements], snap.selected_text


def _flat(rows: "list[list[Record]]") -> list[Record]:
    return list(itertools.chain.from_iterable(rows))


def _texts(row: list[Record]) -> tuple[str, ...]:
    return tuple(itertools.chain.from_iterable(row))


def _hold(text: str) -> str:
    return "".join(text.split())


@pytest.mark.parametrize("layout", sorted(_ROWS))
@pytest.mark.parametrize("sample", sorted(_SAMPLES))
def test_a_view_shows_nothing_that_a_whole_read_withholds(sample: str, layout: str):
    says = importlib.import_module("kiro_crew.computer_use.rows_beside").says_something
    types = importlib.import_module("kiro_crew.computer_use.types")
    draw = random.Random(f"{sample}|{layout}")
    for _ in range(12):
        blank = draw.choice([None, None, "", "   ", "\u200b"])
        body: list[list[Record]] = []
        for at, line in enumerate(_SAMPLES[sample].split("\n"), start=1):
            body.append(_ROWS[layout](at, line))
            if blank is not None and draw.random() < 0.4:
                body.append([("", blank)])
        begins, ends = sorted((draw.randrange(len(body)), draw.randrange(1, len(body) + 1)))
        begins, ends = draw.choice([(0, len(body)), (0, ends), (begins, len(body)), (begins, ends)])
        rows = [
            *([] if begins else [[("", "Note.")]] * draw.randrange(3)),
            *body[begins:ends],
            *([] if ends < len(body) else [[("", "Later.")]] * draw.randrange(4)),
        ]
        before = [("", "Items"), *_flat(body[:begins])]
        after = [*_flat(body[ends:]), ("", "The open item")]
        first = draw.randrange(max(len(rows), 1))
        stop = min(len(rows), first + draw.choice([1, 1, 2, 3, 5]))
        last = next((_texts(row) for row in rows[-3:][::-1] if says(_texts(row))), None)
        if last is None or stop - first == len(rows):
            continue
        view = rows[first:stop]
        above = _texts(rows[first - 1]) if first else ()
        below = _texts(rows[stop]) if stop < len(rows) else ()
        known = (not first or says(above), stop == len(rows) or says(below))
        starts = itertools.accumulate((len(row) for row in view), initial=len(before))
        around = types.RowsBeside(
            tuple(starts),
            above if known[0] else None,
            below if known[1] else None,
            unread_above=first > known[0],
            unread_below=stop + known[1] < len(rows),
            last=last,
        )
        whole, _ = _shown([*before, *_flat(rows), *after])
        listed = [*before, *_flat(view), *after]
        seen, _ = _shown(listed, (around,))
        skipped = len(_flat(rows[:first]))
        kept = [
            *whole[: len(before)],
            *whole[len(before) + skipped :][: len(_flat(view))],
            *whole[len(whole) - len(after) :],
        ]
        leaked = [
            text
            for given, right, got in zip(listed, kept, seen)
            for text, one, two in zip(given, right, got)
            if one != text == two and len(_hold(text)) > 6
        ]
        assert [text for text in leaked if not any(sign in text for sign in _HARMLESS)] == []
        # Nor is a selection shown that the whole read withholds, wherever it was made.
        everything = [*before, *_flat(rows), *after]
        hidden = [
            text
            for row, left in zip(everything, whole)
            for text, one in zip(row, left)
            if text != one and len(text) > 12 and not any(sign in text for sign in _HARMLESS)
        ]
        if hidden:
            text = draw.choice(hidden)
            at = draw.randrange(len(text) - 10)
            for source in ("", text):
                picked = {"selected_text": text[at : at + 10], "selected_from": source}
                _, right = _shown(everything, **picked)
                _, got = _shown(listed, (around,), **picked)
                assert got == right or got != text[at : at + 10]


def test_the_open_item_beside_an_ordinary_list_is_shown():
    types = importlib.import_module("kiro_crew.computer_use.types")
    item = "The open item, with a sum: " + "0a1b2c3d" * 8
    names = ("TestTheListKeepsEveryRowInView", "sha256 " + "0a1b2c3d" * 8)
    records = [("", "Items"), *(("", name) for name in names), ("", item)]
    around = types.RowsBeside(
        (1, 2, 3), ("Above",), ("Below",), unread_above=True, unread_below=True, last=("Last",)
    )
    assert _shown(records, (around,))[0] == records

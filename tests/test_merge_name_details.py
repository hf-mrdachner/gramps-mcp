# gramps-mcp - AI-Powered Genealogy Research & Management
# Copyright (C) 2025 cabout.me
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published
# by the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.

"""
Tests for keeping all name data of the loser when merging persons (issue #99).

The loser's alternate names and the details of its primary name must be in the
winner after the merge, and the dry run must report them.
"""

import json
import sqlite3
from copy import deepcopy
from typing import Any, Optional

import pytest

from gramps_mcp.merge.operations import merge_persons, split_person

from .test_merge_tools import _SCHEMA, _insert_person, _name, _person

_MARRIED = {"_class": "NameType", "value": 3, "string": ""}
_DATE = {"_class": "Date", "modifier": 0, "dateval": [0, 0, 1850, False], "text": ""}
_OTHER_DATE = {**_DATE, "dateval": [0, 0, 1860, False]}
_EMPTY_DATE = {**_DATE, "dateval": [0, 0, 0, False]}
_NO_ORIGIN = {"_class": "NameOriginType", "value": 1, "string": ""}
_PATRONYMIC = {"_class": "NameOriginType", "value": 4, "string": ""}


def _surname(surname: str, **parts: Any) -> dict:
    """Return a Surname object with the given extra parts."""
    return {"_class": "Surname", "surname": surname, **parts}


def _meyer(**parts: Any) -> dict:
    """Return the name "Hans Meyer" with some properties overridden."""
    return {**_name("Hans", "Meyer"), **parts}


def _make_db(
    winner_name: dict,
    loser_name: dict,
    winner_alternates: Optional[list] = None,
    loser_alternates: Optional[list] = None,
) -> sqlite3.Connection:
    """
    Create a DB with a winner and a loser that have the given names.

    Args:
        winner_name: Primary name of the winner.
        loser_name: Primary name of the loser.
        winner_alternates: Alternate names of the winner, may be null.
        loser_alternates: Alternate names of the loser, may be null.

    Returns:
        Connection to the in-memory database.
    """
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(_SCHEMA)
    for handle, gramps_id, name, alternates in (
        ("h_w", "I_W", winner_name, winner_alternates),
        ("h_l", "I_L", loser_name, loser_alternates),
    ):
        person = _person(handle, gramps_id, "", "", 1, [])
        person["primary_name"] = name
        person["alternate_names"] = alternates
        _insert_person(conn, "Hans", "Meyer", 1, person)
    conn.commit()
    return conn


def _winner(conn: sqlite3.Connection) -> dict:
    """Return the stored JSON of the winner."""
    row = conn.execute("SELECT json_data FROM person WHERE handle='h_w'").fetchone()
    return json.loads(row["json_data"])


def _merge(conn: sqlite3.Connection, backup_file: Optional[str] = None) -> list:
    """Run dry run and real merge, check that they agree, return the changes."""
    preview = merge_persons(conn, "h_w", "h_l", dry_run=True)
    changes = merge_persons(conn, "h_w", "h_l", dry_run=False, backup_file=backup_file)
    assert preview == changes
    return changes


@pytest.mark.parametrize("winner_alternates", [None, [], [_name("Johann", "Meyer")]])
def test_alternate_names_of_loser_are_added(winner_alternates):
    """The loser's alternate names are appended unchanged, with their type."""
    names = [
        _name("Hans", "Schulz") | {"type": _MARRIED, "citation_list": ["h_ci"]},
        _name("Hannes", "Meyer"),
    ]
    conn = _make_db(_meyer(), _meyer(), winner_alternates, names)

    assert _merge(conn) == ["+2 alternate_names"]
    assert _winner(conn)["alternate_names"] == (winner_alternates or []) + names
    refs = conn.execute(
        "SELECT ref_handle FROM reference WHERE obj_handle='h_w'"
    ).fetchall()
    assert [r["ref_handle"] for r in refs] == ["h_ci"]


def test_covered_alternate_names_are_not_added():
    """Names the winner has as primary or alternate name are left out."""
    stored = _name("Hans", "Schulz") | {"citation_list": ["c1", "c2"]}
    loser_names = [_meyer(), _name("Hans", "Schulz") | {"citation_list": ["c1"]}]
    conn = _make_db(_meyer(), _meyer(), [stored], loser_names)

    assert _merge(conn) == []
    assert _winner(conn)["alternate_names"] == [stored]


def test_different_primary_name_is_added_before_alternate_names():
    """Both the loser's primary name and its alternate names are kept."""
    other = _name("Hans", "Schulz")
    conn = _make_db(_name("Hans", "Mueller"), _meyer(), [], [other])

    assert _merge(conn) == ["added alternate name", "+1 alternate_names"]
    assert _winner(conn)["alternate_names"] == [_meyer(), other]


@pytest.mark.parametrize(
    "field,value",
    [
        ("suffix", "jun."),
        ("call", "Hans"),
        ("nick", "Hansi"),
        ("famnick", "Schmied"),
        ("title", "Dr."),
        ("group_as", "Maier"),
        ("date", _DATE),
    ],
)
@pytest.mark.parametrize("empty", ["missing", "null", "default"])
def test_detail_of_equal_name_is_taken_over(field, value, empty):
    """A detail that only the loser's name has is added to the winner's name."""
    winner_name = _meyer()
    winner_name.pop(field, None)
    if empty == "null":
        winner_name[field] = None
    elif empty == "default":
        winner_name[field] = _EMPTY_DATE if field == "date" else ""
    conn = _make_db(winner_name, _meyer(**{field: value}))

    assert _merge(conn) == [f"primary_name: {field} taken over"]
    winner = _winner(conn)
    assert winner["primary_name"] == {**winner_name, field: value}
    assert not winner["alternate_names"]


def test_citations_notes_and_privacy_of_equal_name_are_combined():
    """Lists are united without duplicates, and a private name stays private."""
    conn = _make_db(
        _meyer(citation_list=["c1"], note_list=None),
        _meyer(citation_list=["c1", "c2"], note_list=["n1"], private=True),
    )

    assert _merge(conn) == ["primary_name: +1 citation_list; +1 note_list; now private"]
    name = _winner(conn)["primary_name"]
    assert name["citation_list"] == ["c1", "c2"]
    assert name["note_list"] == ["n1"]
    assert name["private"] is True


@pytest.mark.parametrize(
    "winner_parts,loser_parts,different",
    [
        ({"suffix": "sen."}, {"suffix": "jun."}, "suffix"),
        ({"date": _DATE}, {"date": _OTHER_DATE}, "date"),
        (
            {"title": "Dr.", "call": "Hans"},
            {"title": "Prof.", "call": "H."},
            "title, call",
        ),
        (
            {"surname_list": [_surname("Meyer", prefix="von")]},
            {"surname_list": [_surname("Meyer", prefix="zu")]},
            "surname_list",
        ),
        ({}, {"surname_list": [_surname("Meyer"), _surname("Schulz")]}, "surname_list"),
        (
            {"surname_list": [_surname("Meyer"), _surname("Vogt")]},
            {"surname_list": [_surname("Meyer"), _surname("Schulz")]},
            "surname_list",
        ),
        (
            {"surname_list": [_surname("Meyer", primary=True), _surname("Vogt")]},
            {"surname_list": [_surname("Meyer"), _surname("Vogt", primary=True)]},
            "surname_list",
        ),
    ],
    ids=["suffix", "date", "two", "prefix", "more_surnames", "second", "main"],
)
def test_conflicting_name_becomes_alternate_name(winner_parts, loser_parts, different):
    """If a detail conflicts, both names are kept whole and nothing is mixed."""
    winner_name = _meyer(**winner_parts)
    loser_name = _meyer(**loser_parts, nick="Hansi", citation_list=["c1"])
    conn = _make_db(winner_name, loser_name)

    assert _merge(conn) == [f"added alternate name, different {different}"]
    winner = _winner(conn)
    assert winner["primary_name"] == winner_name
    assert winner["alternate_names"] == [loser_name]


def test_surname_parts_are_taken_over():
    """Prefix, connector and origin are combined; the default origin is empty."""
    parts = {"prefix": "von", "connector": "y", "origintype": _PATRONYMIC}
    conn = _make_db(
        _meyer(surname_list=[_surname("Meyer", prefix="", origintype=_NO_ORIGIN)]),
        _meyer(surname_list=[_surname("Meyer", primary=True, **parts)]),
    )

    assert _merge(conn) == ["primary_name: surname_list taken over"]
    assert _winner(conn)["primary_name"]["surname_list"] == [_surname("Meyer", **parts)]


@pytest.mark.parametrize(
    "winner_parts,loser_parts",
    [
        (
            {"suffix": "jun.", "title": "Dr.", "date": _DATE, "citation_list": ["c1"]},
            {},
        ),
        ({}, {"type": _MARRIED}),
        ({}, {"date": _EMPTY_DATE, "famnick": "", "private": False}),
        ({"date": _DATE}, {"date": {**_DATE, "sortval": 2396759, "format": None}}),
        ({}, {"first_name": " HANS", "surname_list": [_surname("MEYER")]}),
        (
            {},
            {"surname_list": [_surname("Meyer", primary=True, origintype=_NO_ORIGIN)]},
        ),
    ],
    ids=[
        "winner_has_more",
        "type",
        "defaults",
        "sortval",
        "upper_case",
        "surname_defaults",
    ],
)
def test_equal_name_without_new_data_changes_nothing(winner_parts, loser_parts):
    """Nothing is reported or changed if the loser's name adds nothing."""
    winner_name = _meyer(**winner_parts)
    conn = _make_db(winner_name, _meyer(**loser_parts), [])

    assert _merge(conn) == []
    winner = _winner(conn)
    assert winner["primary_name"] == winner_name
    assert winner["alternate_names"] == []


@pytest.mark.parametrize("winner_suffix", ["", "sen."], ids=["combined", "conflict"])
def test_merge_after_split_adds_names_once(tmp_path, winner_suffix):
    """Merging again after a split finds everything already stored."""
    loser_name = _meyer(suffix="jun.", citation_list=["c1"])
    conn = _make_db(
        _meyer(suffix=winner_suffix), loser_name, [], [_name("Hans", "Schulz")]
    )
    backup = str(tmp_path / "backups.json")

    assert len(_merge(conn, backup)) == 2
    after_first = deepcopy(_winner(conn))
    split_person(conn, "I_W", backup)
    row = conn.execute("SELECT json_data FROM person WHERE handle='h_l'").fetchone()
    assert json.loads(row["json_data"])["primary_name"] == loser_name

    assert _merge(conn) == []
    second = _winner(conn)
    assert second["primary_name"] == after_first["primary_name"]
    assert second["alternate_names"] == after_first["alternate_names"]


@pytest.mark.parametrize(
    "parts",
    [{}, {"first_name": None}, {"surname_list": [_surname(None)]}],
    ids=["missing", "null", "null_surname"],
)
def test_winner_without_first_name_or_surname(parts):
    """The real merge accepts every winner's name that the dry run accepts."""
    winner_name = _meyer()
    del winner_name["first_name"]
    winner_name.update(parts)
    conn = _make_db(winner_name, _meyer())

    assert _merge(conn) == ["added alternate name"]
    assert _winner(conn)["primary_name"] == winner_name
    row = conn.execute(
        "SELECT given_name, surname FROM person WHERE handle='h_w'"
    ).fetchone()
    surname = winner_name["surname_list"][0]["surname"] or ""
    assert tuple(row) == ("", surname)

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
Tests for not adding an alternate name the winner already has (issue #83).

Only a name that is stored completely in the winner may be skipped. A name that
differs in any part, or that carries data the stored entry lacks, must be kept.
"""

import json
import sqlite3
from copy import deepcopy
from typing import Any, Optional

import pytest

from gramps_mcp.merge.operations import merge_persons, split_person

from .test_merge_tools import _SCHEMA, _insert_person, _name, _person

_ADDED = "added alternate name"
_MARRIED = {"_class": "NameType", "value": 3, "string": ""}
_DATE = {"_class": "Date", "modifier": 0, "dateval": [0, 0, 1850, False], "text": ""}
_EMPTY_DATE = {"_class": "Date", "modifier": 0, "dateval": [0, 0, 0, False], "text": ""}


def _surname(surname: str, **parts: Any) -> dict:
    """Return a Surname object with the given extra parts."""
    return {"_class": "Surname", "surname": surname, **parts}


def _meyer(**parts: Any) -> dict:
    """Return the name "Hans Meyer" with some properties overridden."""
    return {**_name("Hans", "Meyer"), **parts}


def _make_db(loser_name: dict, alternate_names: Optional[list]) -> sqlite3.Connection:
    """
    Create a DB with the winner "Hans Mueller" and a loser.

    Args:
        loser_name: Primary name of the loser.
        alternate_names: Alternate names the winner has before the merge.

    Returns:
        Connection to the in-memory database.
    """
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(_SCHEMA)
    winner = _person("h_w", "I_W", "Hans", "Mueller", 1, [])
    winner["alternate_names"] = alternate_names
    loser = _person("h_l", "I_L", "Hans", "Meyer", 1, [])
    loser["primary_name"] = loser_name
    _insert_person(conn, "Hans", "Mueller", 1, winner)
    _insert_person(conn, "Hans", "Meyer", 1, loser)
    conn.commit()
    return conn


def _alternate_names(conn: sqlite3.Connection) -> list:
    """Return the winner's stored alternate names."""
    row = conn.execute("SELECT json_data FROM person WHERE handle='h_w'").fetchone()
    return json.loads(row["json_data"])["alternate_names"]


def _merge(conn: sqlite3.Connection, backup_file: Optional[str] = None) -> list:
    """Run dry run and real merge, check that they agree, return the changes."""
    preview = merge_persons(conn, "h_w", "h_l", dry_run=True)
    changes = merge_persons(conn, "h_w", "h_l", dry_run=False, backup_file=backup_file)
    assert preview == changes
    return changes


@pytest.mark.parametrize(
    "loser_name",
    [
        _meyer(),
        _meyer(type=_MARRIED),
        _meyer(citation_list=["h_ci"], note_list=["h_no"], date=_DATE),
    ],
    ids=["plain", "other_type", "with_details"],
)
def test_merge_after_split_adds_name_once(tmp_path, loser_name):
    """The reproduction from the issue: merge, split, merge again."""
    conn = _make_db(loser_name, [])
    backup = str(tmp_path / "backups.json")

    assert _merge(conn, backup) == [_ADDED]
    after_first = _alternate_names(conn)
    assert len(after_first) == 1
    split_person(conn, "I_W", backup)

    assert _merge(conn) == []
    assert _alternate_names(conn) == after_first


@pytest.mark.parametrize(
    "existing,loser_name",
    [
        (_meyer(), _meyer()),
        (_meyer(type=_MARRIED), _meyer()),
        (_meyer(type=None), _meyer()),
        (
            _meyer(citation_list=["c1", "c2"], note_list=["n1"], date=_DATE),
            _meyer(citation_list=["c2"]),
        ),
        (_meyer(date=_EMPTY_DATE, famnick="", private=False), _meyer(date=None)),
        (_meyer(citation_list=None, note_list=None), _meyer()),
        (_meyer(), _meyer(citation_list=None, note_list=None)),
    ],
    ids=[
        "identical",
        "other_type",
        "null_type",
        "more_details",
        "explicit_defaults",
        "winner_null_lists",
        "loser_null_lists",
    ],
)
def test_name_from_before_the_merge_is_not_added(existing, loser_name):
    """A name the winner had all along is not added, and stays unchanged."""
    other = _name("Johann", "Meyer")
    conn = _make_db(loser_name, [other, existing])

    assert _merge(conn) == []
    assert _alternate_names(conn) == [other, existing]


@pytest.mark.parametrize(
    "parts",
    [
        {"first_name": "Johann"},
        {"suffix": "jun."},
        {"title": "Dr."},
        {"call": "Hans"},
        {"nick": "Hansi"},
        {"famnick": "Schmied"},
        {"group_as": "Maier"},
        {"private": True},
        {"surname_list": None},
        {"surname_list": [_surname("Maier")]},
        {"surname_list": [_surname("Meyer", prefix="von")]},
        {"surname_list": [_surname("Meyer", connector="y")]},
        {"surname_list": [_surname("Meyer"), _surname("Schulz")]},
    ],
    ids=lambda parts: "-".join(parts),
)
@pytest.mark.parametrize("extra_on", ["winner", "loser"])
def test_different_name_is_kept(parts, extra_on):
    """A name that differs in any part is added next to the existing one."""
    existing, loser_name = _meyer(), _meyer(**parts)
    if extra_on == "winner":
        existing, loser_name = loser_name, existing
    expected = [deepcopy(existing), loser_name]
    conn = _make_db(loser_name, [existing])

    assert _merge(conn) == [_ADDED]
    assert _alternate_names(conn) == expected


@pytest.mark.parametrize(
    "details",
    [{"citation_list": ["h_ci"]}, {"note_list": ["h_no"]}, {"date": _DATE}],
    ids=lambda details: "-".join(details),
)
def test_name_with_new_details_is_kept(details):
    """Citations, notes or a date that the existing entry lacks are not lost."""
    conn = _make_db(_meyer(**details), [_meyer()])

    assert _merge(conn) == [_ADDED]
    assert _alternate_names(conn) == [_meyer(), _meyer(**details)]


def test_conflicting_dates_are_both_kept():
    """Two dates for the same name cannot be combined, so both entries stay."""
    other_date = {**_DATE, "dateval": [0, 0, 1860, False]}
    conn = _make_db(_meyer(date=other_date), [_meyer(date=_DATE)])

    assert _merge(conn) == [_ADDED]
    assert [n["date"] for n in _alternate_names(conn)] == [_DATE, other_date]

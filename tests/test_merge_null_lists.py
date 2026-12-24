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
Tests for merging persons whose list fields are stored as null (issue #82).

A null list must behave exactly like an empty one, both in the merged persons
and in the events and families that the merge reads.
"""

import json
import sqlite3
from typing import Any, Optional

import pytest

from gramps_mcp.merge.operations import load_backups, merge_persons, split_person
from gramps_mcp.tools.merge_persons import merge_persons_tool

from .conftest import _reset_client_singletons
from .conftest_sqlite import write_fixture_db
from .test_merge_tools import (
    _SCHEMA,
    _cref,
    _eref,
    _event,
    _insert_event,
    _insert_person,
    _name,
    _person,
)

# Every list field of a person that a merge combines, with one sample entry
PERSON_FIELDS = {
    "event_ref_list": _eref("h_ev_x"),
    "citation_list": "h_ci_x",
    "note_list": "h_no_x",
    "media_list": {"_class": "MediaRef", "ref": "h_me_x"},
    "attribute_list": {"_class": "Attribute", "value": "x"},
    "address_list": {"_class": "Address", "city": "x"},
    "urls": {"_class": "Url", "path": "https://example.org/x"},
    "lds_ord_list": {"_class": "LdsOrd", "temple": "x"},
    "person_ref_list": {"_class": "PersonRef", "ref": "h_pe_x"},
    "tag_list": "h_ta_x",
    "family_list": "h_fa_x",
    "parent_family_list": "h_fa_x",
}


def _make_db(
    winner: dict,
    loser: dict,
    events: Optional[list] = None,
    family: Optional[dict] = None,
) -> sqlite3.Connection:
    """
    Create a DB with the duplicate persons h_w and h_l.

    Args:
        winner: Properties to override in the winner.
        loser: Properties to override in the loser.
        events: Event objects to store.
        family: Properties to override in family h_fa; no family if None.

    Returns:
        Connection to the in-memory database.
    """
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(_SCHEMA)
    for handle, gramps_id, override in (("h_w", "I_W", winner), ("h_l", "I_L", loser)):
        person = _person(handle, gramps_id, "Hans", "Mueller", 1, [])
        _insert_person(conn, "Hans", "Mueller", 1, {**person, **override})
    for event in events or []:
        _insert_event(conn, event)
    if family is not None:
        data = {
            "_class": "Family",
            "handle": "h_fa",
            "father_handle": None,
            "mother_handle": None,
            "child_ref_list": [],
            "event_ref_list": [],
            **family,
        }
        conn.execute(
            "INSERT INTO family (handle, gramps_id, json_data) VALUES (?,?,?)",
            ("h_fa", "F1", json.dumps(data)),
        )
    conn.commit()
    return conn


def _load(conn: sqlite3.Connection, table: str, handle: str) -> dict:
    """Return the stored JSON of one object."""
    row = conn.execute(
        f"SELECT json_data FROM {table} WHERE handle=?", (handle,)
    ).fetchone()
    return json.loads(row["json_data"])


def _merge(conn: sqlite3.Connection, **kwargs: Any) -> list:
    """Run dry run and real merge, check that they agree, return the changes."""
    before = list(conn.iterdump())
    preview = merge_persons(conn, "h_w", "h_l", dry_run=True)
    assert list(conn.iterdump()) == before
    changes = merge_persons(conn, "h_w", "h_l", dry_run=False, **kwargs)
    assert preview == changes
    assert conn.execute("SELECT 1 FROM person WHERE handle='h_l'").fetchone() is None
    return changes


@pytest.mark.parametrize("field", PERSON_FIELDS)
class TestNullPersonField:
    """Each merged list field of the winner and the loser may be null."""

    def test_loser_null(self, field):
        """The winner keeps its entries and nothing is reported."""
        item = PERSON_FIELDS[field]
        conn = _make_db({field: [item]}, {field: None})

        assert _merge(conn) == []
        assert _load(conn, "person", "h_w")[field] == [item]

    def test_winner_null(self, field):
        """The loser's entries are added to the winner."""
        item = PERSON_FIELDS[field]
        conn = _make_db({field: None}, {field: [item]})

        assert _merge(conn) == [f"+1 {field}"]
        assert _load(conn, "person", "h_w")[field] == [item]

    def test_both_null(self, field):
        """Two null fields leave nothing to merge."""
        conn = _make_db({field: None}, {field: None})

        assert _merge(conn) == []
        assert not _load(conn, "person", "h_w")[field]


class TestNullNames:
    """Lists inside and around the names may be null."""

    def test_winner_alternate_names_null(self):
        """A differing loser name is still kept as alternate name."""
        conn = _make_db(
            {"alternate_names": None}, {"primary_name": _name("Hans", "Bauer")}
        )

        assert _merge(conn) == ["added alternate name"]
        names = _load(conn, "person", "h_w")["alternate_names"]
        assert [n["surname_list"][0]["surname"] for n in names] == ["Bauer"]

    def test_loser_alternate_names_null(self):
        """The loser's alternate_names do not disturb the merge."""
        conn = _make_db({}, {"alternate_names": None})

        assert _merge(conn) == []

    @pytest.mark.parametrize("side", ["winner", "loser"])
    def test_surname_list_null(self, side):
        """A name without surnames differs from one with a surname."""
        name = {"primary_name": {**_name("Hans", ""), "surname_list": None}}
        conn = _make_db(
            name if side == "winner" else {}, name if side == "loser" else {}
        )

        assert _merge(conn) == ["added alternate name"]


class TestNullEventLists:
    """Lists of the events that are compared and deduplicated may be null."""

    @staticmethod
    def _db(winner_event: dict, loser_event: dict) -> sqlite3.Connection:
        """Create persons that each have their own birth in 1830."""
        return _make_db(
            {"event_ref_list": [_eref("h_ev_w")], "birth_ref_index": 0},
            {"event_ref_list": [_eref("h_ev_l")], "birth_ref_index": 0},
            events=[
                {**_event("h_ev_w", "E1", 12, 1830), **winner_event},
                {**_event("h_ev_l", "E2", 12, 1830), **loser_event},
            ],
        )

    @pytest.mark.parametrize(
        "winner,loser,expected",
        [(None, ["c"], ["c"]), (["c"], None, ["c"]), (None, None, None)],
        ids=["winner", "loser", "both"],
    )
    def test_citation_list_null(self, winner, loser, expected):
        """Citations of the duplicate event are combined."""
        conn = self._db({"citation_list": winner}, {"citation_list": loser})

        added = ": +1 citation_list" if winner is None and loser else ""
        assert _merge(conn) == [
            "dedupliziert 1 Event(s): ?",
            f"event E2 merged into E1{added}",
        ]
        assert _load(conn, "event", "h_ev_w")["citation_list"] == expected

    @pytest.mark.parametrize("side", ["winner", "loser"])
    def test_dateval_null(self, side):
        """An event without date values is no duplicate of a dated one."""
        undated = {"date": {"_class": "Date", "dateval": None}}
        conn = self._db(
            undated if side == "winner" else {}, undated if side == "loser" else {}
        )

        assert _merge(conn) == ["+1 event_ref_list"]

    def test_loser_birth_index_without_event_refs(self):
        """A birth index pointing into a null list is not adopted."""
        conn = _make_db({}, {"event_ref_list": None, "birth_ref_index": 0})

        assert _merge(conn) == []
        assert _load(conn, "person", "h_w")["birth_ref_index"] == -1


class TestNullFamilyLists:
    """Lists of the families that the merge rewrites may be null."""

    def test_child_ref_list_null(self):
        """The loser is still replaced as a parent."""
        conn = _make_db(
            {},
            {"family_list": ["h_fa"]},
            family={"father_handle": "h_l", "child_ref_list": None},
        )

        _merge(conn)
        assert _load(conn, "family", "h_fa")["father_handle"] == "h_w"

    @pytest.mark.parametrize("field", ["citation_list", "note_list"])
    @pytest.mark.parametrize(
        "winner,loser,expected",
        [(None, ["x"], ["x"]), (["x"], None, ["x"]), (None, None, None)],
        ids=["winner", "loser", "both"],
    )
    def test_child_ref_nested_list_null(self, field, winner, loser, expected):
        """Lists of two child references to the merged person are combined."""
        refs = [{**_cref("h_w"), field: winner}, {**_cref("h_l"), field: loser}]
        parents = {"parent_family_list": ["h_fa"]}
        conn = _make_db(parents, parents, family={"child_ref_list": refs})

        _merge(conn)
        merged = _load(conn, "family", "h_fa")["child_ref_list"]
        assert [(r["ref"], r[field]) for r in merged] == [("h_w", expected)]

    def test_event_ref_list_null(self):
        """A family that only mentions the deleted event elsewhere is kept."""
        # Reason: families are found by a text search for the event handle, so
        # one can match without having any event reference.
        family = {"event_ref_list": None, "note_list": ["h_ev_l_note"]}
        conn = _make_db(
            {"event_ref_list": [_eref("h_ev_w")]},
            {"event_ref_list": [_eref("h_ev_l")]},
            events=[
                _event("h_ev_w", "E1", 1, 1855),
                _event("h_ev_l", "E2", 1, 1855),
            ],
            family=family,
        )
        before = _load(conn, "family", "h_fa")

        _merge(conn)
        assert _load(conn, "family", "h_fa") == before


def test_backup_and_split_keep_null_lists(tmp_path):
    """The backup holds the loser unchanged, and split_person restores it."""
    nulls = dict.fromkeys([*PERSON_FIELDS, "alternate_names"])
    conn = _make_db(nulls, nulls)
    loser = _load(conn, "person", "h_l")
    backup = str(tmp_path / "backups.json")

    assert _merge(conn, backup_file=backup) == []
    assert load_backups(backup)[0]["loser_json"] == loser
    split_person(conn, "I_W", backup)
    assert _load(conn, "person", "h_l") == loser


@pytest.mark.parametrize("dry_run", [True, False], ids=["dry_run", "real"])
async def test_tool_merges_null_lists(tmp_path, monkeypatch, dry_run):
    """The reproduction from the issue works through the MCP tool."""
    path = tmp_path / "sqlite.db"
    write_fixture_db(path)
    conn = sqlite3.connect(path)
    conn.execute(
        "UPDATE person SET json_data=json_set(json_data, '$.urls', NULL) "
        "WHERE gramps_id='I0003'"
    )
    conn.commit()
    conn.close()
    _reset_client_singletons()
    monkeypatch.setenv("GRAMPS_DB_PATH", str(path))
    try:
        result = await merge_persons_tool(
            {"winner_id": "I0002", "loser_id": "I0003", "dry_run": dry_run}
        )
    finally:
        _reset_client_singletons()

    expected = "Would merge (dry run)" if dry_run else "Merged"
    assert result[0].text.startswith(f"{expected}: I0002 <-- I0003")

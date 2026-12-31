"""
Integration tests for the families that merge_persons changes.

A family has to follow to the winner even if the loser does not list it, and
the number of duplicate events must not change how often a table is read.
"""

import json
import re
import sqlite3
from collections import Counter
from typing import List, Optional

import pytest
from gramps_schema import SCHEMA as _SCHEMA
from gramps_schema import column_mismatches

from gramps_mcp.merge.operations import merge_persons, split_person

from .test_merge_tools import _cref, _eref, _event, _insert_event, _insert_person
from .test_merge_tools import _person as _person_json

LISTS = {
    "father": "family_list",
    "mother": "family_list",
    "child": "parent_family_list",
}


def _load(conn: sqlite3.Connection, table: str, handle: str) -> dict:
    """Return the JSON of an object."""
    row = conn.execute(f"SELECT json_data FROM {table} WHERE handle=?", (handle,))
    return json.loads(row.fetchone()["json_data"])


def _add_family(conn: sqlite3.Connection, handle: str, **fields) -> None:
    """Store a family without reference rows, like the MCP tools."""
    family = {
        "_class": "Family",
        "handle": handle,
        "gramps_id": handle.upper(),
        "father_handle": None,
        "mother_handle": None,
        "child_ref_list": [],
        "event_ref_list": [],
        "change": 0,
        "private": False,
        **fields,
    }
    conn.execute(
        "INSERT INTO family (handle, gramps_id, json_data, father_handle, "
        "mother_handle, change, private) VALUES (?, ?, ?, ?, ?, 0, 0)",
        (
            handle,
            handle.upper(),
            json.dumps(family),
            family["father_handle"],
            family["mother_handle"],
        ),
    )
    conn.commit()


def _make_db(
    winner: Optional[dict] = None, loser: Optional[dict] = None, events: int = 0
) -> sqlite3.Connection:
    """
    Create persons h_w and h_l.

    Args:
        winner: Fields of h_w that differ from the default.
        loser: Fields of h_l that differ from the default.
        events: Number of events both persons have as separate records.

    Returns:
        Open in-memory connection.
    """
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(_SCHEMA)
    for name, fields in (("w", winner), ("l", loser)):
        refs = []
        for number in range(events):
            handle = f"e_{name}{number}"
            _insert_event(conn, _event(handle, handle.upper(), 12, 1850 + number))
            refs.append(_eref(handle))
        person = _person_json(
            f"h_{name}", f"I_{name.upper()}", "Hans", "Meyer", 1, refs
        )
        _insert_person(conn, "Hans", "Meyer", 1, {**person, **(fields or {})})
    conn.commit()
    return conn


def _merge(conn: sqlite3.Connection, backup: Optional[str] = None) -> List[str]:
    """Merge h_l into h_w; the dry run must report the same and write nothing."""
    before = list(conn.iterdump())
    preview = merge_persons(conn, "h_w", "h_l", dry_run=True)
    assert list(conn.iterdump()) == before
    changes = merge_persons(conn, "h_w", "h_l", dry_run=False, backup_file=backup)
    assert changes == preview
    return changes


def _member(role: str, handle: str) -> dict:
    """Return the fields of a family in which a person has the given role."""
    if role == "child":
        return {"child_ref_list": [_cref(handle)]}
    return {f"{role}_handle": handle}


class TestUnlistedFamilies:
    """Families that name the loser but are missing from the loser's lists."""

    @pytest.mark.parametrize("stored", [[], None], ids=["empty", "null"])
    @pytest.mark.parametrize("role", LISTS)
    def test_family_follows_to_the_winner(self, role, stored):
        """The family, the winner's list and the reference rows are complete."""
        lists = {"family_list": stored, "parent_family_list": stored}
        conn = _make_db(winner=lists, loser=lists)
        _add_family(conn, "f1", **_member(role, "h_l"))

        changes = _merge(conn)

        field = LISTS[role]
        assert changes == [
            f"family F1: {role} I_L replaced by I_W, was missing in {field} of I_L; "
            f"+1 {field}"
        ]
        family, winner = _load(conn, "family", "f1"), _load(conn, "person", "h_w")
        assert {key: family[key] for key in _member(role, "")} == _member(role, "h_w")
        assert winner[field] == ["f1"]
        assert not winner[({*LISTS.values()} - {field}).pop()]
        assert column_mismatches(conn, "family") == []
        assert {tuple(row) for row in conn.execute("SELECT * FROM reference")} == {
            ("f1", "Family", "h_w", "Person"),
            ("h_w", "Person", "f1", "Family"),
        }

    def test_winner_already_in_the_family(self):
        """The child references are combined, and the list gets no second entry."""
        conn = _make_db(winner={"parent_family_list": ["f1"]})
        children = [_cref("h_w", note_list=["n1"]), _cref("h_l", note_list=["n2"])]
        _add_family(conn, "f1", child_ref_list=children)

        assert _merge(conn) == [
            "family F1: child I_L replaced by I_W, "
            "was missing in parent_family_list of I_L"
        ]
        assert _load(conn, "family", "f1")["child_ref_list"] == [
            _cref("h_w", note_list=["n1", "n2"])
        ]
        assert _load(conn, "person", "h_w")["parent_family_list"] == ["f1"]

    def test_family_in_the_wrong_list(self):
        """A father who lists the family only as a child gets the right entry."""
        conn = _make_db(loser={"parent_family_list": ["f1"]})
        _add_family(conn, "f1", father_handle="h_l")
        assert any("+1 family_list" in change for change in _merge(conn))
        assert _load(conn, "person", "h_w")["family_list"] == ["f1"]

    def test_existing_rows_are_not_duplicated(self):
        """Rows Gramps wrote for the loser move to the winner."""
        conn = _make_db()
        _add_family(conn, "f1", mother_handle="h_l")
        conn.execute("INSERT INTO reference VALUES ('f1', 'Family', 'h_l', 'Person')")
        conn.commit()
        _merge(conn)
        rows = conn.execute("SELECT ref_handle FROM reference WHERE obj_handle='f1'")
        assert [row["ref_handle"] for row in rows] == ["h_w"]

    def test_split_after_the_merge(self, tmp_path):
        """The loser comes back as stored; the family stays with the winner."""
        conn = _make_db()
        _add_family(conn, "f1", father_handle="h_l")
        before = _load(conn, "person", "h_l")
        backup = str(tmp_path / "merge_backups.json")
        _merge(conn, backup)
        split_person(conn, "I_W", backup)
        assert _load(conn, "person", "h_l") == before
        assert _load(conn, "family", "f1")["father_handle"] == "h_w"


class TestOtherFamilies:
    """Families that need no repair are treated as before."""

    def test_listed_family_is_not_reported(self):
        """The usual case reports only the new entry of the winner's list."""
        conn = _make_db(loser={"family_list": ["f1"]})
        _add_family(conn, "f1", father_handle="h_l")
        assert _merge(conn) == ["+1 family_list"]
        assert _load(conn, "family", "f1")["father_handle"] == "h_w"

    def test_mention_elsewhere_is_no_membership(self):
        """A family with the handle in another field does not change."""
        conn = _make_db()
        _add_family(conn, "f1", father_handle="h_x", note_list=["h_l"])
        before = _load(conn, "family", "f1")
        assert _merge(conn) == []
        assert _load(conn, "family", "f1") == before

    def test_person_and_events_in_one_family(self):
        """Both kinds of references are replaced in the same family."""
        conn = _make_db(loser={"family_list": ["f1"]}, events=2)
        _add_family(
            conn,
            "f1",
            father_handle="h_l",
            event_ref_list=[_eref("e_l1", 8), _eref("e_l0", 8)],
        )
        changes = _merge(conn)
        family = _load(conn, "family", "f1")
        assert family["father_handle"] == "h_w"
        assert family["event_ref_list"] == [_eref("e_w1", 8), _eref("e_w0", 8)]
        assert [change for change in changes if change.startswith("family")] == [
            "family F1: event E_L0 replaced by E_W0",
            "family F1: event E_L1 replaced by E_W1",
        ]

    def test_families_are_reported_in_the_order_of_the_events(self):
        """The order of the report does not depend on the order in the table."""
        conn = _make_db(events=2)
        _add_family(conn, "f1", event_ref_list=[_eref("e_l1", 8)])
        _add_family(conn, "f2", event_ref_list=[_eref("e_l0", 8)])
        changes = _merge(conn)
        assert [change for change in changes if change.startswith("family")] == [
            "family F2: event E_L0 replaced by E_W0",
            "family F1: event E_L1 replaced by E_W1",
        ]


def _count_scans(events: int, dry_run: bool) -> Counter:
    """
    Count how often a merge reads whole tables.

    Args:
        events: Number of duplicate events.
        dry_run: Whether to run the merge without writing.

    Returns:
        Table -> number of SELECT statements that are not for a single handle.
    """
    conn = _make_db(events=events)
    _add_family(conn, "f1", event_ref_list=[_eref(f"e_l{i}") for i in range(events)])
    statements: List[str] = []
    conn.set_trace_callback(statements.append)
    merge_persons(conn, "h_w", "h_l", dry_run=dry_run)
    conn.set_trace_callback(None)
    left = conn.execute("SELECT COUNT(*) FROM event").fetchone()[0]
    assert left == events * (2 if dry_run else 1)
    scans: Counter = Counter()
    for text in statements:
        match = re.match(
            r"SELECT .* FROM (person|family|note)\b(?! WHERE handle=)", text
        )
        if match:
            scans[match[1]] += 1
    return scans


@pytest.mark.parametrize("dry_run", [True, False], ids=["dry_run", "merge"])
def test_scans_do_not_depend_on_the_number_of_events(dry_run):
    """Each table is read once for all duplicate events."""
    scans = _count_scans(1, dry_run)
    assert scans["family"] == 1
    assert scans["person"] and scans["note"]
    assert _count_scans(5, dry_run) == scans

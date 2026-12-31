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
Tests for the reference table after split_person (issue #79).

Gramps finds backlinks through the reference table. The restored person needs
its outgoing rows again, and the winner must keep only the rows its own JSON
justifies.
"""

import json
import sqlite3
from typing import Set, Tuple

import pytest

from gramps_mcp.merge.operations import merge_persons, split_person

from .test_merge_tools import _SCHEMA, _eref, _insert_person, _person

Rows = Set[Tuple[str, str]]


def _linked(name: str, **fields) -> dict:
    """Return an embedded object with its own note and citation."""
    return {"note_list": [f"n_{name}"], "citation_list": [f"c_{name}"], **fields}


def _loser_with_all_references() -> dict:
    """Return a loser with a reference in every place Gramps allows one."""
    loser = _person("h_l", "I_L", "Hans", "Meyer", 1, [])
    loser["primary_name"].update(_linked("name"))
    loser["alternate_names"] = [{**loser["primary_name"], **_linked("alt")}]
    loser["event_ref_list"] = [
        _linked("eref", ref="e1", attribute_list=[_linked("eref_attr")])
    ]
    loser["media_list"] = [
        _linked("mref", ref="m1", attribute_list=[_linked("mref_attr")])
    ]
    loser["person_ref_list"] = [_linked("pref", ref="h_friend")]
    loser["address_list"] = [_linked("addr")]
    loser["attribute_list"] = [_linked("attr")]
    loser["lds_ord_list"] = [
        _linked("lds", place="p1", famc="f_lds"),
        _linked("lds", place="", famc=None),
    ]
    loser["family_list"] = ["f_own"]
    loser["parent_family_list"] = ["f_parents"]
    loser["note_list"] = ["n1"]
    loser["citation_list"] = ["c1"]
    loser["tag_list"] = ["t1"]
    return loser


ALL_REFERENCES: Rows = {
    ("Event", "e1"),
    ("Media", "m1"),
    ("Person", "h_friend"),
    ("Place", "p1"),
    ("Family", "f_lds"),
    ("Family", "f_own"),
    ("Family", "f_parents"),
    ("Note", "n1"),
    ("Citation", "c1"),
    ("Tag", "t1"),
} | {
    (ref_class, prefix + name)
    for ref_class, prefix in (("Note", "n_"), ("Citation", "c_"))
    for name in ("name alt eref eref_attr mref mref_attr pref addr attr lds".split())
}


def _add_rows(conn: sqlite3.Connection, handle: str, rows: Rows) -> None:
    """Insert outgoing reference rows of a person."""
    conn.executemany(
        "INSERT INTO reference VALUES (?, 'Person', ?, ?)",
        [(handle, ref, ref_class) for ref_class, ref in sorted(rows)],
    )


def _make_db(winner: dict, loser: dict, winner_rows: Rows, loser_rows: Rows):
    """Create an in-memory database with both persons and their rows."""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(_SCHEMA)
    for person, rows in ((winner, winner_rows), (loser, loser_rows)):
        name = person["primary_name"]
        surname = name["surname_list"][0]["surname"]
        _insert_person(conn, name["first_name"], surname, 1, person)
        _add_rows(conn, person["handle"], rows)
    conn.commit()
    return conn


def _winner(**fields) -> dict:
    """Return the synthetic winner with the given fields replaced."""
    return {**_person("h_w", "I_W", "Hans", "Mueller", 1, []), **fields}


def _loser(**fields) -> dict:
    """Return a synthetic loser with the given fields replaced."""
    return {**_person("h_l", "I_L", "Hans", "Mueller", 1, []), **fields}


def _rows(conn: sqlite3.Connection, handle: str) -> Rows:
    """Return the outgoing rows of a person and check there are no duplicates."""
    rows = [
        tuple(row)
        for row in conn.execute(
            "SELECT obj_class, ref_class, ref_handle FROM reference "
            "WHERE obj_handle=?",
            (handle,),
        )
    ]
    assert len(rows) == len(set(rows))
    assert {row[0] for row in rows} <= {"Person"}
    return {row[1:] for row in rows}


def _edit_winner(conn: sqlite3.Connection, **fields) -> None:
    """Change the winner's JSON only, like the MCP tools do."""
    row = conn.execute("SELECT json_data FROM person WHERE handle='h_w'").fetchone()
    person = {**json.loads(row["json_data"]), **fields}
    conn.execute(
        "UPDATE person SET json_data=? WHERE handle='h_w'", (json.dumps(person),)
    )
    conn.commit()


@pytest.fixture
def backup(tmp_path) -> str:
    """Path of the merge backup file."""
    return str(tmp_path / "merge_backups.json")


def _merge(conn: sqlite3.Connection, backup: str, loser: str = "h_l") -> None:
    """Merge a loser into h_w for real."""
    merge_persons(conn, "h_w", loser, dry_run=False, backup_file=backup)


class TestRestoredPerson:
    """The restored person has the rows its JSON asks for."""

    def test_all_references_are_back(self, backup):
        """Direct and nested references are restored; the winner keeps its own."""
        conn = _make_db(_winner(), _loser_with_all_references(), set(), ALL_REFERENCES)
        _merge(conn, backup)
        assert _rows(conn, "h_l") == set()

        split_person(conn, "I_W", backup)

        assert _rows(conn, "h_l") == ALL_REFERENCES
        # The merge drops nothing, so the winner got every reference of the loser.
        assert _rows(conn, "h_w") == ALL_REFERENCES

    def test_repeated_handle_gives_one_row(self, backup):
        """A note used in two places is one row, as in Gramps."""
        loser = _loser(note_list=["n1", "n1"], attribute_list=[{"note_list": ["n1"]}])
        conn = _make_db(_winner(), loser, set(), {("Note", "n1")})
        _merge(conn, backup)

        split_person(conn, "I_W", backup)

        assert _rows(conn, "h_l") == {("Note", "n1")}

    def test_null_and_missing_lists(self, backup):
        """Lists stored as null or not at all count as empty."""
        loser = _loser(
            note_list=None,
            media_list=None,
            alternate_names=None,
            tag_list=["t1"],
            event_ref_list=[{**_eref("e1"), "note_list": None, "attribute_list": None}],
        )
        del loser["address_list"]
        loser["primary_name"]["citation_list"] = None
        rows = {("Tag", "t1"), ("Event", "e1")}
        conn = _make_db(_winner(), loser, set(), rows)
        _merge(conn, backup)

        split_person(conn, "I_W", backup)

        assert _rows(conn, "h_l") == rows

    def test_record_of_previous_version(self, tmp_path):
        """A record without any information about rows is enough."""
        record = {
            "timestamp": 1700000000,
            "winner_id": "I_W",
            "loser_id": "I_L",
            "winner_handle": "h_w",
            "loser_handle": "h_l",
            "loser_json": _loser(note_list=["n1"]),
        }
        path = tmp_path / "merge_backups.json"
        path.write_text(json.dumps([record]), encoding="utf-8")
        # State after the merge: the loser's row was moved to the winner
        conn = _make_db(_winner(note_list=["n1"]), _loser(), {("Note", "n1")}, set())
        conn.execute("DELETE FROM person WHERE handle='h_l'")
        conn.commit()

        split_person(conn, "I_W", str(path))

        assert _rows(conn, "h_l") == {("Note", "n1")}
        assert _rows(conn, "h_w") == {("Note", "n1")}


class TestWinner:
    """The winner keeps exactly the rows its current JSON justifies."""

    def test_moved_rows_without_justification_are_removed(self, backup):
        """A row of the loser that no JSON asks for does not stay on the winner."""
        loser = _loser(note_list=["n1"])
        loser["primary_name"]["note_list"] = ["n_name"]
        conn = _make_db(
            _winner(citation_list=["c_w"]),
            loser,
            {("Citation", "c_w")},
            {("Note", "n1"), ("Note", "n_name"), ("Note", "n_stale")},
        )
        expected = {("Citation", "c_w"), ("Note", "n1"), ("Note", "n_name")}
        _merge(conn, backup)
        # Reason: the split rebuilds the rows, too, and would hide stale ones.
        assert _rows(conn, "h_w") == expected

        split_person(conn, "I_W", backup)

        assert _rows(conn, "h_w") == expected
        assert _rows(conn, "h_l") == {("Note", "n1"), ("Note", "n_name")}

    def test_winner_edited_between_merge_and_split(self, backup):
        """The JSON at the time of the split counts, not the merged one."""
        conn = _make_db(
            _winner(),
            _loser(note_list=["n1", "n2"]),
            set(),
            {("Note", "n1"), ("Note", "n2")},
        )
        _merge(conn, backup)
        _edit_winner(conn, note_list=["n2"], tag_list=["t_new"])

        split_person(conn, "I_W", backup)

        assert _rows(conn, "h_w") == {("Note", "n2"), ("Tag", "t_new")}
        assert _rows(conn, "h_l") == {("Note", "n1"), ("Note", "n2")}

    def test_persons_referencing_each_other(self, backup):
        """Merge deletes rows between both; the restored loser gets its own."""
        conn = _make_db(
            _winner(person_ref_list=[{"ref": "h_l"}]),
            _loser(person_ref_list=[{"ref": "h_w"}]),
            {("Person", "h_l")},
            {("Person", "h_w")},
        )
        _merge(conn, backup)

        split_person(conn, "I_W", backup)

        assert _rows(conn, "h_l") == {("Person", "h_w")}
        assert ("Person", "h_l") in _rows(conn, "h_w")

    def test_two_losers(self, backup):
        """All persons merged into the winner get their own rows."""
        conn = _make_db(_winner(), _loser(note_list=["n1"]), set(), {("Note", "n1")})
        second = {**_loser(note_list=["n1", "n2"]), "handle": "h_l2"}
        second["gramps_id"] = "I_L2"
        _insert_person(conn, "Hans", "Mueller", 1, second)
        _add_rows(conn, "h_l2", {("Note", "n1"), ("Note", "n2")})
        conn.commit()
        _merge(conn, backup)
        _merge(conn, backup, "h_l2")

        split_person(conn, "I_W", backup)

        assert _rows(conn, "h_l") == {("Note", "n1")}
        assert _rows(conn, "h_l2") == {("Note", "n1"), ("Note", "n2")}
        assert _rows(conn, "h_w") == {("Note", "n1"), ("Note", "n2")}

    def test_winner_deleted_after_the_merge(self, backup):
        """No rows are written for a winner that no longer exists."""
        conn = _make_db(_winner(), _loser(note_list=["n1"]), set(), {("Note", "n1")})
        _merge(conn, backup)
        conn.execute("DELETE FROM person WHERE handle='h_w'")
        conn.execute("DELETE FROM reference")
        conn.commit()

        split_person(conn, "I_W", backup)

        assert _rows(conn, "h_l") == {("Note", "n1")}
        assert _rows(conn, "h_w") == set()


class TestUntouched:
    """What split_person must not change."""

    def test_rows_to_the_loser_stay_on_the_winner(self, backup):
        """Family links are left to manual review, and so are their rows."""
        conn = _make_db(_winner(), _loser(), set(), set())
        conn.execute("INSERT INTO reference VALUES ('f1', 'Family', 'h_l', 'Person')")
        conn.commit()
        _merge(conn, backup)

        split_person(conn, "I_W", backup)

        rows = conn.execute("SELECT * FROM reference").fetchall()
        assert [tuple(r) for r in rows] == [("f1", "Family", "h_w", "Person")]

    def test_second_split_changes_nothing(self, backup):
        """A person that already exists is skipped, including all rows."""
        conn = _make_db(_winner(), _loser(note_list=["n1"]), set(), {("Note", "n1")})
        _merge(conn, backup)
        split_person(conn, "I_W", backup)
        conn.execute("DELETE FROM reference WHERE obj_handle='h_l'")
        _add_rows(conn, "h_w", {("Note", "n_other")})
        conn.commit()
        before = list(conn.iterdump())

        split_person(conn, "I_W", backup)

        assert list(conn.iterdump()) == before

    @pytest.mark.parametrize("failing", ["h_l", "h_w"])
    def test_failure_changes_nothing(self, backup, failing):
        """If a row cannot be written, the person is not restored either."""
        conn = _make_db(_winner(), _loser(note_list=["n1"]), set(), {("Note", "n1")})
        _merge(conn, backup)
        conn.executescript(
            "CREATE TRIGGER locked BEFORE INSERT ON reference "
            f"WHEN NEW.obj_handle='{failing}' "
            "BEGIN SELECT RAISE(ABORT, 'locked reference'); END;"
        )
        before = list(conn.iterdump())

        with pytest.raises(sqlite3.IntegrityError, match="locked reference"):
            split_person(conn, "I_W", backup)

        assert not conn.in_transaction
        assert list(conn.iterdump()) == before

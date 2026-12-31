"""
Tests that two objects of different classes with the same handle stay apart.

Gramps keeps every class in a table of its own, so a tree can contain them. Each
action has to do the same as in a tree in which all handles differ (issue #128).
"""

import asyncio
import json
import re
import sqlite3

import pytest
from gramps_schema import reference_mismatches

from gramps_mcp._gramps_reference_repair import repair_references, shared_handles
from gramps_mcp._gramps_rows import update_row
from gramps_mcp.client import GrampsAPIError
from gramps_mcp.merge.operations import merge_persons, split_person
from gramps_mcp.models.api_calls import ApiCalls
from gramps_mcp.tools import dna
from gramps_mcp.tools.delete import _delete_object_core
from gramps_mcp.tools.search_details import (
    merge_citations_tool,
    merge_events_tool,
    merge_families_tool,
    merge_places_tool,
)

from .test_reference_table import _call, _delete, _merge, _with_client, repair_main
from .test_reference_table import db as plain_db  # noqa: F401 - used as a fixture

# Handle in the fixture tree -> its table
TABLES = {
    "i1": "person",
    "f1": "family",
    "e1": "event",
    "c1": "citation",
    "s1": "source",
    "m1": "media",
    "p2": "place",
    "n1": "note",
    "r1": "repository",
    "t1": "tag",
}
# Every class with three others; all combinations would take long
_HANDLES = list(TABLES)
PAIRS = [
    (handle, _HANDLES[(i + step) % len(_HANDLES)])
    for i, handle in enumerate(_HANDLES)
    for step in (1, 3, 9)
]


@pytest.fixture(name="db")
def _db(plain_db):  # noqa: F811
    """Return the tree of test_reference_table.py, in which all handles differ."""
    return plain_db


def _rename(conn, old, new):
    """Give the only object with the handle old the handle of another object."""
    for table in [*TABLES.values(), "reference"]:
        for column in conn.execute(f"PRAGMA table_info({table})").fetchall():
            name = column[1]
            conn.execute(f"UPDATE {table} SET {name}=? WHERE {name}=?", (new, old))
            if name == "json_data":
                for text in ('"{}"', '/handle/{}"'):
                    conn.execute(
                        f"UPDATE {table} SET json_data=replace(json_data, ?, ?)",
                        (text.format(old), text.format(new)),
                    )
    conn.commit()


def _content(conn):
    """Return all objects and reference rows, without the times of change."""
    content = {
        (table, row["handle"]): {**json.loads(row["json_data"]), "change": 0}
        for table in TABLES.values()
        for row in conn.execute(f"SELECT handle, json_data FROM {table}")
    }
    rows = [tuple(row) for row in conn.execute("SELECT * FROM reference")]
    return content, sorted(rows)


def _check_like_with_different_handles(db, action, other, shared):
    """Run an action with and without a shared handle and compare the trees."""
    conn = db._conn
    original = sqlite3.connect(":memory:")
    conn.backup(original)
    action(db)
    _rename(conn, other, shared)
    expected = _content(conn)

    original.backup(conn)
    original.close()
    _rename(conn, other, shared)
    assert reference_mismatches(conn) == []
    action(db)
    assert _content(conn) == expected
    assert reference_mismatches(conn) == []


@pytest.mark.parametrize("handle, other", PAIRS)
class TestWriteAndDelete:
    """The other object, and what refers to it, stays as it is."""

    def test_write(self, db, handle, other):
        """Writing an object keeps the rows of the other one."""

        def write(database):
            table = TABLES[handle]
            obj = database._conn.execute(
                f"SELECT json_data FROM {table} WHERE handle=?", (handle,)
            ).fetchone()
            data = {**json.loads(obj[0]), "gramps_id": "NEW", "tag_list": []}
            with database._conn:
                update_row(database._conn, table, handle, data)

        if handle == "t1":
            pytest.skip("no tool writes tags")
        _check_like_with_different_handles(db, write, other, handle)

    def test_delete(self, db, handle, other):
        """GrampsSqliteDB.delete() removes the rows of one object only."""

        def delete(database):
            database.delete(TABLES[handle], handle)

        _check_like_with_different_handles(db, delete, other, handle)

    def test_delete_tool(self, db, handle, other):
        """The tool unlinks only the deleted object from others."""
        _check_like_with_different_handles(
            db, _delete(TABLES[handle], handle), other, handle
        )


def test_delete_cascades_to_an_event_with_the_handle_of_a_family(db):
    """An event is still an orphan if persons list a family with its handle."""
    db.put("event", {"handle": "e9", "gramps_id": "E9", "type": "Marriage"})
    db.put("family", {"handle": "f2", "event_ref_list": [{"ref": "e9"}]})
    _check_like_with_different_handles(db, _delete("family", "f2"), "e9", "f1")


def test_preview_names_both_objects_with_the_same_handle(db):
    """The dry run lists every object that is unlinked, not just the first."""
    for table, handle in (("event", "e1"), ("family", "f1")):
        db.put(table, {"handle": handle, "note_list": ["n1"]})
    _rename(db._conn, "e1", "f1")
    answer = asyncio.run(_delete_object_core("note", "n1", confirmed=False, db=db))
    entries = json.loads(answer)["would_unlink"]
    unlinked = {e["obj_type"] for e in entries if e["handle"] == "f1"}
    assert unlinked == {"event", "family"}


def _merge_persons(winner, loser):
    """Return an action that merges two persons."""
    return lambda db: merge_persons(db._conn, winner, loser, dry_run=False)


# Handles of the merged objects -> action
MERGES = {
    ("p2", "p3"): _merge(merge_places_tool, "P2", "P3"),
    ("e1", "e2"): _merge(merge_events_tool, "E1", "E2"),
    ("c2", "c1"): _merge(merge_citations_tool, "C2", "C1"),
    ("f1", "f2"): _merge(merge_families_tool, "F1", "F2"),
    ("i4", "i1"): _merge_persons("i4", "i1"),
}


@pytest.mark.parametrize("other", TABLES)
@pytest.mark.parametrize("merged", MERGES, ids="-".join)
@pytest.mark.parametrize("position", [0, 1], ids=["winner", "loser"])
def test_merge(db, merged, position, other):
    """References to and rows of the other object do not follow to the winner."""
    if other[0] == merged[0][0]:
        pytest.skip("same class")
    _check_like_with_different_handles(db, MERGES[merged], other, merged[position])


@pytest.mark.parametrize("other", ["f1", "n1", "c1", "m1"])
def test_merge_of_persons_with_duplicate_events(db, other):
    """A duplicate event is deleted although its handle is used elsewhere."""
    fields = {"type": "Birth", "date": {"dateval": [1, 2, 1900, False]}}
    for number, person in ((8, "i4"), (9, "i5")):
        db.put("event", {"handle": f"e{number}", "gramps_id": f"E{number}", **fields})
        db.put("person", {"handle": person, "event_ref_list": [{"ref": f"e{number}"}]})
    action = _merge_persons("i4", "i5")
    _check_like_with_different_handles(db, action, "e9", other)
    assert not db._conn.execute("SELECT 1 FROM event WHERE gramps_id='E9'").fetchone()


def test_note_with_the_handle_of_the_merged_person(db):
    """Its link to a duplicate event is seen, so the event is kept."""
    fields = {"type": "Birth", "date": {"dateval": [1, 2, 1900, False]}}
    for handle, person in (("e8", "i4"), ("e9", "i5")):
        db.put("event", {"handle": handle, "gramps_id": handle.upper(), **fields})
        db.put("person", {"handle": person, "event_ref_list": [{"ref": handle}]})
    tag = db.get("note", "n1")["text"]["tags"][0]
    text = {"string": "x", "tags": [{**tag, "value": "gramps://Event/handle/e9"}]}
    db.put("note", {"handle": "n3", "gramps_id": "N3", "text": text})
    _check_like_with_different_handles(db, _merge_persons("i4", "i5"), "n3", "i5")
    assert db.get("event", "e9")


def test_split(db, tmp_path):
    """Restoring a person keeps the rows of a family with the same handle."""

    def merge_and_split(database):
        backup = str(tmp_path / f"{len(list(tmp_path.iterdir()))}.jsonl")
        merge_persons(database._conn, "i4", "i1", dry_run=False, backup_file=backup)
        split_person(database._conn, "I4", backup)

    _check_like_with_different_handles(db, merge_and_split, "f1", "i1")


def test_dna_note_with_the_handle_of_a_person(db):
    """The note is changed in place, because nothing else refers to it."""
    ids = {"person_id": "I1", "match_person_id": "I4"}
    _with_client(dna.add_dna_match_tool, "dna", **ids, shared_cm=20.0)(db)
    note = db.get("person", "i1")["person_ref_list"][-1]["note_list"][0]
    _rename(db._conn, note, "i2")
    _with_client(dna.update_dna_match_tool, "dna", **ids, shared_cm=30.0)(db)
    assert db.get("person", "i1")["person_ref_list"][-1]["note_list"] == ["i2"]
    assert reference_mismatches(db._conn) == []


def test_reference_rows_are_found_through_the_index(db):
    """No write reads the whole table, except to drop duplicates in a merge."""
    statements = []
    db._conn.set_trace_callback(statements.append)
    MERGES["i4", "i1"](db)
    MERGES["e1", "e2"](db)
    _delete("family", "f1")(db)
    db._conn.set_trace_callback(None)
    pattern = re.compile(r"(DELETE FROM|UPDATE|SELECT .* FROM) reference\b")
    checked = [s for s in map(str.strip, statements) if pattern.match(s)]
    checked = [s for s in checked if "MIN(rowid)" not in s]
    assert {s.split()[0] for s in checked} == {"DELETE", "UPDATE"}
    for statement in checked:
        for row in db._conn.execute(f"EXPLAIN QUERY PLAN {statement}"):
            assert "SCAN" not in row[3], statement


@pytest.mark.parametrize("table", ["family", "tag"])
def test_update_does_not_create_an_object_with_a_used_handle(db, table):
    """The handle of an event given to the tool for families is an error."""
    before = list(db._conn.iterdump())
    with pytest.raises(GrampsAPIError, match="handle 'e1' belongs to an? event"):
        db.put(table, {"handle": "e1", "name": "x"})
    with pytest.raises(GrampsAPIError, match="belongs to an? event"):
        _call(ApiCalls.PUT_FAMILY, handle="e1", father_handle="i4")(db)
    assert list(db._conn.iterdump()) == before


class TestRepair:
    """One run of the script is enough, and a second one finds nothing."""

    def _run(self, conn, tmp_path, monkeypatch, capsys, *options):
        """Run the script on a copy; return its output and the content after it."""
        path = tmp_path / "sqlite.db"
        copy = sqlite3.connect(path)
        conn.backup(copy)
        copy.close()
        monkeypatch.setattr("sys.argv", ["repair", str(path), *options])
        repair_main()
        copy = sqlite3.connect(path)
        copy.row_factory = sqlite3.Row
        copy.backup(conn)
        copy.close()
        return capsys.readouterr().out

    @pytest.mark.parametrize("handle, other", PAIRS)
    def test_correct_rows_stay(self, db, handle, other):
        """Both objects are right, so there is nothing to do."""
        _rename(db._conn, other, handle)
        before = list(db._conn.iterdump())
        assert repair_references(db._conn, dry_run=False)[1] == 0
        assert list(db._conn.iterdump()) == before

    @pytest.mark.parametrize("lost", ["Family", "Event", "%"])
    def test_lost_rows(self, db, tmp_path, monkeypatch, capsys, lost):
        """The rows of both objects are there after one run."""
        conn = db._conn
        _rename(conn, "e1", "f1")
        expected = _content(conn)
        conn.execute(
            "DELETE FROM reference WHERE obj_handle='f1' AND obj_class LIKE ?", (lost,)
        )
        conn.commit()
        fixed = 2 if lost == "%" else 1

        output = self._run(conn, tmp_path, monkeypatch, capsys, "--dry-run")
        assert f"would fix {fixed}\n" in output.split("references")[1]
        assert _content(conn) != expected
        output = self._run(conn, tmp_path, monkeypatch, capsys)
        assert f"fixed {fixed}\n" in output.split("references")[1]
        assert _content(conn) == expected
        output = self._run(conn, tmp_path, monkeypatch, capsys)
        assert "Fixed 0 object(s)" in output

    def test_wrong_rows(self, db):
        """Rows of another class or of a vanished object are still removed."""
        conn = db._conn
        _rename(conn, "e1", "f1")
        expected = _content(conn)
        unknown = [("gone", "New", "n1", "Note")]
        conn.executemany(
            "INSERT INTO reference VALUES (?, ?, ?, ?)",
            [
                ("f1", "Person", "n1", "Note"),
                ("f1", "New", "n1", "Note"),
                ("f1", None, "n1", "Note"),
                ("i1", "family", "n1", "Note"),
                ("gone", "Event", "n1", "Note"),
                *unknown,
            ],
        )
        # Person rows of f1, rows of f1 and i1 without a known class, and gone
        assert repair_references(conn, dry_run=True)[1] == 4
        assert repair_references(conn, dry_run=False)[1] == 4
        assert repair_references(conn, dry_run=False)[1] == 0
        content, rows = _content(conn)
        assert (content, rows) == (expected[0], sorted(expected[1] + unknown))

    def test_warning(self, db, tmp_path, monkeypatch, capsys):
        """Shared handles are listed with tables and IDs, and nothing else."""
        db._conn.execute("UPDATE tag SET name='T'")
        db._conn.commit()
        output = self._run(db._conn, tmp_path, monkeypatch, capsys)
        assert "more than one table" not in output
        _rename(db._conn, "e1", "f1")
        _rename(db._conn, "t1", "f1")
        assert shared_handles(db._conn) == ["f1: family F1, event E1, tag T"]
        before = _content(db._conn)
        for options in (["--dry-run"], []):
            output = self._run(db._conn, tmp_path, monkeypatch, capsys, *options)
            assert "f1: family F1, event E1, tag T\n" in output
            assert "Gramps Desktop" in output.split("more than one table")[1]
        assert _content(db._conn) == before

"""
Tests that merging and deleting keep the columns of the other records correct.

Gramps reads some columns instead of the JSON: the place tree starts at the
places whose enclosed_by is empty, and reports sort families by their parents.
"""

import asyncio
import json
import sqlite3

import pytest
from gramps_schema import SCHEMA, column_mismatches

from gramps_mcp._gramps_sqlite import GrampsSqliteDB
from gramps_mcp.merge.operations import merge_persons
from gramps_mcp.sqlite_client import GrampsSqliteClient
from gramps_mcp.tools.delete import _delete_object_core
from gramps_mcp.tools.search_details import merge_places_tool

OLD = 1000
TABLES = (
    "person",
    "family",
    "event",
    "place",
    "source",
    "citation",
    "note",
    "media",
    "repository",
)


@pytest.fixture
def db():
    """Return a writable database in which records of all types are linked."""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    database = GrampsSqliteDB(conn=conn, db_path=":memory:")

    def put(table, handle, **fields):
        database.put(table, {"handle": handle, "private": False, **fields})

    put("repository", "r1", name="Archive")
    put("note", "n1")
    put("media", "m1", path="a.jpg", desc="Scan", note_list=["n1"])
    put("source", "s1", title="Book", author="Writer", reporef_list=[{"ref": "r1"}])
    put("citation", "c1", source_handle="s1", page="7", note_list=["n1"])
    put("place", "p1", title="Country")
    put("place", "p2", title="Town", code="T", placeref_list=[{"ref": "p1"}])
    put("place", "p3", title="Farm", placeref_list=[{"ref": "p2"}])
    events = (("e1", "Birth", "p2"), ("e2", "Death", "p2"), ("e3", "Baptism", ""))
    for handle, kind, place in events:
        put(
            "event",
            handle,
            place=place,
            citation_list=["c1"],
            description=f"Text {handle}",
            type=kind,
        )
    for handle, gender, refs in (
        ("i1", 1, ["e3", "e1", "e2"]),
        ("i2", 0, []),
        ("i3", 1, []),
        ("i4", 1, []),
    ):
        put(
            "person",
            handle,
            gender=gender,
            primary_name={
                "first_name": handle.upper(),
                "surname_list": [{"surname": "Example"}],
            },
            event_ref_list=[{"ref": ref} for ref in refs],
            media_list=[{"ref": "m1"}],
            citation_list=["c1"],
        )
    put(
        "family",
        "f1",
        father_handle="i1",
        mother_handle="i2",
        child_ref_list=[{"ref": "i3"}],
    )
    put("family", "f2", father_handle="i3", mother_handle=None)
    for table in TABLES:
        conn.execute(
            f"UPDATE {table} SET change=?, "
            "json_data=json_set(json_data, '$.change', ?)",
            (OLD, OLD),
        )
    conn.commit()
    assert _mismatches(conn) == []
    yield database
    conn.close()


def _mismatches(conn):
    """Return the columns of all tables that differ from the JSON."""
    return [text for table in TABLES for text in column_mismatches(conn, table)]


def _value(db, table, handle, column):
    """Return one column of one row."""
    return db._conn.execute(
        f"SELECT {column} FROM {table} WHERE handle=?", (handle,)
    ).fetchone()[0]


def _json(db, table, handle):
    """Return the JSON of one row."""
    return json.loads(_value(db, table, handle, "json_data"))


def _patch(db, table, handle, path, value):
    """Set one value in the JSON only."""
    db._conn.execute(
        f"UPDATE {table} SET json_data=json_set(json_data, ?, json(?)) WHERE handle=?",
        (path, json.dumps(value), handle),
    )
    db._conn.commit()


def _delete(db, table, handle):
    """Delete an object as the tool does."""
    asyncio.run(_delete_object_core(table, handle, confirmed=True, db=db))


# ---------------------------------------------------------------------------
# merge_persons
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "loser, family, column",
    [("i1", "f1", "father_handle"), ("i2", "f1", "mother_handle")],
)
def test_merge_updates_the_parent_columns(db, loser, family, column):
    """The family names the winner in the column, too, and has a new time."""
    merge_persons(db._conn, "i4", loser, dry_run=False)

    assert _value(db, "family", family, column) == "i4"
    assert _value(db, "family", family, "change") > OLD
    assert _mismatches(db._conn) == []
    assert _value(db, "family", "f2", "change") == OLD


def test_merge_of_a_child_updates_the_time_of_the_family(db):
    """A replaced child is a change of the family as well."""
    merge_persons(db._conn, "i4", "i3", dry_run=False)

    assert _json(db, "family", "f1")["child_ref_list"][0]["ref"] == "i4"
    assert _value(db, "family", "f1", "change") > OLD
    assert _value(db, "family", "f2", "father_handle") == "i4"
    assert _mismatches(db._conn) == []


def test_merge_updates_families_of_replaced_events(db):
    """A family that only shared a duplicate event gets a new time, too."""
    db.put("event", {"handle": "e4", "type": "Baptism", "place": ""})
    db.put("person", {"handle": "i4", "event_ref_list": [{"ref": "e4"}]})
    db.put("family", {"handle": "f3", "event_ref_list": [{"ref": "e3"}]})
    db._conn.execute("UPDATE family SET change=?", (OLD,))
    _patch(db, "family", "f3", "$.change", OLD)

    merge_persons(db._conn, "i4", "i1", dry_run=False)

    assert _json(db, "family", "f3")["event_ref_list"][0]["ref"] == "e4"
    assert _value(db, "family", "f3", "change") > OLD
    assert _mismatches(db._conn) == []


@pytest.mark.parametrize("missing", ["null", "absent"])
def test_merge_keeps_ids_that_only_the_column_has(db, missing):
    """An ID missing in the JSON does not clear the one in the column."""
    for table, handle in (("person", "i4"), ("family", "f1")):
        _patch(db, table, handle, "$.gramps_id", None)
        if missing == "absent":
            db._conn.execute(
                f"UPDATE {table} SET json_data=json_remove(json_data, '$.gramps_id')"
                " WHERE handle=?",
                (handle,),
            )
    person_id = _value(db, "person", "i4", "gramps_id")
    family_id = _value(db, "family", "f1", "gramps_id")
    assert person_id and family_id

    merge_persons(db._conn, "i4", "i1", dry_run=False)

    assert _value(db, "person", "i4", "gramps_id") == person_id
    assert _value(db, "family", "f1", "gramps_id") == family_id


def test_merge_keeps_the_id_of_a_combined_event(db):
    """The winner's event keeps its ID when it takes over details."""
    db.put("event", {"handle": "e4", "type": "Baptism", "place": ""})
    db.put("person", {"handle": "i4", "event_ref_list": [{"ref": "e4"}]})
    known = _value(db, "event", "e4", "gramps_id")
    _patch(db, "event", "e4", "$.gramps_id", None)

    merge_persons(db._conn, "i4", "i1", dry_run=False)

    assert _json(db, "event", "e4")["description"] == "Text e3"
    assert _value(db, "event", "e4", "gramps_id") == known


# ---------------------------------------------------------------------------
# merge_places
# ---------------------------------------------------------------------------


def test_merge_places_moves_the_enclosed_places(db):
    """Places and events below the merged place name the winner."""
    winner = db.put("place", {"private": False, "title": "Town"})
    ids = {
        "winner_id": winner["gramps_id"],
        "loser_id": _value(db, "place", "p2", "gramps_id"),
        "dry_run": False,
    }
    client = object.__new__(GrampsSqliteClient)
    client._db, client._db_path, client._report_cache = db, ":memory:", {}
    asyncio.run(merge_places_tool.__wrapped__(client, ids))

    assert _value(db, "place", "p2", "count(*)") == 0
    assert _value(db, "place", "p3", "enclosed_by") == winner["handle"]
    assert _value(db, "event", "e1", "place") == winner["handle"]
    assert _mismatches(db._conn) == []


# ---------------------------------------------------------------------------
# delete_object
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "deleted, changed",
    [
        (("person", "i1"), {("family", "f1")}),
        (("person", "i2"), {("family", "f1")}),
        (("person", "i3"), {("family", "f1"), ("family", "f2")}),
        (("family", "f1"), {("person", "i1"), ("person", "i2"), ("person", "i3")}),
        (("event", "e1"), {("person", "i1")}),
        (("place", "p1"), {("place", "p2")}),
        (("place", "p2"), {("place", "p3"), ("event", "e1"), ("event", "e2")}),
        (("source", "s1"), {("citation", "c1")}),
        (
            ("citation", "c1"),
            {("event", f"e{i}") for i in (1, 2, 3)}
            | {("person", f"i{i}") for i in (1, 2, 3, 4)},
        ),
        (("note", "n1"), {("media", "m1"), ("citation", "c1")}),
        (("media", "m1"), {("person", f"i{i}") for i in (1, 2, 3, 4)}),
        (("repository", "r1"), {("source", "s1")}),
    ],
)
def test_delete_updates_the_columns_of_all_referrers(db, deleted, changed):
    """Every record that lost a reference matches its JSON and has a new time."""
    _delete(db, *deleted)

    assert _mismatches(db._conn) == []
    newer = {
        (table, row["handle"])
        for table in TABLES
        for row in db._conn.execute(
            f"SELECT handle FROM {table} WHERE change > ?", (OLD,)
        )
    }
    assert newer == changed


def test_delete_of_a_parent_place_makes_its_child_a_top_level_place(db):
    """Gramps finds the child again, because its enclosed_by is empty."""
    _delete(db, "place", "p1")

    assert _value(db, "place", "p2", "enclosed_by") == ""
    assert _value(db, "place", "p3", "enclosed_by") == "p2"


def test_delete_of_one_of_two_parent_places_keeps_the_other(db):
    """The next parent takes the place of the deleted one."""
    refs = _json(db, "place", "p3")["placeref_list"]
    _patch(db, "place", "p3", "$.placeref_list", [*refs, {**refs[0], "ref": "p1"}])

    _delete(db, "place", "p2")

    assert _value(db, "place", "p3", "enclosed_by") == "p1"


def test_delete_of_a_parent_clears_only_that_parent(db):
    """The other parent stays in its column."""
    _delete(db, "person", "i1")

    assert _value(db, "family", "f1", "father_handle") is None
    assert _value(db, "family", "f1", "mother_handle") == "i2"


@pytest.mark.parametrize(
    "event, birth, death", [("e3", 0, 1), ("e1", -1, 1), ("e2", 1, -1)]
)
def test_delete_of_an_event_moves_birth_and_death(db, event, birth, death):
    """The indices keep pointing to the same events, or to none."""
    assert _json(db, "person", "i1")["birth_ref_index"] == 1

    _delete(db, "event", event)

    assert _value(db, "person", "i1", "birth_ref_index") == birth
    assert _value(db, "person", "i1", "death_ref_index") == death
    assert _mismatches(db._conn) == []


def test_delete_keeps_ids_that_only_the_column_has(db):
    """An ID missing in the JSON does not clear the one in the column."""
    known = _value(db, "family", "f1", "gramps_id")
    _patch(db, "family", "f1", "$.gramps_id", None)

    _delete(db, "person", "i1")

    assert _value(db, "family", "f1", "gramps_id") == known


def test_delete_accepts_a_person_without_a_name(db):
    """A null name in a record that is only unlinked does not stop the deletion."""
    _patch(db, "person", "i4", "$.primary_name", None)

    _delete(db, "citation", "c1")

    assert _json(db, "person", "i4")["citation_list"] == []
    assert _value(db, "person", "i4", "surname") == ""


# ---------------------------------------------------------------------------
# IDs in put(), and damaged lists
# ---------------------------------------------------------------------------


def test_merge_places_keeps_ids_that_only_the_column_has(db):
    """Redirected places and events do not get a new ID."""
    winner = db.put("place", {"private": False, "title": "Town"})
    records = (("place", "p3"), ("event", "e1"))
    known = [_value(db, *record, "gramps_id") for record in records]
    _patch(db, "place", "p3", "$.gramps_id", None)
    db._conn.execute(
        "UPDATE event SET json_data=json_remove(json_data, '$.gramps_id') "
        "WHERE handle='e1'"
    )
    ids = {
        "winner_id": winner["gramps_id"],
        "loser_id": _value(db, "place", "p2", "gramps_id"),
        "dry_run": False,
    }
    client = object.__new__(GrampsSqliteClient)
    client._db, client._db_path, client._report_cache = db, ":memory:", {}
    asyncio.run(merge_places_tool.__wrapped__(client, ids))

    assert [_value(db, *record, "gramps_id") for record in records] == known
    assert _value(db, "place", "p3", "enclosed_by") == winner["handle"]
    assert _mismatches(db._conn) == []


def test_put_prefers_an_explicit_id_then_the_json_then_the_column(db):
    """Only an object without any known ID gets the next free one."""
    db._conn.execute("UPDATE place SET gramps_id='P0050' WHERE handle='p1'")
    assert db.put("place", {"handle": "p1"})["gramps_id"] == "P0001"
    assert db.put("place", {"handle": "p1", "gramps_id": "X1"})["gramps_id"] == "X1"
    _patch(db, "place", "p1", "$.gramps_id", None)
    assert db.put("place", {"handle": "p1", "gramps_id": "X2"})["gramps_id"] == "X2"
    _patch(db, "place", "p1", "$.gramps_id", None)
    assert db.put("place", {"handle": "p1"})["gramps_id"] == "X2"
    _patch(db, "place", "p1", "$.gramps_id", None)
    db._conn.execute("UPDATE place SET gramps_id=NULL WHERE handle='p1'")
    assert db.put("place", {"handle": "p1"})["gramps_id"] == "P0004"


@pytest.mark.parametrize("damaged", [None, "p1"])
def test_delete_accepts_a_damaged_first_parent(db, damaged):
    """An entry that is no reference is ignored."""
    refs = _json(db, "place", "p3")["placeref_list"]
    _patch(db, "place", "p3", "$.placeref_list", [damaged, *refs])

    _delete(db, "place", "p2")

    assert _json(db, "place", "p3")["placeref_list"] == [damaged]
    assert _value(db, "place", "p3", "enclosed_by") == ""


def test_a_valid_parent_after_a_damaged_one_counts(db):
    """The place stays below the parent that can be read."""
    refs = _json(db, "place", "p3")["placeref_list"]
    _patch(db, "place", "p3", "$.placeref_list", [None, *refs])

    db.put("place", {"handle": "p3", "title": "New"})

    assert _value(db, "place", "p3", "enclosed_by") == "p2"


def test_delete_accepts_a_damaged_surname(db):
    """The same holds for the list of surnames."""
    _patch(db, "person", "i4", "$.primary_name.surname_list", [None])

    _delete(db, "citation", "c1")

    assert _value(db, "person", "i4", "surname") == ""


def test_delete_of_a_place_leaves_the_empty_string_of_gramps(db):
    """An event without a place has an empty string, not null."""
    _delete(db, "place", "p2")

    assert _json(db, "event", "e1")["place"] == ""
    assert _value(db, "event", "e1", "place") == ""

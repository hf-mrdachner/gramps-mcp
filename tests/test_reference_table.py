"""
Tests that every write keeps the reference table in line with the JSON.

Gramps reads backlinks only from this table. A missing row hides a link, and a
row of a deleted object makes the References tab fail (issue #123).
"""

import asyncio
import json
import sqlite3
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from gramps_schema import SCHEMA, reference_mismatches
from synthetic_tree import write_synthetic_tree

from gramps_mcp._gramps_reference_repair import repair_references
from gramps_mcp._gramps_sqlite import GrampsSqliteDB
from gramps_mcp.client import GrampsAPIError
from gramps_mcp.merge.operations import merge_persons, split_person
from gramps_mcp.models.api_calls import ApiCalls
from gramps_mcp.sqlite_client import GrampsSqliteClient
from gramps_mcp.tools import citation_link, dna, link_edit, note_link
from gramps_mcp.tools.delete import _delete_object_core
from gramps_mcp.tools.search_details import (
    merge_citations_tool,
    merge_events_tool,
    merge_families_tool,
    merge_places_tool,
)

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from repair_missing_fields import main as repair_main  # noqa: E402

CITED = {"citation_list": ["c1"], "note_list": ["n1"]}
ATTRIBUTE = {
    "_class": "Attribute",
    "type": {"_class": "AttributeType", "value": 0, "string": "A"},
    "value": "",
    "private": False,
    **CITED,
}


@pytest.fixture
def db():
    """Return a database in which records of all types are linked by put()."""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    conn.execute(
        """INSERT INTO tag (handle, json_data) VALUES ('t1', '{"name": "T"}')"""
    )
    conn.commit()
    database = GrampsSqliteDB(conn=conn, db_path=":memory:")

    def put(table, handle, **fields):
        database.put(table, {"handle": handle, "gramps_id": handle.upper(), **fields})

    link = {
        "_class": "StyledTextTag",
        "name": {"_class": "StyledTextTagType", "value": 8, "string": ""},
        "value": "gramps://Person/handle/i1",
        "ranges": [[0, 1]],
    }
    media = [{"ref": "m1", **CITED, "attribute_list": [ATTRIBUTE]}]
    events = [{"ref": "e1", "role": "Primary", **CITED, "attribute_list": [ATTRIBUTE]}]
    put("repository", "r1", note_list=["n1"], address_list=[{"note_list": ["n2"]}])
    put("note", "n1", tag_list=["t1"], text={"string": "x", "tags": [link]})
    put("note", "n2", text={"string": "x"})
    medium = {"_class": "SourceMediaType", "value": 1, "string": ""}
    held = [{"ref": "r1", "note_list": ["n1"], "media_type": medium}]
    put("source", "s1", reporef_list=held)
    for handle in ("c1", "c2"):
        put("citation", handle, source_handle="s1", media_list=media)
    put("media", "m1", tag_list=["t1"], attribute_list=[ATTRIBUTE])
    put("place", "p1", **CITED)
    put("place", "p2", placeref_list=[{"ref": "p1"}])
    put("place", "p3", placeref_list=[{"ref": "p2"}])
    for number, place in ((1, "p2"), (2, "p2"), (3, None), (4, "p1")):
        put("event", f"e{number}", type="Residence", place=place, media_list=media)
    for number in range(1, 7):
        name = {"first_name": "A", "surname_list": [{"surname": "B"}]}
        put("person", f"i{number}", gender=1, primary_name={**name, **CITED})
    put(
        "person",
        "i1",
        **CITED,
        tag_list=["t1"],
        event_ref_list=events,
        media_list=media,
        alternate_names=[{"_class": "Name", "first_name": "X", **CITED}],
        address_list=[CITED],
        attribute_list=[ATTRIBUTE],
        person_ref_list=[{"ref": "i2", "rel": "Friend", **CITED}],
        lds_ord_list=[{"place": "p3", "famc": "f1", **CITED}],
    )
    # Refers to n2 and c2 in one place each, so that removing one changes the rows
    other_name = {"_class": "Name", "first_name": "X", "note_list": []}
    put(
        "person",
        "i5",
        note_list=["n2"],
        alternate_names=[{**other_name, "citation_list": ["c2"]}],
    )
    children = [{"ref": "i3", **CITED}]
    put("family", "f1", father_handle="i1", mother_handle="i2", child_ref_list=children)
    put("family", "f2", father_handle="i1", mother_handle="i2", event_ref_list=events)
    yield database
    conn.close()


def _rows(db, handle):
    """Return class, target class and target of each outgoing row of an object."""
    rows = db._conn.execute(
        "SELECT obj_class, ref_class, ref_handle FROM reference WHERE obj_handle=?",
        (handle,),
    )
    return sorted(tuple(row) for row in rows)


def _client(db):
    """Return a client for a database."""
    client = object.__new__(GrampsSqliteClient)
    client._db = db
    return client


def _call(call, **arguments):
    """Return an action that makes an API call, as the tools do."""
    handle = arguments.pop("handle", None)
    return lambda db: asyncio.run(
        _client(db).make_api_call(call, params=arguments, handle=handle)
    )


def _link(tool, **arguments):
    """Return an action that runs one of the SQLite-only link tools."""
    return lambda db: asyncio.run(tool(**arguments, db=db))


def _with_client(tool, module, **arguments):
    """Return an action that runs a tool which asks for the client itself."""

    def run(db):
        with patch(f"gramps_mcp.tools.{module}.get_client", return_value=_client(db)):
            answer = asyncio.run(tool(arguments))[0].text
        assert "rror" not in answer, answer

    return run


def _merge(tool, winner, loser):
    """Return an action that merges two records."""
    ids = {"winner_id": winner, "loser_id": loser, "dry_run": False}
    return _with_client(tool, "_record_merge", **ids)


def _dna_match(db):
    """Add a DNA match, then change its data in place."""
    ids = {"person_id": "I1", "match_person_id": "I4"}
    _with_client(dna.add_dna_match_tool, "dna", **ids, shared_cm=20.0)(db)
    assert ("Person", "Person", "i4") in _rows(db, "i1")
    assert reference_mismatches(db._conn) == []
    _with_client(dna.update_dna_match_tool, "dna", **ids, shared_cm=30.0)(db)


def _shared_dna_note(db):
    """Change DNA data in a note that is also attached to another person."""
    ids = {"person_id": "I1", "match_person_id": "I4"}
    _with_client(dna.add_dna_match_tool, "dna", **ids, shared_cm=20.0)(db)
    note = db.get("person", "i1")["person_ref_list"][-1]["note_list"][0]
    db.put("person", {"handle": "i5", "note_list": [note]})
    _with_client(dna.update_dna_match_tool, "dna", **ids, shared_cm=30.0)(db)
    assert ("Person", "Note", note) not in _rows(db, "i1")


def _delete(table, handle):
    """Return an action that deletes an object with the tool."""
    return lambda db: asyncio.run(
        _delete_object_core(table, handle, confirmed=True, db=db)
    )


NAME = {"first_name": "New", "citation_list": ["c2"], "note_list": ["n2"]}
ACTIONS = {
    "put_new_person_as_child": _call(ApiCalls.POST_PEOPLE, parent_family_list=["f1"]),
    "put_partial": _call(ApiCalls.PUT_PERSON, handle="i1", gender=2),
    "put_emptied_list": _call(ApiCalls.PUT_PERSON, handle="i1", event_ref_list=[]),
    "put_parents_swapped": _call(
        ApiCalls.PUT_FAMILY, handle="f1", father_handle="i2", mother_handle="i1"
    ),
    "put_other_parents": _call(
        ApiCalls.PUT_FAMILY, handle="f1", father_handle="i4", mother_handle="i5"
    ),
    "put_other_children": _call(
        ApiCalls.PUT_FAMILY, handle="f1", child_handles=["i3", "i6"]
    ),
    "put_note_without_links": _call(
        ApiCalls.PUT_NOTE, handle="n1", text={"string": "y", "tags": []}, tag_list=[]
    ),
    "put_event_place": _call(ApiCalls.PUT_EVENT, handle="e1", place="p3"),
    "delete_family": _call(ApiCalls.DELETE_FAMILY, handle="f1"),
    "delete_person": _call(ApiCalls.DELETE_PERSON, handle="i1"),
    "delete_citation": _call(ApiCalls.DELETE_CITATION, handle="c1"),
    "add_event_to_person": _link(
        link_edit.add_event_to_person_tool, person_handle="i1", event_handle="e2"
    ),
    "remove_event_from_person": _link(
        link_edit.remove_event_from_person_tool, person_handle="i1", event_handle="e1"
    ),
    "add_event_to_family": _link(
        link_edit.add_event_to_family_tool, family_handle="f1", event_handle="e2"
    ),
    "remove_event_from_family": _link(
        link_edit.remove_event_from_family_tool, family_handle="f2", event_handle="e1"
    ),
    "add_child": _link(
        link_edit.add_child_to_family_tool, family_handle="f1", child_handle="i4"
    ),
    "remove_child": _link(
        link_edit.remove_child_from_family_tool, family_handle="f1", child_handle="i3"
    ),
    "move_media_person_to_family": _link(
        link_edit.move_attachment_tool,
        attachment_type="media",
        handle="m1",
        from_handle="i1",
        to_handle="f1",
        to_type="family",
    ),
    "move_note_person_to_person": _link(
        link_edit.move_attachment_tool,
        attachment_type="note",
        handle="n2",
        from_handle="i5",
        to_handle="i2",
    ),
    "add_alternate_name": _link(
        link_edit.add_alternate_name_to_person_tool, person_handle="i4", name=NAME
    ),
    "remove_alternate_name": _link(
        link_edit.remove_alternate_name_from_person_tool, person_handle="i5", index=0
    ),
    "add_note_to_person": _link(
        note_link.add_note_to_person_tool,
        person_handle="i1",
        text="New",
        type="Research",
    ),
    "add_note_to_family": _link(
        note_link.add_note_to_family_tool, family_handle="f1", note_handle="n2"
    ),
    "add_note_to_place": _link(
        note_link.add_note_to_place_tool, place_handle="p2", text="New", type="Research"
    ),
    "remove_note_from_person": _link(
        note_link.remove_note_from_person_tool, person_handle="i5", note_handle="n2"
    ),
    "add_citation": _link(
        citation_link.add_citation_to_event_tool,
        event_handle="e1",
        citation_handle="c2",
    ),
    "dna_match": _dna_match,
    "shared_dna_note": _shared_dna_note,
    # The tool leaves nested references in place, so their rows stay as well
    "delete_tool_person": _delete("person", "i1"),
    "delete_tool_family": _delete("family", "f2"),
    "delete_tool_citation": _delete("citation", "c1"),
    "delete_tool_note": _delete("note", "n1"),
    "delete_tool_place": _delete("place", "p2"),
    "delete_tool_tag": _delete("tag", "t1"),
    "merge_places": _merge(merge_places_tool, "P2", "P3"),
    "merge_events": _merge(merge_events_tool, "E1", "E2"),
    "merge_citations": _merge(merge_citations_tool, "C2", "C1"),
    "merge_families": _merge(merge_families_tool, "F1", "F2"),
    "merge_persons": lambda db: merge_persons(db._conn, "i4", "i1", dry_run=False),
}


@pytest.mark.parametrize("name", ACTIONS)
def test_rows_match_the_json_after_every_write(db, name):
    """No row is missing, outdated or duplicated, and nothing stays uncommitted."""
    assert reference_mismatches(db._conn) == []
    before = list(db._conn.iterdump())

    ACTIONS[name](db)

    assert list(db._conn.iterdump()) != before
    assert reference_mismatches(db._conn) == []
    assert not db._conn.in_transaction


def test_split_after_merge(db, tmp_path):
    """Merging and undoing it leaves correct rows for both persons."""
    backup = str(tmp_path / "backup.jsonl")
    merge_persons(db._conn, "i4", "i1", dry_run=False, backup_file=backup)
    split_person(db._conn, "I4", backup)
    assert db.get("person", "i1")
    assert reference_mismatches(db._conn) == []


def test_rows_as_gramps_writes_them(db):
    """Classes are spelled like in Gramps, and each target is listed once."""
    cited = [("Citation", "c1"), ("Note", "n1")]
    expected = {
        "i1": [
            *cited,
            ("Event", "e1"),
            ("Family", "f1"),
            ("Family", "f2"),
            ("Media", "m1"),
            ("Person", "i2"),
            ("Place", "p3"),
            ("Tag", "t1"),
        ],
        "f1": [*cited, ("Person", "i1"), ("Person", "i2"), ("Person", "i3")],
        "e1": [*cited, ("Media", "m1"), ("Place", "p2")],
        "c2": [*cited, ("Media", "m1"), ("Source", "s1")],
        "s1": [("Note", "n1"), ("Repository", "r1")],
        "r1": [("Note", "n1"), ("Note", "n2")],
        "m1": [*cited, ("Tag", "t1")],
        "p1": cited,
        "p2": [("Place", "p1")],
        "n1": [("Person", "i1"), ("Tag", "t1")],
    }
    classes = {
        "i": "Person",
        "f": "Family",
        "e": "Event",
        "c": "Citation",
        "s": "Source",
        "r": "Repository",
        "m": "Media",
        "p": "Place",
        "n": "Note",
    }
    for handle, targets in expected.items():
        cls = classes[handle[0]]
        assert _rows(db, handle) == sorted((cls, *target) for target in targets)


def test_delete_keeps_the_rows_of_objects_that_still_refer_to_it(db):
    """As in Gramps, only the outgoing rows go; the JSON of others is unchanged."""
    before = db.get("person", "i1")
    db.delete("family", "f1")
    assert _rows(db, "f1") == []
    assert ("Person", "Family", "f1") in _rows(db, "i1")
    assert db.get("person", "i1") == before


@pytest.mark.parametrize("action", ["put", "delete"])
def test_failed_write_changes_nothing(db, action):
    """The object and its rows are written together or not at all."""
    condition = {"put": "INSERT", "delete": "DELETE"}[action]
    db._conn.execute(
        f"CREATE TRIGGER locked BEFORE {condition} ON reference "
        "BEGIN SELECT RAISE(ABORT, 'locked'); END"
    )
    before = list(db._conn.iterdump())
    with pytest.raises(GrampsAPIError, match="locked"):
        if action == "put":
            db.put("family", {"handle": "f1", "father_handle": "i4"})
        else:
            db.delete("family", "f1")
    assert list(db._conn.iterdump()) == before


@pytest.mark.parametrize("damaged", [None, 5, "x", {"a": 1}, [None, 5, "", [], {}]])
def test_unexpected_values_do_not_stop_a_write(db, damaged):
    """Values without a handle have no rows and are stored as before."""
    fields = ("note_list", "media_list", "address_list", "lds_ord_list")
    raw = json.loads(
        db._conn.execute("SELECT json_data FROM person WHERE handle='i4'").fetchone()[0]
    )
    raw.update(dict.fromkeys(fields, damaged), primary_name=damaged)
    raw["event_ref_list"] = [{"ref": "e1", "attribute_list": damaged}]
    db._conn.execute(
        "UPDATE person SET json_data=? WHERE handle='i4'", (json.dumps(raw),)
    )
    db._conn.commit()
    link_edit._write_person(db._conn, "i4", raw)
    assert _rows(db, "i4") == [("Person", "Event", "e1")]


def test_writing_one_object_does_not_scan_the_table(db):
    """Both statements find the rows of an object through the index."""
    statements = []
    db._conn.set_trace_callback(statements.append)
    db.put("person", {"handle": "i1", "gender": 2})
    db.delete("person", "i1")
    db._conn.set_trace_callback(None)
    reads = [s for s in statements if s.startswith("DELETE FROM reference")]
    assert len(reads) == 2
    for statement in reads:
        plan = db._conn.execute(f"EXPLAIN QUERY PLAN {statement}").fetchall()
        assert ["USING INDEX reference_obj_handle" in row[3] for row in plan] == [True]


class TestRepair:
    """The repair script rebuilds the table of trees written by older versions."""

    @pytest.fixture
    def tree(self, tmp_path):
        """Return the path of a tree with missing, outdated and foreign rows."""
        path = tmp_path / "sqlite.db"
        write_synthetic_tree(path)
        with sqlite3.connect(path) as conn:
            note = conn.execute("SELECT handle FROM note").fetchone()[0]
            conn.executemany(
                "INSERT INTO reference VALUES (?, ?, ?, 'Note')",
                [("gone", "Family", note), (note, "Note", note), ("d1", "New", note)],
            )
            conn.execute("INSERT INTO place (handle, json_data) VALUES ('bad', '{')")
            conn.execute("INSERT INTO reference VALUES ('bad', 'Place', 'x', 'Note')")
        conn.close()
        return path

    def _run(self, path, monkeypatch, *options):
        """Run the script and return all rows of the table."""
        monkeypatch.setattr(sys, "argv", ["repair", str(path), *options])
        repair_main()
        conn = sqlite3.connect(path)
        rows = conn.execute("SELECT * FROM reference").fetchall()
        conn.close()
        return rows

    def test_script(self, tree, monkeypatch, capsys):
        """The dry run changes nothing; the real run repairs all it understands."""
        conn = sqlite3.connect(tree)
        before = conn.execute("SELECT * FROM reference").fetchall()
        conn.close()
        assert self._run(tree, monkeypatch, "--dry-run") == before
        preview = capsys.readouterr().out.split("references")[1].split()

        rows = self._run(tree, monkeypatch)

        done = capsys.readouterr().out.split("references")[1].split()
        assert preview[:3] == done[:3]
        assert preview[5] == done[4] != "0"
        # Rows of classes only a newer Gramps knows, and of damaged objects, stay
        kept = [row for row in rows if row[0] in ("d1", "bad")]
        assert len(kept) == 2
        assert not any(row[0] == "gone" for row in rows)
        conn = sqlite3.connect(tree)
        conn.execute("DELETE FROM place WHERE handle='bad'")
        conn.execute("DELETE FROM reference WHERE obj_handle IN ('d1', 'bad')")
        assert reference_mismatches(conn) == []
        assert repair_references(conn, dry_run=False)[1] == 0
        conn.close()

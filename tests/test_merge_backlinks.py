"""
Tests for references to the merged-away person in other records (issue #107).

Other persons refer to the loser in their person_ref_list, notes in gramps://
links. After a merge nothing may refer to the deleted person, and the winner
must not refer to themselves.
"""

import json
import sqlite3
from typing import List

import pytest

from gramps_mcp._gramps_references import person_references
from gramps_mcp.merge.operations import load_backups, merge_persons, split_person

from .test_merge_shared_references import _person_ref
from .test_merge_tools import _SCHEMA, _event, _insert_event, _insert_person, _person
from .test_split_references import _rows


def _ref(handle: str, rel: str = "", **fields) -> dict:
    """Return a PersonRef to the given person."""
    return _person_ref(rel, **{"ref": handle, **fields})


def _link(handle: str, cls: str = "Person") -> dict:
    """Return a link in the text of a note, as Gramps stores it."""
    return {
        "_class": "StyledTextTag",
        "name": {"_class": "StyledTextTagType", "value": 8, "string": ""},
        "value": f"gramps://{cls}/handle/{handle}",
        "ranges": [[0, 4]],
    }


def _add_note(conn: sqlite3.Connection, handle: str, tags) -> None:
    """Insert a note, without rows in the reference table."""
    text = {"_class": "StyledText", "string": "Text h_l", "tags": tags}
    note = {"_class": "Note", "handle": handle, "gramps_id": handle.upper()}
    conn.execute(
        "INSERT INTO note (handle, gramps_id, json_data) VALUES (?, ?, ?)",
        (handle, handle.upper(), json.dumps({**note, "text": text, "change": 0})),
    )
    conn.commit()


def _make_db(rows: bool = True, **refs: list) -> sqlite3.Connection:
    """
    Create persons h_w, h_l and h_x with the given person_ref_lists.

    Args:
        rows: Write reference rows like Gramps. The MCP tools write none.
        refs: Suffix of the handle -> person_ref_list.
    """
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(_SCHEMA)
    for name in "wlx":
        person = _person(f"h_{name}", f"I_{name.upper()}", "Hans", "Meyer", 1, [])
        person["person_ref_list"] = refs.get(name, [])
        _insert_person(conn, "Hans", "Meyer", 1, person)
        if rows:
            conn.executemany(
                "INSERT INTO reference VALUES (?, 'Person', ?, ?)",
                [(f"h_{name}", ref, cls) for cls, ref in person_references(person)],
            )
    conn.commit()
    return conn


def _load(conn: sqlite3.Connection, table: str, handle: str) -> dict:
    """Return the JSON of one object."""
    query = f"SELECT json_data FROM {table} WHERE handle=?"
    return json.loads(conn.execute(query, (handle,)).fetchone()[0])


def _refs(conn: sqlite3.Connection, handle: str) -> list:
    """Return the person_ref_list of a person."""
    return _load(conn, "person", handle)["person_ref_list"]


def _merge(conn: sqlite3.Connection, backup_file=None) -> List[str]:
    """Merge h_l into h_w and check what must hold after every merge."""
    before = list(conn.iterdump())
    preview = merge_persons(conn, "h_w", "h_l", dry_run=True)
    assert list(conn.iterdump()) == before
    changes = merge_persons(conn, "h_w", "h_l", dry_run=False, backup_file=backup_file)
    assert changes == preview
    for table in ("person", "note"):
        for row in conn.execute(f"SELECT json_data FROM {table}"):
            assert '"h_l"' not in row[0] and 'Person/handle/h_l"' not in row[0]
    rows = [tuple(row) for row in conn.execute("SELECT * FROM reference")]
    assert len(rows) == len(set(rows))
    assert not any(row[0] == "h_l" or row[2:] == ("h_l", "Person") for row in rows)
    assert _rows(conn, "h_w") == person_references(_load(conn, "person", "h_w"))
    return changes


@pytest.mark.parametrize("rows", [True, False])
class TestThirdPerson:
    """References of other persons follow to the winner."""

    def test_reference_is_moved(self, rows):
        """The reference keeps its details, position and gets a correct row."""
        other = _ref("h_other", "Uncle")
        details = {"note_list": ["n1"], "citation_list": ["c1"], "private": True}
        conn = _make_db(rows, x=[_ref("h_l", "Godfather", **details), other])
        changes = _merge(conn)

        assert _refs(conn, "h_x") == [_ref("h_w", "Godfather", **details), other]
        assert _rows(conn, "h_x") == {
            ("Person", "h_w"),
            ("Person", "h_other"),
            ("Note", "n1"),
            ("Citation", "c1"),
        }
        assert changes == ["person I_X: reference to I_L now points to I_W"]

    def test_details_are_combined(self, rows):
        """Two references with the same relationship become one."""
        conn = _make_db(
            rows,
            x=[
                _ref("h_l", "Godfather", note_list=["n2"], private=True),
                _ref("h_w", "Godfather", note_list=["n1"]),
            ],
        )
        changes = _merge(conn)

        assert _refs(conn, "h_x") == [
            _ref("h_w", "Godfather", note_list=["n1", "n2"], private=True)
        ]
        assert changes == [
            "person I_X: reference to I_L now points to I_W; "
            "person_ref_list h_w: +1 note_list; now private"
        ]

    def test_other_relationship_is_kept(self, rows):
        """Different relationships are two references to the winner."""
        conn = _make_db(rows, x=[_ref("h_w", "Godfather"), _ref("h_l", "Uncle")])
        _merge(conn)
        assert _refs(conn, "h_x") == [_ref("h_w", "Godfather"), _ref("h_w", "Uncle")]

    def test_change_time_is_updated(self, rows):
        """Only a person who changes gets a new time, in JSON and column."""
        conn = _make_db(rows, x=[_ref("h_l")])
        _merge(conn)
        change = _load(conn, "person", "h_x")["change"]
        query = "SELECT change FROM person WHERE handle='h_x'"
        assert change > 0
        assert conn.execute(query).fetchone()[0] == change

    def test_unrelated_person_is_untouched(self, rows):
        """The handle may appear in a text without being a reference."""
        conn = _make_db(rows, x=[_ref("h_w", "h_l")])
        before = _load(conn, "person", "h_x")
        assert merge_persons(conn, "h_w", "h_l", dry_run=False) == []
        assert _load(conn, "person", "h_x") == before


@pytest.mark.parametrize("rows", [True, False])
class TestMutualReferences:
    """The winner must not refer to the loser or to themselves."""

    def test_winner_refers_to_loser(self, rows):
        """The reference is removed; everything it held is reported."""
        kept = _ref("h_x", "Uncle")
        gone = _ref("h_l", "DNA", note_list=["n1"], citation_list=["c1", "c2"])
        conn = _make_db(rows, w=[gone, kept])
        changes = _merge(conn)
        assert _refs(conn, "h_w") == [kept]
        assert changes == [
            "person_ref_list: removed reference from I_W to I_L "
            "(rel: DNA; citation_list: c1, c2; note_list: n1)"
        ]

    def test_loser_refers_to_winner(self, rows, tmp_path):
        """The reference is not moved to the winner; the backup keeps it."""
        backup = str(tmp_path / "merge_backups.json")
        refs = [_ref("h_w"), _ref("h_x", "Uncle")]
        conn = _make_db(rows, l=refs)
        changes = _merge(conn, backup)
        assert _refs(conn, "h_w") == [_ref("h_x", "Uncle")]
        assert changes == [
            "person_ref_list: removed reference from I_L to I_W",
            "+1 person_ref_list",
        ]
        split_person(conn, "I_W", backup)
        assert _refs(conn, "h_l") == refs

    def test_loser_refers_to_themselves(self, rows):
        """A reference of the loser to themselves would point to nothing."""
        conn = _make_db(rows, l=[_ref("h_l", "Twin")])
        changes = _merge(conn)
        assert _refs(conn, "h_w") == []
        assert changes == [
            "person_ref_list: removed reference from I_L to I_L (rel: Twin)"
        ]

    def test_null_list(self, rows):
        """Lists stored as null are empty."""
        conn = _make_db(rows, w=None, l=None, x=[_ref("h_l")])
        _merge(conn)
        assert _refs(conn, "h_x") == [_ref("h_w")]


@pytest.mark.parametrize("year,shown", [(None, False), (1850, True)])
def test_relationship_of_living_person_is_hidden(monkeypatch, year, shown):
    """In privacy mode the free text of a removed reference is not shown."""
    monkeypatch.setenv("GRAMPS_PRIVACY_MODE", "true")
    conn = _make_db(w=[_ref("h_l", "Secret", note_list=["n1"])])
    if year:
        _insert_event(conn, _event("e1", "E1", 13, year))
        for handle in ("h_w", "h_l"):
            person = _load(conn, "person", handle)
            person["event_ref_list"] = [{"ref": "e1", "role": {"value": 1}}]
            person["death_ref_index"] = 0
            conn.execute(
                "UPDATE person SET json_data=? WHERE handle=?",
                (json.dumps(person), handle),
            )
        conn.commit()
    changes = "\n".join(merge_persons(conn, "h_w", "h_l", dry_run=True))
    assert "note_list: n1" in changes
    assert ("Secret" in changes) is shown


class TestLinksInNotes:
    """gramps:// links to the loser point to the winner."""

    @pytest.mark.parametrize("rows", [True, False])
    def test_link_is_moved(self, rows):
        """Only the link target changes, and the rows are correct."""
        conn = _make_db()
        bold = {"name": {"value": 0}, "value": None, "ranges": [[0, 1]]}
        others = [_link("h_x"), _link("h_l", "Event"), bold]
        _add_note(conn, "n1", [_link("h_l"), *others])
        if rows:
            conn.execute("INSERT INTO reference VALUES ('n1','Note','h_l','Person')")
            conn.commit()
        changes = _merge(conn)

        text = _load(conn, "note", "n1")["text"]
        assert text["tags"] == [_link("h_w"), *others]
        assert text["string"] == "Text h_l"
        assert _load(conn, "note", "n1")["change"] > 0
        found = conn.execute("SELECT * FROM reference WHERE obj_handle='n1'")
        assert sorted(tuple(row) for row in found) == [
            ("n1", "Note", "h_l", "Event"),
            ("n1", "Note", "h_w", "Person"),
            ("n1", "Note", "h_x", "Person"),
        ]
        assert changes == ["note N1: link to I_L now points to I_W"]

    @pytest.mark.parametrize("tags", [None, [], [_link("h_x")], [_link("h_l2")]])
    def test_other_notes_are_untouched(self, tags):
        """Notes without a link to the loser do not change."""
        conn = _make_db()
        _add_note(conn, "n1", tags)
        before = _load(conn, "note", "n1")
        assert _merge(conn) == []
        assert _load(conn, "note", "n1") == before


def test_failed_merge_changes_nothing():
    """Other persons and notes are written in the transaction of the merge."""
    conn = _make_db(x=[_ref("h_l")])
    _add_note(conn, "n1", [_link("h_l")])
    conn.executescript(
        "CREATE TRIGGER locked BEFORE DELETE ON person "
        "BEGIN SELECT RAISE(ABORT, 'locked'); END;"
    )
    before = list(conn.iterdump())
    with pytest.raises(sqlite3.IntegrityError, match="locked"):
        merge_persons(conn, "h_w", "h_l", dry_run=False)
    assert list(conn.iterdump()) == before


def test_split_leaves_others_with_the_winner(tmp_path):
    """Like family links, moved references are left to manual review."""
    backup = str(tmp_path / "merge_backups.json")
    conn = _make_db(x=[_ref("h_l", "Uncle")], w=[_ref("h_l")])
    _add_note(conn, "n1", [_link("h_l")])
    _merge(conn, backup)
    messages = split_person(conn, "I_W", backup)

    assert _refs(conn, "h_x") == [_ref("h_w", "Uncle")]
    assert _rows(conn, "h_x") == {("Person", "h_w")}
    assert _load(conn, "note", "n1")["text"]["tags"] == [_link("h_w")]
    assert _refs(conn, "h_w") == []
    assert load_backups(backup)[0]["winner_person_refs"] == [_ref("h_l")]
    assert (
        "NOTE: 1 reference(s) from I_W to I_L not restored, "
        "see winner_person_refs in the backup file."
    ) in messages
    assert (
        "NOTE: Family links, event assignments, references between persons and "
        "links in notes need manual review in Gramps."
    ) in messages


def test_text_that_looks_like_a_link():
    """A note that only mentions the address in its text has no link."""
    conn = _make_db()
    text = "see gramps://Person/handle/h_l"
    for handle, value in (("n1", {"string": text, "tags": None}), ("n2", text)):
        note = {"handle": handle, "gramps_id": handle.upper(), "text": value}
        conn.execute(
            "INSERT INTO note (handle, gramps_id, json_data) VALUES (?, ?, ?)",
            (handle, handle.upper(), json.dumps(note)),
        )
    conn.commit()
    assert merge_persons(conn, "h_w", "h_l", dry_run=False) == []
    assert _load(conn, "note", "n1")["text"]["string"] == text


_NO_TARGET = {"_class": "PersonRef", "rel": "Uncle", "note_list": ["n9"]}


@pytest.mark.parametrize("entry", [_NO_TARGET, {**_NO_TARGET, "ref": None}, None])
class TestReferencesToNobody:
    """Entries without a target are kept as they are."""

    def test_winner(self, entry):
        """Such an entry of the winner survives next to a removed reference."""
        conn = _make_db(w=[entry, _ref("h_l")], l=[_ref("h_x", "Uncle")])
        _merge(conn)
        assert _refs(conn, "h_w") == [entry, _ref("h_x", "Uncle")]

    def test_loser(self, entry):
        """An entry of the loser moves on, but is not merged into another."""
        other = {**_NO_TARGET, "note_list": ["n8"]}
        conn = _make_db(w=[other], l=[entry, _ref("h_w")])
        _merge(conn)
        assert _refs(conn, "h_w") == [other, entry]

    @pytest.mark.parametrize("both", [True, False])
    def test_third_person(self, entry, both):
        """Works if the person refers to the loser only, or to both."""
        own = [_ref("h_w", "Uncle")] if both else []
        conn = _make_db(x=[entry, *own, _ref("h_l", "Uncle")])
        _merge(conn)
        assert _refs(conn, "h_x") == [entry, _ref("h_w", "Uncle")]
        assert ("Person", "h_w") in _rows(conn, "h_x")


def test_null_tag_in_a_note():
    """A null entry in the tags of a note is kept."""
    conn = _make_db()
    _add_note(conn, "n1", [None, _link("h_l")])
    _merge(conn)
    assert _load(conn, "note", "n1")["text"]["tags"] == [None, _link("h_w")]

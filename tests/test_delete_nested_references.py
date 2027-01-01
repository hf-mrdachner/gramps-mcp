"""
Tests that delete_object removes references at every depth of other objects.

The positions are derived from the schema of Gramps, so a new one is covered too.
"""

import asyncio
import json
import sqlite3

import pytest
from gramps_schema import SCHEMA, reference_mismatches

from gramps_mcp._gramps_objects import complete_object
from gramps_mcp._gramps_references import write_references
from gramps_mcp._gramps_rows import row_columns
from gramps_mcp._gramps_schema import OBJECT_CLASS, SCHEMAS
from gramps_mcp._gramps_sqlite import GrampsSqliteDB
from gramps_mcp.client import GrampsAPIError
from gramps_mcp.merge.records import RecordMergeError
from gramps_mcp.sqlite_client import GrampsSqliteClient
from gramps_mcp.tools.delete import _delete_object_core, delete_object_tool

GONE, KEPT = "h_gone", "h_kept"
# Key of a handle or a list of handles -> type of its target
HANDLE_TARGETS = {
    "father_handle": "person",
    "mother_handle": "person",
    "place": "place",
    "source_handle": "source",
    "famc": "family",
    "citation_list": "citation",
    "note_list": "note",
    "tag_list": "tag",
    "family_list": "family",
    "parent_family_list": "family",
}
REF_TARGETS = {
    "EventRef": "event",
    "FamilyEventRef": "event",
    "ChildRef": "person",
    "PersonRef": "person",
    "PlaceRef": "place",
    "MediaRef": "media",
    "RepoRef": "repository",
}


def _positions(cls, path=()):
    """Yield path and target type of everything a class can refer to."""
    for name, kind in SCHEMAS[cls].items():
        here = (*path, name)
        # Reason: Gramps describes the place of an ordinance as a text.
        if kind.kind == "handle" or (cls, name) == ("LdsOrd", "place"):
            if name == "ref":
                yield path, REF_TARGETS[cls]
            else:
                yield here, HANDLE_TARGETS[name]
        elif kind.kind == "handles":
            yield here, HANDLE_TARGETS[name]
        elif kind.kind in ("object", "objects"):
            yield from _positions(kind.cls, here)


def _build(cls, path, targets):
    """
    Return an object with references at one position only.

    Every list on the way has a second entry, which refers to nothing deleted.
    """
    name, rest = path[0], path[1:]
    kind = SCHEMAS[cls][name]
    if kind.kind == "handles":
        value = targets
    elif kind.kind == "object":
        value = _build(kind.cls, rest, targets)
    elif kind.kind == "objects":
        own = {"ref": KEPT} if "ref" in SCHEMAS[kind.cls] else {}
        first = [{**own, **_build(kind.cls, rest, targets)}] if rest else []
        value = first + ([own] if rest else [{"ref": t} for t in targets])
    else:
        # Reason: as in Gramps, a place that is not set is an empty text.
        value = targets[0] if targets else ("" if name == "place" else None)
    return {name: value}


CASES = [
    pytest.param(table, path, target, id=f"{table}-{'.'.join(path)}-{target}")
    for table, cls in OBJECT_CLASS.items()
    for path, target in _positions(cls)
]
LINK_TARGETS = [*OBJECT_CLASS]


@pytest.fixture
def db():
    """Return an empty database."""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    yield GrampsSqliteDB(conn=conn, db_path=":memory:")
    conn.close()


def _add(db, table, handle, gramps_id=None, **fields):
    """Store an object as given, completed to what Gramps can load."""
    ids = {"handle": handle, "gramps_id": gramps_id or handle.upper()}
    with db._conn:
        if table == "tag":
            db._conn.execute(
                "INSERT INTO tag (handle, name, json_data) VALUES (?, 'T', ?)",
                (handle, json.dumps({"handle": handle, "name": "T"})),
            )
            return
        obj = {**complete_object(OBJECT_CLASS[table], fields), **ids, "change": 1}
        columns = {"handle": handle, **row_columns(table, obj)}
        db._conn.execute(
            f"INSERT INTO {table} ({', '.join(columns)}) "
            f"VALUES ({', '.join('?' * len(columns))})",
            list(columns.values()),
        )
        write_references(db._conn, table, handle, obj)


def _patch(db, table, handle, **fields):
    """Replace fields of the stored JSON without completing them."""
    obj = {**_load(db, table, handle), **fields}
    with db._conn:
        db._conn.execute(
            f"UPDATE {table} SET json_data=? WHERE handle=?", (json.dumps(obj), handle)
        )


def _load(db, table, handle):
    """Return the stored JSON of an object."""
    row = db._conn.execute(
        f"SELECT json_data FROM {table} WHERE handle=?", (handle,)
    ).fetchone()
    return json.loads(row[0])


def _dump(db):
    """Return the whole database as text."""
    return "\n".join(db._conn.iterdump())


def _delete(db, table, handle=GONE, confirmed=True):
    """Run the tool and return its answer."""
    return json.loads(
        asyncio.run(_delete_object_core(table, handle, confirmed=confirmed, db=db))
    )


def _path_text(path):
    """Return the path the answer shows for the first entry of every list."""
    text, cls_names = path[-1], []
    for name in path[:-1]:
        is_list = name.endswith("_list") or name in ("alternate_names", "alt_names")
        cls_names.append(f"{name}[0]" if is_list else name)
    return ".".join([*cls_names, text])


@pytest.mark.parametrize("table, path, target", CASES)
def test_every_position(db, table, path, target):
    """Only the reference goes, everything else and the preview are right."""
    kind_is_list = path[-1].endswith("_list")
    targets = [GONE, KEPT, GONE] if kind_is_list else [GONE]
    _add(db, target, GONE)
    _add(db, table, "h_owner", **_build(OBJECT_CLASS[table], path, targets))
    left = [KEPT] if kind_is_list else []
    expected = complete_object(
        OBJECT_CLASS[table], _build(OBJECT_CLASS[table], path, left)
    )
    before = _dump(db)

    preview = _delete(db, target, confirmed=False)
    assert _dump(db) == before
    answer = _delete(db, target)

    assert GONE not in _dump(db)
    stored = _load(db, table, "h_owner")
    assert stored.pop("change") > 1
    assert stored == {**expected, "handle": "h_owner", "gramps_id": "H_OWNER"}
    assert reference_mismatches(db._conn) == []
    (entry,) = answer["unlinked"]
    assert entry["field"] == _path_text(path)
    assert (entry["obj_type"], entry["handle"]) == (table, "h_owner")
    assert (entry["ref_type"], entry["ref_handle"]) == (target, GONE)
    assert preview["would_unlink"] == answer["unlinked"]
    assert preview["summary"] == answer["summary"]
    assert entry["description"] in answer["summary"]


def test_positions_are_found_in_the_schema():
    """Guards the parametrization above against an empty or partial list."""
    found = {(case.values[0], ".".join(case.values[1])) for case in CASES}
    assert {
        ("person", "primary_name.citation_list"),
        ("person", "event_ref_list.attribute_list.note_list"),
        ("person", "lds_ord_list.famc"),
        ("family", "lds_ord_list.place"),
        ("source", "reporef_list.note_list"),
        ("repository", "address_list.citation_list"),
    } <= found
    assert {case.values[2] for case in CASES} == {*OBJECT_CLASS, "tag"}


def _note(*links):
    """Return the fields of a note with links and one bold word."""
    bold = {"name": "bold", "value": None, "ranges": [[0, 3]]}
    tags = [{"name": "link", "value": v, "ranges": [[4, 8]]} for v in links]
    return {"text": {"string": f"see here {GONE}", "tags": [*tags, bold]}}


@pytest.mark.parametrize("target", LINK_TARGETS)
def test_link_in_a_note(db, target):
    """The text tag goes, the text and links to other types stay."""
    other = "Event" if target == "person" else "Person"
    link = f"gramps://{target.capitalize()}/handle/{GONE}"
    kept = [f"gramps://{other}/handle/{GONE}", f"{link}2", "https://example.org"]
    _add(db, target, GONE)
    _add(db, "note", "h_owner", **_note(link, *kept))

    answer = _delete(db, target)

    text = _load(db, "note", "h_owner")["text"]
    assert text["string"] == f"see here {GONE}"
    assert [tag["value"] for tag in text["tags"]] == [*kept, None]
    assert reference_mismatches(db._conn) == []
    assert answer["unlinked"][0]["description"] == "link in the text"


def test_link_to_an_event_deleted_with_its_person(db):
    """An event that goes with the person leaves no link behind either."""
    _add(db, "event", "h_event")
    _add(db, "person", GONE, event_ref_list=[{"ref": "h_event"}])
    _add(db, "note", "h_owner", **_note("gramps://Event/handle/h_event"))
    _add(
        db,
        "note",
        "h_both",
        **_note(
            *(
                f"gramps://{x}"
                for x in ("Event/handle/h_event", f"Person/handle/{GONE}")
            )
        ),
    )

    answer = _delete(db, "person")

    assert [e["handle"] for e in answer["deleted"]] == [GONE, "h_event"]
    assert "h_event" not in _dump(db)
    assert len(_load(db, "note", "h_both")["text"]["tags"]) == 1
    assert {(e["handle"], e["ref_type"]) for e in answer["unlinked"]} == {
        ("h_owner", "event"),
        ("h_both", "event"),
        ("h_both", "person"),
    }
    assert reference_mismatches(db._conn) == []


def _witness(db, **person):
    """Add an event and a person whose reference to it has details."""
    _add(db, "event", GONE)
    _add(db, "note", "h_note", "N7")
    _add(db, "citation", "h_cite", "C7")
    age = {"type": "Age", "value": "secret", "citation_list": ["h_cite"]}
    ref = {"ref": GONE, "role": "Witness", "private": True, "note_list": ["h_note"]}
    refs = [{"ref": KEPT}, {**ref, "attribute_list": [age]}, {"ref": "h_last"}]
    _add(db, "person", "h_owner", "I7", event_ref_list=refs, **person)
    _patch(db, "person", "h_owner", birth_ref_index=2, death_ref_index=1)


def test_what_is_lost_with_a_reference_is_listed(db):
    """The answer names role, notes, citations and attributes that go too."""
    _witness(db)
    answer = _delete(db, "event")

    (entry,) = answer["unlinked"]
    assert set(entry["lost"]) == {
        "role: Witness",
        "private",
        "note N7",
        "attribute (type: Age; value: secret; citation C7)",
    }
    assert "note N7" in answer["summary"]
    person = _load(db, "person", "h_owner")
    assert [ref["ref"] for ref in person["event_ref_list"]] == [KEPT, "h_last"]
    assert (person["birth_ref_index"], person["death_ref_index"]) == (1, -1)
    # The note and the citation themselves are still there
    assert _load(db, "note", "h_note") and _load(db, "citation", "h_cite")


def test_a_plain_reference_loses_nothing(db):
    """Default values are not reported as a loss."""
    _add(db, "event", GONE)
    _add(db, "media", "h_media")
    _add(db, "person", "h_owner", event_ref_list=[{"ref": GONE}])
    _add(db, "family", "h_family", event_ref_list=[{"ref": GONE}])
    _add(db, "event", "h_other", media_list=[{"ref": "h_media"}])
    for table, handle in (("event", GONE), ("media", "h_media")):
        unlinked = _delete(db, table, handle)["unlinked"]
        assert unlinked and all(entry["lost"] == [] for entry in unlinked)


@pytest.mark.parametrize("target", ["event", "person"])
def test_privacy_mode_hides_what_is_lost(db, monkeypatch, target):
    """Of a living person, only the kind of the lost details is shown."""
    monkeypatch.setenv("GRAMPS_PRIVACY_MODE", "true")
    name = {"first_name": "Secretia", "surname_list": [{"surname": "Hidden"}]}
    if target == "event":
        _witness(db, primary_name=name)
    else:
        # The other person is historical, the deleted one is living
        _add(db, "person", GONE, "I8", primary_name=name)
        old = {"type": "Birth", "date": {"dateval": [1, 1, 1800, False]}}
        _add(db, "event", "h_birth", **old)
        ref = {"ref": GONE, "rel": "secret son", "note_list": ["h_note"]}
        fields = {"event_ref_list": [{"ref": "h_birth"}], "person_ref_list": [ref]}
        _add(db, "person", "h_owner", "I7", **fields)
        _patch(db, "person", "h_owner", birth_ref_index=0)

    answer = _delete(db, target, confirmed=False)

    text = json.dumps(answer)
    assert not [s for s in ("Secretia", "Hidden", "secret", "N7") if s in text]
    expected = {
        "event": ["role", "private", "1 x attribute", "1 x note"],
        "person": ["rel", "1 x note"],
    }
    assert sorted(answer["would_unlink"][0]["lost"]) == sorted(expected[target])


@pytest.mark.parametrize("confirmed", [False, True])
@pytest.mark.parametrize("data", ['{"citation_list": ["h_gone"], ', '["h_gone"]'])
def test_damaged_record_stops_the_deletion(db, confirmed, data):
    """A record that mentions the object but cannot be read is named."""
    _add(db, "citation", GONE)
    _add(db, "event", "h_good", citation_list=[GONE])
    _add(db, "event", "h_bad", "E9")
    db._conn.execute("UPDATE event SET json_data=? WHERE handle='h_bad'", (data,))
    db._conn.commit()
    before = _dump(db)

    with pytest.raises(RecordMergeError, match="Nothing was changed.*event E9"):
        _delete(db, "citation", confirmed=confirmed)
    assert _dump(db) == before
    assert not db._conn.in_transaction


def test_damaged_field_stops_the_deletion(db):
    """The same goes for a list that has become a text."""
    _add(db, "note", GONE)
    _add(db, "person", "h_owner")
    _patch(db, "person", "h_owner", address_list=[{"note_list": GONE}])
    with pytest.raises(RecordMergeError, match=r"address_list\[0\]\.note_list"):
        _delete(db, "note")
    assert _load(db, "note", GONE)


def test_event_mentioned_by_a_damaged_person_is_kept(db):
    """As before, an event is not deleted along if it may belong to others."""
    _add(db, "event", "h_event")
    _add(db, "person", GONE, event_ref_list=[{"ref": "h_event"}])
    _add(db, "person", "h_bad")
    db._conn.execute(
        """UPDATE person SET json_data='{"h_event"' WHERE handle='h_bad'"""
    )
    db._conn.commit()
    assert [e["handle"] for e in _delete(db, "person")["deleted"]] == [GONE]


def test_null_values(db):
    """Null lists and entries, on both objects, do no harm."""
    name = {"first_name": None, "surname_list": None, "citation_list": [None, GONE]}
    _add(db, "citation", GONE)
    _add(db, "person", "h_owner")
    refs = [None, {"ref": None, "citation_list": None, "attribute_list": [None]}]
    lists = dict.fromkeys(("note_list", "media_list", "attribute_list"))
    fields = {"primary_name": name, "event_ref_list": refs, **lists}
    _patch(db, "person", "h_owner", birth_ref_index=None, **fields)
    _patch(db, "citation", GONE, media_list=None, note_list=None)

    _delete(db, "citation")

    stored = _load(db, "person", "h_owner")
    assert stored["primary_name"]["citation_list"] == [None]
    assert stored["event_ref_list"] == refs
    _patch(db, "person", "h_owner", event_ref_list=None)
    assert _delete(db, "person", "h_owner")["unlinked"] == []


def test_former_keys_of_a_reference(db):
    """What earlier versions of the tools wrote is found, too."""
    for target in ("media", "family"):
        _add(db, target, GONE)
    _add(db, "person", "h_owner")
    fields = {"media_list": [{"media_handle": GONE}, GONE, {"handle": KEPT}]}
    _patch(db, "person", "h_owner", lds_ord_list=[{"family_handle": GONE}], **fields)
    for target in ("media", "family"):
        _delete(db, target)
    assert GONE not in _dump(db)
    assert _load(db, "person", "h_owner")["media_list"] == [{"handle": KEPT}]


def test_read_only_database(db):
    """The preview works, the deletion is refused."""
    _add(db, "note", GONE)
    db._read_only = True
    assert _delete(db, "note", confirmed=False)["would_delete"]
    with pytest.raises(GrampsAPIError, match="read-only"):
        _delete(db, "note")


class TestLocking:
    """Another program works on the same file."""

    @pytest.fixture
    def file_db(self, db, tmp_path):
        """Return the database as a file, and a second connection to it."""
        _add(db, "citation", GONE)
        _add(db, "person", "h_owner", primary_name={"citation_list": [GONE]})
        path = str(tmp_path / "sqlite.db")
        conns = [sqlite3.connect(path, timeout=0) for _ in range(2)]
        db._conn.backup(conns[0])
        for conn in conns:
            conn.row_factory = sqlite3.Row
        yield GrampsSqliteDB(conn=conns[0], db_path=path), conns[1]
        for conn in conns:
            conn.close()

    def test_locked(self, file_db):
        """The user is told to close the other program."""
        db, other = file_db
        client = object.__new__(GrampsSqliteClient)
        client._db = db
        other.execute("BEGIN IMMEDIATE")
        arguments = {"obj_type": "citation", "handle": GONE, "confirmed": True}
        call = delete_object_tool.__wrapped__(client, arguments)
        text = asyncio.run(call)[0].text
        other.rollback()
        assert text.startswith("Error: Nothing was changed: the database is locked")
        assert _load(db, "citation", GONE)

    def test_change_before_the_lock_is_kept(self, file_db):
        """The records are read only after the lock."""
        db, other = file_db
        done = []

        def callback(statement):
            if statement.startswith("BEGIN") and not done:
                done.append(statement)
                other.execute(
                    "UPDATE person SET json_data="
                    "json_set(json_data, '$.primary_name.first_name', 'New')"
                )
                other.commit()

        db._conn.set_trace_callback(callback)
        _delete(db, "citation")
        name = _load(db, "person", "h_owner")["primary_name"]
        assert done == ["BEGIN IMMEDIATE"]
        assert (name["first_name"], name["citation_list"]) == ("New", [])

"""
Tests that every stored record has the structure Gramps needs to load it.

One record Gramps cannot load makes it fail for the whole table.
"""

import asyncio
import json
import sqlite3

import pytest
from gramps_object_examples import (
    DATE,
    EVENT_REF,
    FULL,
    LINKED,
    LISTS,
    MEDIA_REF,
    MINIMAL,
    NAME,
    REPO_REFS,
    URL,
)
from gramps_object_schema import problems
from gramps_schema import SCHEMA

from gramps_mcp._gramps_check import find_problems
from gramps_mcp._gramps_schema import OBJECT_CLASS
from gramps_mcp._gramps_sqlite import GrampsSqliteDB
from gramps_mcp.client import GrampsAPIError, close_database, open_database
from gramps_mcp.tools import data_management as tools


@pytest.fixture
def db():
    """Return an empty in-memory database."""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return GrampsSqliteDB(conn=conn, db_path=":memory:")


def _stored(db, table, handle):
    row = db._conn.execute(f"SELECT json_data FROM {table} WHERE handle=?", (handle,))
    return json.loads(row.fetchone()[0])


def _put(db, table, **fields):
    db.put(table, {"handle": "h1", **fields})
    return _stored(db, table, "h1")


class TestPut:
    @pytest.mark.parametrize("table", OBJECT_CLASS)
    @pytest.mark.parametrize("fields", [MINIMAL, FULL], ids=["minimal", "full"])
    def test_structure_is_complete(self, db, table, fields):
        stored = _put(db, table, **fields[table])

        assert problems(stored, OBJECT_CLASS[table]) == []
        assert find_problems(OBJECT_CLASS[table], stored) == []

    @pytest.mark.parametrize("table", OBJECT_CLASS)
    def test_read_then_write_changes_nothing(self, db, table):
        before = _put(db, table, **FULL[table])

        db.put(table, db.get(table, "h1"))

        after = _stored(db, table, "h1")
        assert {**after, "change": 0} == {**before, "change": 0}

    @pytest.mark.parametrize("table", OBJECT_CLASS)
    def test_changing_one_entry_keeps_the_others(self, db, table):
        before = _put(db, table, **FULL[table])
        patch = {}
        for key, value in db.get(table, "h1").items():
            if isinstance(value, list) and value and isinstance(value[0], dict):
                patch[key] = [{**value[0], "private": False}, *value[1:]]

        after = _put(db, table, **patch)

        assert problems(after, OBJECT_CLASS[table]) == []
        for key in patch:
            assert after[key][1:] == before[key][1:]
            for name in before[key][0]:
                if name != "private":
                    assert after[key][0][name] == before[key][0][name]

    def test_incomplete_record_is_completed_by_any_write(self, db):
        _put(db, "source", title="S")
        broken = {
            "_class": "Source",
            "handle": "h1",
            "gramps_id": "S0001",
            "title": "S",
            "reporef_list": [
                {"_class": "RepoRef", "ref": "r1", "media_type": {"_class": "X"}}
            ],
        }
        db._conn.execute("UPDATE source SET json_data=?", (json.dumps(broken),))

        assert problems(_put(db, "source", author="A"), "Source") == []

    def test_unchanged_name_of_an_incomplete_place(self, db):
        _put(db, "place", title="Town")
        broken = {"_class": "Place", "handle": "h1", "gramps_id": "P1", "name": "Town"}
        db._conn.execute("UPDATE place SET json_data=?", (json.dumps(broken),))

        stored = _put(db, "place", name="Town")

        assert problems(stored, "Place") == []
        assert stored["title"] == ""


class TestValues:
    """Nothing given by a caller may get lost."""

    def test_media_types(self, db):
        refs = _put(db, "source", reporef_list=REPO_REFS)["reporef_list"]

        assert [
            (r["media_type"]["value"], r["media_type"]["string"]) for r in refs
        ] == [
            (2, ""),
            (6, ""),
            (2, ""),
            (0, "Papyrus"),
        ]
        assert [r["call_number"] for r in refs] == ["", "12", "", "A 1"]

    @pytest.mark.parametrize(
        "given, value, text",
        [
            ("Nickname", 7, ""),
            ("Shoe size", 0, "Shoe size"),
            ({"string": "Shoe size"}, 0, "Shoe size"),
            ({"string": "Nickname"}, 7, ""),
            ({"value": "Nickname"}, 7, ""),
            ({"value": 7}, 7, ""),
            ({"value": 0, "string": "X"}, 0, "X"),
            ({"value": 0}, -1, ""),
            (0, -1, ""),
            (7, 7, ""),
            ("", -1, ""),
            (None, 3, ""),
            ({}, 3, ""),
            ("Unknown(99)", 99, ""),
        ],
    )
    def test_attribute_types(self, db, given, value, text):
        entry = {"type": given, "value": "x"}
        stored = _put(db, "person", attribute_list=[entry])["attribute_list"][0]

        assert stored["type"] == {
            "_class": "AttributeType",
            "value": value,
            "string": text,
        }

    @pytest.mark.parametrize("table", ["source", "citation"])
    @pytest.mark.parametrize("given", ["Nickname", {"value": 7}])
    def test_source_attributes_have_their_own_class(self, db, table, given):
        entry = {"type": given, "value": "x", "note_list": []}
        stored = _put(db, table, attribute_list=[entry])["attribute_list"][0]

        assert stored == {
            "_class": "SrcAttribute",
            "value": "x",
            "private": False,
            "type": {"_class": "SrcAttributeType", "value": 0, "string": "Nickname"},
        }

    def test_source_attribute_keeps_citations(self, db):
        entry = {"type": "T", "citation_list": ["c1"]}
        stored = _put(db, "source", attribute_list=[entry])["attribute_list"][0]

        assert stored["citation_list"] == ["c1"]

    def test_default_roles(self, db):
        refs = [{"ref": "e1"}, "e2"]
        family = _put(db, "family", event_ref_list=refs)["event_ref_list"]
        db.delete("family", "h1")
        person = _put(db, "person", event_ref_list=refs)["event_ref_list"]

        assert [ref["role"]["value"] for ref in family] == [8, 8]
        assert [ref["role"]["value"] for ref in person] == [1, 1]
        assert family[1]["ref"] == "e2"

    @pytest.mark.parametrize(
        "given, stored",
        [
            ({"family_handle": "f1"}, {"famc": "f1"}),
            ({"type": "Sealed to Parents"}, {"type": 2}),
            ({"type": "sealed_to_spouse"}, {"type": 3}),
            ({"status": "Completed"}, {"status": 5}),
            ({"status": {"_class": "LdsOrdStatus", "value": 0}}, {"status": 0}),
        ],
    )
    def test_lds_ordinance(self, db, given, stored):
        ordinance = _put(db, "person", lds_ord_list=[given])["lds_ord_list"][0]

        assert stored.items() <= ordinance.items()
        assert "family_handle" not in ordinance

    def test_dates_given_as_text(self, db):
        entries = [{"date": "around 1850"}, {"date": {"string": "1850?"}}, {"date": ""}]
        stored = _put(db, "person", address_list=entries)["address_list"]

        assert [(a["date"]["text"], a["date"]["modifier"]) for a in stored] == [
            ("around 1850", 6),
            ("1850?", 6),
            ("", 0),
        ]

    def test_surname_as_text(self, db):
        name = _put(db, "person", primary_name={"surname": "Example"})["primary_name"]

        assert name["surname_list"][0]["surname"] == "Example"

    def test_known_children_keep_their_details(self, db):
        db.put("family", {"handle": "h1", **FULL["family"]})
        refs = _put(db, "family", child_handles=["i3", "i5"])["child_ref_list"]

        assert [ref["ref"] for ref in refs] == ["i3", "i5"]
        assert refs[0]["frel"]["value"] == 2 and refs[0]["citation_list"] == ["c1"]

    def test_private_stays_without_being_mentioned(self, db):
        _put(db, "person", private=True)

        assert _put(db, "person", gender=1)["private"] is True
        assert _put(db, "person", private=False)["private"] is False

    def test_unknown_keys_are_kept_if_gramps_can_load_them(self, db):
        attribute = {"type": "T", "value": "x", "comment": "why"}
        family = _put(db, "family", urls=[URL], attribute_list=[attribute])

        assert family["attribute_list"][0]["comment"] == "why"
        assert problems(family["urls"], ["Url"]) == []

    def test_parts_added_by_a_read_are_not_stored(self, db):
        person = _put(db, "person", extended={"events": [{"a": 1}]}, profile={})

        assert "extended" not in person and "profile" not in person

    @pytest.mark.parametrize(
        "table, fields, message",
        [
            ("person", {"event_ref_list": [{"role": "Primary"}]}, "event_ref_list[0]"),
            ("person", {"event_ref_list": "e1"}, "event_ref_list"),
            ("person", {"note_list": [{"id": "n1"}]}, "note_list[0]"),
            ("person", {"attribute_list": ["x"]}, "attribute_list[0]"),
            ("person", {"attribute_list": [{"type": ["x"]}]}, "[0].type"),
            ("person", {"attribute_list": [{"type": {"name": "x"}}]}, "[0].type"),
            ("person", {"lds_ord_list": [{"status": "Perhaps"}]}, "[0].status"),
            ("person", {"address_list": [{"date": {"year": 1850}}]}, "[0].date"),
            ("person", {"address_list": [{"geo": {"lat": 1}}]}, "[0].geo"),
            (
                "source",
                {"reporef_list": [{"ref": "r", "callno": "a", "call_number": "b"}]},
                "[0].callno",
            ),
        ],
    )
    def test_what_gramps_cannot_store_is_refused(self, db, table, fields, message):
        with pytest.raises(GrampsAPIError) as error:
            db.put(table, {"handle": "h1", **fields})

        assert message in str(error.value)
        count = db._conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        assert count == 0

    @pytest.mark.parametrize(
        "table, field, cls, name, value",
        [
            ("note", "type", "NoteType", "Event Note", 10),
            ("note", "type", "NoteType", "HTML code", 24),
            ("repository", "type", "RepositoryType", "Archive", 4),
            ("repository", "type", "RepositoryType", "Collection", 8),
            ("event", "type", "EventType", "Bas Mitzvah", 17),
        ],
    )
    def test_numbers_are_those_of_gramps(self, db, table, field, cls, name, value):
        stored = _put(db, table, **{field: name})

        assert stored[field] == {"_class": cls, "value": value, "string": ""}


# Tool -> table, smallest and full arguments
TOOLS = {
    "create_person": (
        "person",
        {"primary_name": {"first_name": "A"}, "gender": 2},
        {
            "primary_name": NAME,
            "gender": 1,
            "event_ref_list": [EVENT_REF],
            "urls": [URL],
            **LINKED,
            **LISTS,
            "private": True,
        },
    ),
    "create_family": (
        "family",
        {},
        {
            "father_handle": "i1",
            "child_handles": ["i2"],
            "note_list": ["n1"],
            "event_ref_list": [EVENT_REF, {"ref": "e2"}],
            "media_list": [MEDIA_REF],
            "urls": [URL],
        },
    ),
    "create_event": (
        "event",
        {"type": "Birth", "citation_list": []},
        {
            "type": "Housewarming",
            "citation_list": ["c1"],
            "note_list": ["n1"],
            "date": DATE,
            "description": "D",
            "place": "p1",
        },
    ),
    "create_place": (
        "place",
        {"place_type": "Town"},
        {
            **{k: v for k, v in FULL["place"].items() if k not in ("title",)},
            "media_list": ["m1"],
        },
    ),
    "create_source": (
        "source",
        {"title": "S"},
        {k: v for k, v in FULL["source"].items() if k != "abbrev"},
    ),
    "create_citation": (
        "citation",
        {"source_handle": "s1"},
        {k: v for k, v in FULL["citation"].items() if k != "confidence"},
    ),
    "create_note": (
        "note",
        {"text": "", "type": "General"},
        {"text": "T", "type": "My type"},
    ),
    "create_repository": (
        "repository",
        {"name": "R", "type": "Library"},
        {"name": "R", "type": "Archive", "urls": [URL], **LINKED, **LISTS},
    ),
}


@pytest.fixture
def path(tmp_path, monkeypatch):
    """Open a new database file for the tools and return its path."""
    file = tmp_path / "sqlite.db"
    conn = sqlite3.connect(file)
    conn.executescript(SCHEMA)
    conn.close()
    monkeypatch.delenv("GRAMPS_DB_PATH", raising=False)
    open_database(str(file))
    yield file
    close_database()


def _run_tool(path, name, table, arguments):
    """Call a tool and return the only record of the table."""
    result = asyncio.run(getattr(tools, f"{name}_tool")(arguments))
    assert result[0].text.startswith("Successfully"), result[0].text
    conn = sqlite3.connect(path)
    rows = conn.execute(f"SELECT json_data FROM {table}").fetchall()
    conn.close()
    assert len(rows) == 1
    return json.loads(rows[0][0])


class TestTools:
    @pytest.mark.parametrize("name", TOOLS)
    @pytest.mark.parametrize("size", [1, 2], ids=["minimal", "full"])
    def test_create(self, path, name, size):
        table = TOOLS[name][0]
        stored = _run_tool(path, name, table, dict(TOOLS[name][size]))

        assert problems(stored, OBJECT_CLASS[table]) == []
        assert find_problems(OBJECT_CLASS[table], stored) == []

    def test_event_reference_of_a_person_keeps_everything(self, path):
        arguments = dict(TOOLS["create_person"][2])
        stored = _run_tool(path, "create_person", "person", arguments)

        ref = stored["event_ref_list"][0]
        assert ref["citation_list"] == ["c1"]
        assert [a["value"] for a in ref["attribute_list"]] == ["Al", "44"]

    def test_create_media_updates(self, path):
        # Reason: the SQLite backend cannot upload files, only update records.
        db = GrampsSqliteDB(conn=_connect(path), db_path=str(path))
        db.put("media", {"handle": "h1", "path": "a.jpg"})
        db.close()
        arguments = {"handle": "h1", "desc": "D", "date": DATE, "note_list": ["n1"]}

        stored = _run_tool(path, "create_media", "media", arguments)

        assert problems(stored, "Media") == []

    def test_refusal_is_explained(self, path):
        arguments = {"title": "S", "reporef_list": [{"media_type": "Book"}]}
        result = asyncio.run(tools.create_source_tool(arguments))

        assert "reporef_list[0]" in result[0].text


def _connect(path):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn

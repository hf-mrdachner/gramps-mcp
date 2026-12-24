"""
Regression tests for issue #64: the SQLite backend lost the type of a URL.

A type given as a string was stored as a custom type with an empty label, and
a stored type was read back as a raw ``{"value", "string"}`` dict because
``UrlType`` was missing from the type maps.

The expected codes come from ``gramps/gen/lib/urltype.py`` in Gramps.
"""

import json

import pytest
from conftest_sqlite import _make_in_memory_db

from gramps_mcp._gramps_sqlite import GrampsSqliteDB
from gramps_mcp.handlers.person_handler import format_person
from gramps_mcp.models.api_calls import ApiCalls
from gramps_mcp.sqlite_client import GrampsSqliteClient

STANDARD_TYPES = [
    ("Unknown", -1),
    ("E-mail", 1),
    ("Web Home", 2),
    ("Web Search", 3),
    ("FTP", 4),
]
URL_OBJECT_TYPES = ["person", "place", "repository"]


@pytest.fixture
def db():
    """Writable in-memory database, new for every test."""
    conn = _make_in_memory_db()
    yield GrampsSqliteDB(conn=conn, db_path=":memory:", read_only=False)
    conn.close()


def _put_url(db, obj_type, **url):
    """Create an object with one URL and return its handle."""
    entry = {"path": "https://example.org", "desc": "Example", **url}
    return db.put(obj_type, {"urls": [entry]})["handle"]


def _stored_type(db, obj_type, handle):
    """Return the type of the first URL exactly as stored in the database."""
    row = db._conn.execute(
        f"SELECT json_data FROM {obj_type} WHERE handle=?", (handle,)
    ).fetchone()
    return json.loads(row["json_data"])["urls"][0]["type"]


@pytest.mark.parametrize("obj_type", URL_OBJECT_TYPES)
@pytest.mark.parametrize("name,code", STANDARD_TYPES)
def test_standard_type_round_trip(db, obj_type, name, code):
    """A standard name is stored as its code and survives read-then-write."""
    expected = {"_class": "UrlType", "value": code, "string": ""}
    handle = _put_url(db, obj_type, type=name)
    assert _stored_type(db, obj_type, handle) == expected

    obj = db.get(obj_type, handle)
    assert obj["urls"][0]["type"] == name

    db.put(obj_type, obj)
    assert _stored_type(db, obj_type, handle) == expected


@pytest.mark.parametrize("obj_type", URL_OBJECT_TYPES)
def test_custom_type_round_trip(db, obj_type):
    """An unknown name is kept as a custom type with its label."""
    expected = {"_class": "UrlType", "value": 0, "string": "Find a Grave"}
    handle = _put_url(db, obj_type, type="Find a Grave")
    assert _stored_type(db, obj_type, handle) == expected

    obj = db.get(obj_type, handle)
    assert obj["urls"][0]["type"] == "Find a Grave"

    db.put(obj_type, obj)
    assert _stored_type(db, obj_type, handle) == expected


@pytest.mark.parametrize(
    "url",
    [{}, {"type": None}, {"type": ""}, {"type": {}}],
    ids=["missing", "none", "empty-string", "empty-dict"],
)
def test_absent_type_is_stored_as_unknown(db, url):
    """No type means the Gramps default, not a custom type without a label."""
    handle = _put_url(db, "person", **url)
    assert _stored_type(db, "person", handle) == {
        "_class": "UrlType",
        "value": -1,
        "string": "",
    }


@pytest.mark.parametrize(
    "given,value,string",
    [
        ({"_class": "UrlType", "value": 2, "string": ""}, 2, ""),
        ({"value": 0, "string": "Blog"}, 0, "Blog"),
        ({"string": "Web Home"}, 2, ""),
        (2, 2, ""),
    ],
    ids=["typed", "without-class", "label-only", "code"],
)
def test_other_type_shapes(db, given, value, string):
    """Typed dicts and plain codes are stored as complete typed objects."""
    handle = _put_url(db, "person", type=given)
    assert _stored_type(db, "person", handle) == {
        "_class": "UrlType",
        "value": value,
        "string": string,
    }


@pytest.mark.asyncio
async def test_client_create_and_handler_output(db):
    """The type survives the client write path and handlers still show the URL."""
    client = object.__new__(GrampsSqliteClient)
    client._db = db
    client._db_path = ":memory:"
    client._report_cache = {}

    await client.make_api_call(
        api_call=ApiCalls.PUT_PERSON,
        params={
            "handle": "h_pe_john",
            "urls": [
                {"path": "https://example.org", "desc": "Site", "type": "Web Home"}
            ],
        },
        tree_id="",
        handle="h_pe_john",
    )

    assert _stored_type(db, "person", "h_pe_john")["value"] == 2
    text = await format_person(client, "", "h_pe_john")
    assert "https://example.org - Site" in text

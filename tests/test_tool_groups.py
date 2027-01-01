"""
Tests that every tool can be found: tool groups, place tools and the update
path of the create_* tools (#58).
"""

import json

import pytest
from conftest_sqlite import write_fixture_db

from gramps_mcp.client import get_client
from gramps_mcp.server import (
    RESOURCE_REGISTRY,
    TOOL_GROUPS,
    TOOL_REGISTRY,
    build_instructions,
    read_resource,
)

from .conftest import _reset_client_singletons

NOTE = "h_no_john"
OTHER_NOTE = "h_no_other"
NAME = {"first_name": "Ann", "surname_list": [{"surname": "Example"}]}
URL = {"path": "https://example.org/old", "desc": "Old"}
NEW_URL = {"path": "https://example.org/new", "desc": "New"}

# Per tool: table, required fields and the list to change
UPDATES = {
    "create_person": ("person", {"primary_name": NAME, "gender": 0}, "urls"),
    "create_family": ("family", {}, "child_handles"),
    "create_event": ("event", {"type": "Birth", "citation_list": []}, "note_list"),
    "create_place": ("place", {"place_type": "Town"}, "urls"),
    "create_source": ("source", {"title": "Register"}, "note_list"),
    "create_citation": ("citation", {"source_handle": "h_so_civil"}, "note_list"),
    "create_media": ("media", {"desc": "Photo"}, "note_list"),
    "create_repository": ("repository", {"name": "A", "type": "Archive"}, "urls"),
}
LISTS = {
    "note_list": ([NOTE], [OTHER_NOTE]),
    "urls": ([URL], [NEW_URL]),
    "child_handles": (["h_pe_john"], ["h_pe_new"]),
}


@pytest.fixture
def db(tmp_path, monkeypatch):
    """Open a SQLite file with synthetic data."""
    path = tmp_path / "sqlite.db"
    write_fixture_db(path)
    _reset_client_singletons()
    monkeypatch.setenv("GRAMPS_DB_PATH", str(path))
    monkeypatch.setenv("GRAMPS_PRIVACY_MODE", "false")
    yield get_client()._db
    _reset_client_singletons()


async def _call(tool_name, **arguments):
    """Call a registered tool like the server does and return its text."""
    tool = TOOL_REGISTRY[tool_name]
    params = tool["schema"](**arguments)
    return (await tool["handler"](params.model_dump()))[0].text


def _stored(db, table, handle):
    """Return the stored JSON of an object."""
    row = db._conn.execute(
        f"SELECT json_data FROM {table} WHERE handle = ?", (handle,)
    ).fetchone()
    return json.loads(row[0])


def _list_of(stored, key):
    """Return what identifies the entries of a stored list."""
    if key == "child_handles":
        return [ref["ref"] for ref in stored["child_ref_list"]]
    if key == "urls":
        return [url["path"] for url in stored["urls"]]
    return stored[key]


def test_every_tool_is_in_a_group():
    grouped = {name for names in TOOL_GROUPS.values() for name in names}
    assert set(TOOL_REGISTRY) - grouped == set(), "tools without a group"
    assert grouped - set(TOOL_REGISTRY) == set(), "groups with unknown tools"


def test_no_group_lists_a_tool_twice():
    for group, names in TOOL_GROUPS.items():
        assert len(names) == len(set(names)), group


def test_every_group_has_a_resource_that_the_instructions_name():
    prefix = "gramps://tools/"
    resources = {uri for uri in RESOURCE_REGISTRY if uri.startswith(prefix)}
    assert resources == {prefix + group for group in TOOL_GROUPS}
    for group, names in TOOL_GROUPS.items():
        assert f"{prefix}{group} " in build_instructions()
        content = read_resource(prefix + group)
        for name in names:
            assert f"### {name}\n" in content


def test_create_tools_name_the_update_path():
    """Every create_* tool whose handle is optional can update, and says so."""
    tools = [name for name in TOOL_REGISTRY if name.startswith("create_")]
    assert set(tools) == {*UPDATES, "create_note"}
    for name in tools:
        assert "handle or gramps_id to update" in TOOL_REGISTRY[name]["description"]


@pytest.mark.parametrize("tool", UPDATES)
@pytest.mark.parametrize("by_id", [False, True], ids=["handle", "gramps_id"])
async def test_update_rule_on_sqlite(db, tool, by_id):
    """Omitted fields stay, and a given list replaces the stored one."""
    table, required, key = UPDATES[tool]
    old, new = LISTS[key]
    handle = "h_updated"
    db.put("note", {"handle": OTHER_NOTE, "type": "General", "text": {"string": "x"}})
    db.put("person", {"handle": "h_pe_new", "gender": 0, "primary_name": NAME})
    gramps_id = db.put(
        table, {**required, "handle": handle, key: old, "private": True}
    )["gramps_id"]
    target = {"gramps_id": gramps_id} if by_id else {"handle": handle}
    before = db.count(table)

    assert "Successfully updated" in await _call(tool, **target, **required)
    stored = _stored(db, table, handle)
    assert _list_of(stored, key) == _list_of_input(old, key)
    assert stored["private"] is True

    assert "Successfully updated" in await _call(
        tool, **target, **required, **{key: new}
    )
    stored = _stored(db, table, handle)
    assert _list_of(stored, key) == _list_of_input(new, key)
    assert stored["private"] is True
    assert db.count(table) == before


def _list_of_input(value, key):
    """Return what identifies the entries of a list given to a tool."""
    return [url["path"] for url in value] if key == "urls" else value


async def test_event_update_replaces_the_required_citations(db):
    """citation_list cannot be omitted, so an update has to repeat it."""
    db.put(
        "event",
        {"handle": "h_cited", "type": "Birth", "citation_list": ["h_ci_birth"]},
    )
    await _call("create_event", handle="h_cited", type="Birth", citation_list=[])
    assert _stored(db, "event", "h_cited")["citation_list"] == []


@pytest.mark.parametrize("by_id", [False, True], ids=["handle", "gramps_id"])
async def test_note_update_loses_only_the_formatting(db, by_id):
    """The same text without its tags is stored, all other fields stay."""
    tag = {
        "_class": "StyledTextTag",
        "name": {"_class": "StyledTextTagType", "value": 0, "string": ""},
        "value": None,
        "ranges": [[0, 4]],
    }
    text = {"_class": "StyledText", "string": "Bold text", "tags": [tag]}
    note = {"handle": "h_styled", "type": "General", "text": text, "private": True}
    gramps_id = db.put("note", {**note, "format": 1})["gramps_id"]
    before = _stored(db, "note", "h_styled")
    assert len(before["text"]["tags"]) == 1

    target = {"gramps_id": gramps_id} if by_id else {"handle": "h_styled"}
    # Reason: model_dump() of the schema turns the text into an object, which the
    # handler refuses, so it is called directly, like the stdio server does.
    result = await TOOL_REGISTRY["create_note"]["handler"](
        {**target, "text": "Bold text", "type": "Research"}
    )
    assert "Successfully updated" in result[0].text
    after = _stored(db, "note", "h_styled")
    assert after["text"]["string"] == "Bold text"
    assert after["text"]["tags"] == []
    assert after["type"] != before["type"]
    for stored in (before, after):
        for key in ("text", "type", "change"):
            del stored[key]
    assert after == before
    assert "formatting and links" in TOOL_REGISTRY["create_note"]["description"]


async def test_media_cannot_be_created_on_sqlite(db, tmp_path):
    file = tmp_path / "photo.jpg"
    file.write_bytes(b"x")
    # Reason: the schema does not know file_location, so the handler is called
    # directly, like the stdio server does.
    result = await TOOL_REGISTRY["create_media"]["handler"](
        {"desc": "Photo", "file_location": str(file)}
    )
    assert "not yet supported in the SQLite backend" in result[0].text


async def test_get_place_heading_on_sqlite(db):
    db.put("place", {"handle": "h_t", "name": {"value": "Town"}, "place_type": "City"})
    untyped = {"handle": "h_u", "gramps_id": "P0900", "name": {"value": "Spot"}}
    db.put("place", {**untyped, "place_type": ""})
    typed_id = db.get("place", "h_t")["gramps_id"]
    text = await _call("get_place", gramps_id=typed_id)
    assert text.startswith(f"## Town (City) — {typed_id} [h_t]\n")
    # Reason: Gramps itself calls a place without a type "Unknown".
    text = await _call("get_place", gramps_id="P0900")
    assert text.startswith("## Spot (Unknown) — P0900 [h_u]\n")


XML = """<database xmlns="http://gramps-project.org/xml/1.7.2/"><places>
  <placeobj handle="p_city" id="P1" type="City"><pname value="Town"/></placeobj>
  <placeobj handle="p_bare" id="P2"><pname value="Spot"/></placeobj>
</places></database>"""


async def test_get_place_heading_with_an_xml_file(tmp_path, monkeypatch):
    path = tmp_path / "tree.gramps"
    path.write_text(XML, encoding="utf-8")
    _reset_client_singletons()
    monkeypatch.setenv("GRAMPS_DB_PATH", str(path))
    try:
        text = await _call("get_place", gramps_id="P1")
        assert text.startswith("## Town (City) — P1 [p_city]\n")
        text = await _call("get_place", gramps_id="P2")
        assert text.startswith("## Spot — P2 [p_bare]\n")
    finally:
        _reset_client_singletons()

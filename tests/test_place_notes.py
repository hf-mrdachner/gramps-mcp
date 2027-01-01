"""
Tests for notes on places: add_note_to_place, create_place and get_place (#56).
"""

import json
import sqlite3
import time

import pytest
from conftest_sqlite import write_fixture_db
from gramps_schema import reference_mismatches

from gramps_mcp._gramps_reference_repair import repair_references
from gramps_mcp.client import GrampsAPIError, get_client
from gramps_mcp.server import TOOL_REGISTRY
from gramps_mcp.tools.note_link import (
    add_note_to_family_tool,
    add_note_to_person_tool,
    add_note_to_place_tool,
)

from .conftest import _reset_client_singletons

PLACE = "h_pl_berlin"
NOTE = "h_no_john"
OWNERS = {
    "person": (add_note_to_person_tool, "h_pe_john"),
    "family": (add_note_to_family_tool, "h_fa_smith"),
    "place": (add_note_to_place_tool, PLACE),
}
FULL_PLACE = {
    "handle": PLACE,
    "title": "Berlin, own title",
    "alt_names": [{"value": "Old", "lang": "de"}, "Older"],
    "alt_loc": [{"city": "Berlin", "country": "Germany"}],
    "media_list": [{"ref": "h_me_photo"}],
    "citation_list": ["h_ci_birth"],
    "note_list": ["h_no_other"],
    "urls": [{"path": "https://example.org", "desc": "Site"}],
    "lat": "52.5",
    "long": "13.4",
    "private": True,
}


@pytest.fixture
def path(tmp_path, monkeypatch):
    """Open a file with a place that has data in every field."""
    path = tmp_path / "sqlite.db"
    write_fixture_db(path)
    _reset_client_singletons()
    monkeypatch.setenv("GRAMPS_DB_PATH", str(path))
    monkeypatch.setenv("GRAMPS_PRIVACY_MODE", "false")
    db = get_client()._db
    other = {"handle": "h_no_other", "gramps_id": "N0050", "type": "Research"}
    db.put("note", {**other, "text": {"string": "Other"}})
    db.put("place", FULL_PLACE)
    # Reason: the fixture stores no reference rows for its own objects.
    with db._conn:
        repair_references(db._conn, dry_run=False)
    yield path
    _reset_client_singletons()


def _db():
    """Return the open database."""
    return get_client()._db


def _dump():
    """Return everything that is stored."""
    return list(_db()._conn.iterdump())


def _row(table, handle):
    """Return the stored JSON and the whole row of an object."""
    row = (
        _db()
        ._conn.execute(f"SELECT * FROM {table} WHERE handle = ?", (handle,))
        .fetchone()
    )
    return json.loads(row["json_data"]), dict(row)


async def _call(tool_name, **arguments):
    """Call a registered tool like the server does and return its text."""
    tool = TOOL_REGISTRY[tool_name]
    params = tool["schema"](**arguments)
    return (await tool["handler"](params.model_dump()))[0].text


async def _add(**arguments):
    """Call add_note_to_place and return its answer."""
    return json.loads(await _call("add_note_to_place", **arguments))


@pytest.mark.parametrize(
    "note",
    [
        {"note_handle": NOTE},
        {"note_gramps_id": "N0001"},
        {"text": "New", "type": "Research"},
        {"note_handle": NOTE, "text": "Changed"},
    ],
    ids=["handle", "id", "create", "update"],
)
async def test_modes_keep_everything_else(path, note):
    """Each mode adds one note and leaves all other data of the place alone."""
    before, row_before = _row("place", PLACE)
    answer = await _add(place_gramps_id="P0001", **note)

    handle = answer["note_handle"]
    linked = "note_handle" in note or "note_gramps_id" in note
    content = "text" in note
    result = ("updated" if linked else "created") if content else "linked"
    assert (handle == NOTE) is linked
    assert answer == {
        "result": result,
        "note_handle": handle,
        "note_gramps_id": _row("note", handle)[0]["gramps_id"],
        "place_handle": PLACE,
        "note_count": 2,
    }
    if content:
        assert _row("note", handle)[0]["text"]["string"] == note["text"]

    after, row_after = _row("place", PLACE)
    assert after["change"] == row_after["change"]
    assert time.time() - after["change"] < 60
    expected = {**before, "note_list": ["h_no_other", handle]}
    assert {**after, "change": 0} == {**expected, "change": 0}
    ignored = {"json_data": "", "change": 0}
    assert {**row_after, **ignored} == {**row_before, **ignored}
    assert reference_mismatches(_db()._conn) == []
    assert not _db()._conn.in_transaction


async def test_same_note_is_not_attached_twice(path):
    await _add(place_handle=PLACE, note_handle=NOTE)
    before = _dump()
    answer = await _add(place_handle=PLACE, note_gramps_id="N0001")
    assert (answer["result"], answer["note_count"]) == ("no_change", 2)
    assert _dump() == before
    answer = await _add(place_handle=PLACE, note_handle=NOTE, text="Changed")
    assert (answer["result"], answer["note_count"]) == ("updated", 2)
    assert _row("place", PLACE)[0]["note_list"] == ["h_no_other", NOTE]


@pytest.mark.parametrize("missing", ["absent", "null"])
async def test_place_without_a_usable_list(path, missing):
    """Records written by older tools may lack the list."""
    conn = _db()._conn
    data = _row("place", PLACE)[0]
    data["note_list"] = None
    if missing == "absent":
        del data["note_list"]
    with conn:
        conn.execute(
            "UPDATE place SET json_data = ? WHERE handle = ?", (json.dumps(data), PLACE)
        )
    assert (await _add(place_handle=PLACE, note_handle=NOTE))["note_count"] == 1
    assert _row("place", PLACE)[0]["note_list"] == [NOTE]


CONTENT = {"text": "New", "type": "Research"}


@pytest.mark.parametrize(
    "arguments,message",
    [
        ({"place_handle": "nope", **CONTENT}, "Place with handle 'nope' not found"),
        ({"place_handle": "h_pe_john", **CONTENT}, "Place with handle"),
        ({"place_handle": "", **CONTENT}, "must not be empty"),
        ({"place_gramps_id": "P9999", **CONTENT}, "'P9999' not found"),
        (CONTENT, "handle or gramps_id required"),
        ({"place_handle": PLACE}, "or text/type is required"),
        ({"place_handle": PLACE, "note_handle": "nope"}, "Note with handle"),
        (
            {"place_handle": PLACE, "note_handle": "h_pe_john", **CONTENT},
            "Note with handle 'h_pe_john' not found",
        ),
        ({"place_handle": PLACE, "note_gramps_id": "N9999"}, "'N9999' not found"),
    ],
)
async def test_wrong_arguments_write_nothing(path, arguments, message):
    before = _dump()
    with pytest.raises(GrampsAPIError, match=message):
        await _call("add_note_to_place", **arguments)
    assert _dump() == before


@pytest.mark.parametrize("table", OWNERS)
@pytest.mark.parametrize("blocked", ["owner", "note"])
@pytest.mark.parametrize("note", [{}, {"note_handle": NOTE}], ids=["create", "update"])
async def test_one_transaction(path, table, blocked, note):
    """If either of the two writes fails, the other one is undone as well."""
    tool, handle = OWNERS[table]
    conn = _db()._conn
    target = table if blocked == "owner" else "note"
    with conn:
        conn.execute("DELETE FROM reference WHERE obj_handle = ?", (handle,))
        data = {**_row(table, handle)[0], "note_list": []}
        conn.execute(
            f"UPDATE {table} SET json_data = ? WHERE handle = ?",
            (json.dumps(data), handle),
        )
        for event in ("INSERT", "UPDATE"):
            conn.execute(
                f"CREATE TRIGGER stop_{event} BEFORE {event} ON {target} "
                "BEGIN SELECT RAISE(ABORT, 'blocked'); END"
            )
    before = _dump()
    with pytest.raises(GrampsAPIError, match="blocked"):
        await tool(**{f"{table}_handle": handle}, **note, **CONTENT)
    assert not conn.in_transaction
    assert _dump() == before


@pytest.mark.parametrize("table", OWNERS)
@pytest.mark.parametrize("note", [{"note_handle": "h_no_other"}, CONTENT])
async def test_read_only_database(path, table, note):
    """Gramps Desktop holds the lock: the same message as from create_note."""
    _reset_client_singletons()
    (path.parent / "lock").write_text("someone@elsewhere", encoding="utf-8")
    assert _db()._read_only
    tool, handle = OWNERS[table]
    if table == "place":
        # Reason: the other place already has the note.
        handle = "h_pl_hamburg"
    before = _dump()
    with pytest.raises(GrampsAPIError, match="Cannot write: .* read-only mode because"):
        await tool(**{f"{table}_handle": handle}, **note)
    assert _dump() == before


async def test_other_backends_are_refused(gpkg_path, monkeypatch):
    _reset_client_singletons()
    monkeypatch.setenv("GRAMPS_DB_PATH", str(gpkg_path))
    try:
        with pytest.raises(GrampsAPIError, match="add_note_to_place is SQLite-only"):
            await _call("add_note_to_place", place_handle=PLACE, note_handle=NOTE)
    finally:
        _reset_client_singletons()


async def test_create_place_writes_the_notes(path):
    """An update replaces the list, and keeps it if it is omitted."""
    name = {"value": "Newtown"}
    text = await _call("create_place", name=name, place_type="Town", note_list=[NOTE])
    assert "Newtown" in text
    handle = (
        _db()
        ._conn.execute("SELECT handle FROM place WHERE json_data LIKE '%Newtown%'")
        .fetchone()[0]
    )

    async def update(**fields):
        await _call("create_place", handle=handle, place_type="Town", **fields)
        assert reference_mismatches(_db()._conn) == []
        return _row("place", handle)[0]["note_list"]

    assert _row("place", handle)[0]["note_list"] == [NOTE]
    assert await update(lat="1.0") == [NOTE]
    assert await update(note_list=["h_no_other"]) == ["h_no_other"]
    assert await update(note_list=[]) == []


async def test_get_place_shows_the_notes(path):
    without = await _call("get_place", gramps_id="P0002")
    assert "Attached notes" not in without
    long_text = "x" * 60
    answer = await _add(place_handle=PLACE, text=long_text, type="Research")
    text = await _call("get_place", gramps_id="P0001")
    expected = (
        "Attached notes:\n- Research: Other (N0050)\n"
        f"- Research: {'x' * 50}... ({answer['note_gramps_id']})\n"
    )
    assert expected in text
    assert "Events an diesem Ort" in text.split(expected)[1]


async def test_get_place_with_a_missing_note(path):
    """A broken link must not hide the place."""
    _db().put("place", {"handle": PLACE, "note_list": ["gone", "h_no_other"]})
    text = await _call("get_place", gramps_id="P0001")
    assert "- Note (gone)\n- Research: Other (N0050)\n" in text
    assert "Events an diesem Ort" in text


async def test_get_place_in_privacy_mode(path, monkeypatch):
    """A note that a living person also has is hidden, like in get_family."""
    db = _db()
    person = {"handle": "h_living", "gramps_id": "I0900", "gender": 2}
    db.put("person", {**person, "note_list": [NOTE]})
    conn = sqlite3.connect(path)
    with conn:
        for table in ("person", "family", "event"):
            conn.execute(
                f"UPDATE {table} SET json_data = json_set(json_data, "
                "'$.note_list', json('[]')) WHERE handle != 'h_living'"
            )
    conn.close()
    note_id = (await _add(place_handle=PLACE, note_handle=NOTE))["note_gramps_id"]
    secret = _row("note", NOTE)[0]["text"]["string"][:20]
    assert secret in await _call("get_place", gramps_id="P0001")

    monkeypatch.setenv("GRAMPS_PRIVACY_MODE", "true")
    text = await _call("get_place", gramps_id="P0001")
    assert secret not in text
    assert f": [Living] ({note_id})" in text
    assert "- Research: Other (N0050)" in text


XML = """<database xmlns="http://gramps-project.org/xml/1.7.2/">
<events>
  <event handle="e_dead" id="E1"><type>Death</type><dateval val="1900"/></event>
</events>
<people>
  <person handle="living" id="I1"><gender>U</gender>
    <noteref hlink="n_living"/><noteref hlink="n_shared"/></person>
  <person handle="dead" id="I2"><gender>U</gender>
    <eventref hlink="e_dead" role="Primary"/><noteref hlink="n_dead"/></person>
</people>
<places>
  <placeobj handle="p_noted" id="P1" type="City"><pname value="Town"/>
    <noteref hlink="n_place"/><noteref/><noteref hlink="n_shared"/>
    <noteref hlink="gone"/><noteref hlink="n_dead"/></placeobj>
  <placeobj handle="p_bare" id="P2" type="City"><pname value="Village"/></placeobj>
</places>
<notes>
  <note handle="n_living" id="N1" type="General"><text>Of the living</text></note>
  <note handle="n_shared" id="N2" type="General"><text>Of both</text></note>
  <note handle="n_dead" id="N3" type="General"><text>Of the dead</text></note>
  <note handle="n_place" id="N4" type="Research"><text>Of the place</text></note>
</notes></database>"""


@pytest.mark.parametrize("private", [True, False])
async def test_get_place_with_an_xml_file(tmp_path, monkeypatch, private):
    """Exported files show the same notes as SQLite, and hide the same texts."""
    path = tmp_path / "tree.gramps"
    path.write_text(XML, encoding="utf-8")
    _reset_client_singletons()
    monkeypatch.setenv("GRAMPS_DB_PATH", str(path))
    monkeypatch.setenv("GRAMPS_PRIVACY_MODE", str(private))
    try:
        text = await _call("get_place", gramps_id="P1")
        shared = "[Living]" if private else "Of both"
        assert (
            "Attached notes:\n- Research: Of the place (N4)\n"
            f"- General: {shared} (N2)\n- Note (gone)\n- General: Of the dead (N3)\n"
            "**Events an diesem Ort"
        ) in text
        assert "Attached notes" not in await _call("get_place", gramps_id="P2")
        # The notes of the place do not change what is shown for any note
        for number, content in enumerate(
            ("Of the living", "Of both", "Of the dead", "Of the place"), 1
        ):
            shown = content in await _call("get_note", gramps_id=f"N{number}")
            assert shown is (number > 2 or not private)
    finally:
        _reset_client_singletons()

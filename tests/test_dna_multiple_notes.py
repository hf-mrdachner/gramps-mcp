"""
Tests for DNA person references that hold several notes.

merge_persons combines two references to the same person, so a DNA reference can
have several DNA notes and ordinary notes. No update may lose any of them.
"""

import json
from unittest.mock import patch

import pytest
from test_dna_tools import _insert_person, _make_db, _make_mock_client

from gramps_mcp.dna.parser import is_dna_note, parse_dna_note
from gramps_mcp.dna.writer import update_note_text
from gramps_mcp.tools.dna import get_dna_matches_tool, update_dna_match_tool

_DNA_A = "# Src: SourceA | 100.0 cM | Rel: 2nd Cousin"
_DNA_B = "# Src: SourceB | 50.0 cM"
_TABLE = "Chromosome\tStart\tEnd\tcM\tSNPs\n3\t1000000\t50000000\t32.1\t8234"
_ORDINARY = "# Research log\nWrote a letter to the cousin."
_NEW_SEGMENT = {"chromosome": "5", "start": 500000, "end": 20000000, "cm": 20.0}


def _db(notes: dict, *ref_note_lists: list, **ref_fields):
    """
    Build a database where I0001 has DNA references to I0002.

    Args:
        notes (dict): Note text by note handle.
        *ref_note_lists (list): Note handles of each DNA reference.
        **ref_fields: Further fields of each DNA reference.

    Returns:
        sqlite3.Connection: The database.
    """
    conn = _make_db()
    refs = [
        {"_class": "PersonRef", "ref": "p2", "rel": "DNA", "note_list": n, **ref_fields}
        for n in ref_note_lists
    ]
    _insert_person(conn, "p1", "I0001", "Test", "Taker", refs)
    _insert_person(conn, "p2", "I0002", "Test", "Match")
    for number, (handle, text) in enumerate(notes.items(), 1):
        gramps_id = f"N{number:04d}"
        note = {
            "_class": "Note",
            "handle": handle,
            "gramps_id": gramps_id,
            "text": {"_class": "StyledText", "string": text, "tags": []},
            "tag_list": ["t1"],
            "private": True,
        }
        conn.execute(
            "INSERT INTO note (handle, gramps_id, json_data, private) VALUES (?,?,?,1)",
            (handle, gramps_id, json.dumps(note)),
        )
    for handle in {h for note_list in ref_note_lists for h in note_list}:
        _refer(conn, "p1", handle)
    conn.commit()
    return conn


def _refer(conn, person: str, note: str) -> None:
    """Insert a reference row from a person to a note."""
    conn.execute(
        "INSERT INTO reference VALUES (?, 'Person', ?, 'Note')", (person, note)
    )


async def _update(conn, **fields) -> str:
    """Run update_dna_match for I0001 and I0002 and return its answer."""
    with patch("gramps_mcp.tools.dna.get_client", return_value=_make_mock_client(conn)):
        result = await update_dna_match_tool(
            {"person_id": "I0001", "match_person_id": "I0002", **fields}
        )
    return result[0].text


async def _matches(conn) -> list:
    """Run get_dna_matches for I0001 and return the parsed answer."""
    with patch("gramps_mcp.tools.dna.get_client", return_value=_make_mock_client(conn)):
        result = await get_dna_matches_tool({"person_id": "I0001"})
    return json.loads(result[0].text)


def _texts(conn) -> dict:
    """Return the text of every note by handle."""
    rows = conn.execute("SELECT handle, json_data FROM note").fetchall()
    return {r["handle"]: json.loads(r["json_data"])["text"]["string"] for r in rows}


def _person(conn) -> dict:
    """Return the JSON of the test-taker."""
    row = conn.execute("SELECT json_data FROM person WHERE handle='p1'").fetchone()
    return json.loads(row["json_data"])


def _references(conn) -> set:
    """Return (person, note) for every reference row from a person to a note."""
    rows = conn.execute(
        "SELECT obj_handle, ref_handle FROM reference "
        "WHERE obj_class='Person' AND ref_class='Note'"
    ).fetchall()
    return {tuple(r) for r in rows}


@pytest.mark.asyncio
async def test_get_lists_every_dna_note_without_adding_up():
    """Each DNA note is one entry of its own, named by its note ID."""
    matches = await _matches(_db({"a": _DNA_A, "b": _DNA_B}, ["a", "b"]))

    assert [(m["note_id"], m["source"], m["shared_cm"]) for m in matches] == [
        ("N0001", "SourceA", 100.0),
        ("N0002", "SourceB", 50.0),
    ]
    assert {m["match_person_id"] for m in matches} == {"I0002"}


@pytest.mark.asyncio
async def test_update_changes_the_first_dna_note_and_names_the_others():
    """The second DNA note survives and the answer says that it exists."""
    conn = _db({"a": _DNA_A, "b": _DNA_B}, ["a", "b"])

    answer = await _update(conn, shared_cm=110.0)

    assert _texts(conn) == {
        "a": "# Src: SourceA | 110.0 cM | Rel: 2nd Cousin",
        "b": _DNA_B,
    }
    assert "Note: N0001" in answer
    assert "N0002" in answer
    assert _references(conn) == {("p1", "a"), ("p1", "b")}


@pytest.mark.asyncio
async def test_dna_note_is_found_behind_an_ordinary_note():
    """An ordinary first note is neither read as DNA data nor changed."""
    conn = _db({"o": _ORDINARY, "a": _DNA_A}, ["o", "a"])
    assert [m["shared_cm"] for m in await _matches(conn)] == [100.0]

    answer = await _update(conn, segments=[_NEW_SEGMENT])

    texts = _texts(conn)
    assert texts["o"] == _ORDINARY
    assert "5\t500000\t20000000\t20.0" in texts["a"]
    assert _person(conn)["person_ref_list"][0]["note_list"] == ["o", "a"]
    assert "more DNA note" not in answer


@pytest.mark.asyncio
async def test_update_without_dna_note_adds_one():
    """A reference with only an ordinary note keeps it and gets a DNA note."""
    conn = _db({"o": _ORDINARY}, ["o"], citation_list=["c1"], private=True)

    await _update(conn, shared_cm=20.0)

    (ref,) = _person(conn)["person_ref_list"]
    assert ref["note_list"][0] == "o"
    assert _texts(conn) == {"o": _ORDINARY, ref["note_list"][1]: "# 20.0 cM"}
    assert (ref["citation_list"], ref["private"]) == (["c1"], True)
    assert ("p1", ref["note_list"][1]) in _references(conn)


@pytest.mark.asyncio
async def test_update_without_dna_note_and_without_fields_is_an_error():
    """Nothing to write must not create an empty note."""
    conn = _db({"o": _ORDINARY}, ["o"])
    assert (await _update(conn)).startswith("Error:")
    assert _texts(conn) == {"o": _ORDINARY}


@pytest.mark.asyncio
async def test_second_reference_to_the_same_match_keeps_its_notes():
    """Two DNA references to one person keep their own notes."""
    conn = _db({"a": _DNA_A, "b": _DNA_B}, ["a"], ["b"])

    answer = await _update(conn, shared_cm=110.0)

    refs = _person(conn)["person_ref_list"]
    assert [r["note_list"] for r in refs] == [["a"], ["b"]]
    assert _texts(conn)["b"] == _DNA_B
    assert "N0002" in answer


@pytest.mark.asyncio
async def test_note_shared_with_another_record_is_copied():
    """The other record keeps the old values, the match gets a private copy."""
    conn = _db({"a": _DNA_A, "b": _DNA_B}, ["a", "b"])
    _refer(conn, "p2", "a")

    answer = await _update(conn, shared_cm=110.0)

    new, second = _person(conn)["person_ref_list"][0]["note_list"]
    assert second == "b"
    texts = _texts(conn)
    assert texts["a"] == _DNA_A
    assert "110.0 cM" in texts[new]
    assert _references(conn) == {("p2", "a"), ("p1", new), ("p1", "b")}
    row = conn.execute("SELECT private FROM note WHERE handle=?", (new,)).fetchone()
    assert row["private"] == 1
    assert "N0001" in answer and "N0003" in answer


@pytest.mark.asyncio
async def test_note_used_elsewhere_on_the_same_person_is_copied():
    """A note the test-taker also has directly stays there unchanged."""
    conn = _db({"a": _DNA_A}, ["a"])
    person = {**_person(conn), "note_list": ["a"]}
    conn.execute(
        "UPDATE person SET json_data=? WHERE handle='p1'", (json.dumps(person),)
    )

    await _update(conn, shared_cm=110.0)

    person = _person(conn)
    (new,) = person["person_ref_list"][0]["note_list"]
    assert person["note_list"] == ["a"] and new != "a"
    assert _texts(conn)["a"] == _DNA_A
    assert _references(conn) == {("p1", "a"), ("p1", new)}


@pytest.mark.asyncio
async def test_unreadable_and_missing_notes_stay_attached():
    """Notes without usable text, or without a row, are skipped and kept."""
    conn = _db({"x": "", "y": "", "a": _DNA_A}, ["x", "y", "gone", "a"])
    conn.execute("UPDATE note SET json_data='not json' WHERE handle='x'")
    conn.execute("""UPDATE note SET json_data='{"text": null}' WHERE handle='y'""")
    assert [m["shared_cm"] for m in await _matches(conn)] == [100.0]

    await _update(conn, shared_cm=110.0)

    assert _person(conn)["person_ref_list"][0]["note_list"] == ["x", "y", "gone", "a"]
    assert conn.execute("SELECT COUNT(*) FROM note").fetchone()[0] == 3


@pytest.mark.asyncio
async def test_updated_note_keeps_its_own_details():
    """Gramps ID, tags and privacy of the changed note stay as they were."""
    conn = _db({"a": _DNA_A}, ["a"])
    await _update(conn, shared_cm=110.0)
    row = conn.execute("SELECT json_data, private FROM note").fetchone()
    note = json.loads(row["json_data"])
    assert (note["gramps_id"], note["tag_list"]) == ("N0001", ["t1"])
    assert note["private"] is True and row["private"] == 1


@pytest.mark.parametrize(
    "text, expected",
    [
        (_DNA_A, True),
        ("# AncestryDNA | 45.2 cM | 3rd Cousin", True),
        ("# AncestryDNA | Side: maternal", True),
        (_TABLE, True),
        ("7\t1000000\t50000000\t32.1", True),
        ("Contacted in May.\n" + _DNA_B, True),
        (_ORDINARY, False),
        ("Shares 45 cM with the cousin", False),
        ("1\t1900\t1950\t5", False),
        ("Chromosome 5 is interesting", False),
        ("", False),
    ],
)
def test_is_dna_note(text, expected):
    """Only cM values, labelled fields and real segments make a DNA note."""
    assert is_dna_note(text) is expected


def test_dna_header_wins_over_a_later_heading():
    """A Markdown heading below the DNA header does not replace its data."""
    match = parse_dna_note(f"{_DNA_A}\n# Contact\nAnswered in May.")
    assert (match.source, match.shared_cm) == ("SourceA", 100.0)


def test_update_note_text_keeps_free_text():
    """Remarks inside a DNA note survive new header values and segments."""
    text = f"Kit 1\n{_DNA_A}\n# Contact\n{_TABLE}\nChromosome 3 is certain."
    match = parse_dna_note(text)
    match.shared_cm = 110.0
    header = "# Src: SourceA | 110.0 cM | Rel: 2nd Cousin"

    assert update_note_text(text, match, False) == text.replace(_DNA_A, header)
    match.segments = []
    assert (
        update_note_text(text, match, True)
        == f"Kit 1\n{header}\n# Contact\nChromosome 3 is certain."
    )


def test_update_note_text_keeps_unknown_header_fields():
    """Header fields the parser cannot read are kept as a line of their own."""
    text = "# LabX | 45.2 cM | Largest: ~12 cM | 3rd Cousin | 7 segments"
    assert update_note_text(text, parse_dna_note(text), False) == (
        "# Src: LabX | 45.2 cM | Rel: 3rd Cousin\nLargest: ~12 cM | 7 segments"
    )

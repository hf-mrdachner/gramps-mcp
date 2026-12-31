"""
Tests for DNA notes in older or unclear formats.

Early versions wrote unlabeled headers such as "# AncestryDNA | 3rd Cousin".
Nothing such a note says may vanish silently from the DNA tools.
"""

import json

import pytest
from test_dna_multiple_notes import _db, _matches, _person, _refer, _texts, _update

from gramps_mcp.dna.parser import is_dna_note, parse_dna_note

_POSITIONAL = "# AncestryDNA | 3rd Cousin"
_DNA = "# Src: SourceA | 100.0 cM"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text, source, relationship, shared_cm",
    [
        (_POSITIONAL, "AncestryDNA", "3rd Cousin", 0.0),
        ("# AncestryDNA | 45,2 cM | 3rd Cousin", "AncestryDNA", "3rd Cousin", 45.2),
        ("# 45.2cM | AncestryDNA", "AncestryDNA", None, 45.2),
        ("# AncestryDNA | 1,234 cM", "AncestryDNA", None, 0.0),
    ],
)
async def test_older_formats_are_listed(text, source, relationship, shared_cm):
    """Source, relationship and cM of unlabeled headers are shown."""
    (match,) = await _matches(_db({"a": text}, ["a"]))
    assert match["note_id"] == "N0001"
    assert (match["source"], match["relationship"], match["shared_cm"]) == (
        source,
        relationship,
        shared_cm,
    )
    assert match["unrecognized_notes"] == []


@pytest.mark.asyncio
async def test_update_copies_a_header_without_cm_into_a_new_note():
    """The old note stays as it is and its values stay visible."""
    conn = _db({"o": "# Log", "a": _POSITIONAL}, ["o", "a"])

    answer = await _update(conn, shared_cm=77.0)

    note_list = _person(conn)["person_ref_list"][0]["note_list"]
    assert note_list[:2] == ["o", "a"]
    assert _texts(conn) == {
        "o": "# Log",
        "a": _POSITIONAL,
        note_list[2]: "# Src: AncestryDNA | 77.0 cM | Rel: 3rd Cousin",
    }
    assert "copied from N0002" in answer and "N0001" in answer
    (match,) = await _matches(conn)
    assert (match["note_id"], match["source"]) == ("N0003", "AncestryDNA")
    assert match["unrecognized_notes"] == ["N0001", "N0002"]


@pytest.mark.asyncio
async def test_update_without_fields_does_not_copy():
    """Without new data there is no reason for a second note."""
    conn = _db({"a": _POSITIONAL}, ["a"])
    assert (await _update(conn)).startswith("Error:")
    assert _texts(conn) == {"a": _POSITIONAL}


@pytest.mark.asyncio
async def test_unclear_notes_are_named_without_their_text():
    """Both tools name notes that were not recognized as DNA data."""
    conn = _db({"a": "# 3rd Cousin", "b": _DNA, "c": "x"}, ["a", "b", "c", "gone"])
    conn.execute("UPDATE note SET json_data='not json' WHERE handle='c'")

    (match,) = await _matches(conn)
    answer = await _update(conn, shared_cm=110.0)

    assert match["unrecognized_notes"] == ["N0001", "N0003", "gone"]
    assert "3rd Cousin" not in json.dumps(match) + answer
    assert "not recognized as DNA data" in answer
    assert "N0001, N0003, gone" in answer


@pytest.mark.asyncio
async def test_unclear_note_alone_is_named():
    """A reference with only an unclear note says why there are no values."""
    (match,) = await _matches(_db({"a": "# 3rd Cousin"}, ["a"]))
    assert (match["note_id"], match["unrecognized_notes"]) == (None, ["N0001"])


@pytest.mark.asyncio
async def test_second_header_in_one_note_is_mentioned():
    """Only the first DNA header is read, so both tools report the others."""
    second = "# Src: SourceB | 50.0 cM"
    conn = _db({"a": f"{_DNA}\n{second}"}, ["a"])

    (match,) = await _matches(conn)
    answer = await _update(conn, shared_cm=110.0)

    assert (match["source"], match["other_header_lines"]) == ("SourceA", 1)
    assert "1 more '#' line" in answer
    assert _texts(conn)["a"] == f"# Src: SourceA | 110.0 cM\n{second}"


@pytest.mark.asyncio
@pytest.mark.parametrize("shared", [False, True])
async def test_update_with_identical_text_writes_nothing(shared):
    """Formatting and change time survive an update that changes nothing."""
    conn = _db({"a": _DNA}, ["a"])
    note = json.loads(conn.execute("SELECT json_data FROM note").fetchone()[0])
    note["text"]["tags"] = [{"name": 8, "value": "url", "ranges": [[2, 5]]}]
    conn.execute("UPDATE note SET json_data=?, change=5", (json.dumps(note),))
    if shared:
        _refer(conn, "p2", "a")

    await _update(conn, shared_cm=100.0)

    (row,) = conn.execute("SELECT json_data, change FROM note").fetchall()
    assert json.loads(row["json_data"]) == note
    assert row["change"] == 5


@pytest.mark.parametrize("chromosome", ["chr3", "ChrX"])
def test_segment_with_chr_prefix_is_dna_data(chromosome):
    """Segment rows without column header may name the chromosome as chr3."""
    text = f"{chromosome}\t1000000\t50000000\t32.1"
    assert is_dna_note(text)
    assert parse_dna_note(text).segments[0].chromosome == chromosome


def test_largest_segment_with_decimal_comma():
    """The decimal comma is read in the largest segment too."""
    assert parse_dna_note("# X | Largest: 12,5 cM").largest_segment == 12.5


@pytest.mark.asyncio
@pytest.mark.parametrize("notes", [{}, {"a": "# Log"}])
@pytest.mark.parametrize(
    "fields", [{"segments": []}, {"source": ""}, {"relationship": " "}]
)
async def test_empty_values_do_not_add_notes(notes, fields):
    """A new note that would not be recognized as DNA data is never written."""
    conn = _db(notes, list(notes))

    for _ in range(2):
        assert (await _update(conn, **fields)).startswith("Error:")

    assert _texts(conn) == notes
    assert _person(conn)["person_ref_list"][0]["note_list"] == list(notes)


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["1,234 cM", "~45 cM"])
async def test_unreadable_field_of_a_copied_header_is_mentioned(field):
    """The answer says that the old note has more than what was copied."""
    conn = _db({"a": f"# AncestryDNA | {field}"}, ["a"])

    answer = await _update(conn, relationship="3rd Cousin")

    assert "1 header field(s) of N0001 could not be read" in answer
    (match,) = await _matches(conn)
    assert (match["note_id"], match["source"]) == ("N0002", "AncestryDNA")


@pytest.mark.asyncio
async def test_fully_copied_header_has_no_hint():
    """Without unreadable fields the answer does not mention any."""
    answer = await _update(_db({"a": _POSITIONAL}, ["a"]), shared_cm=77.0)
    assert "could not be read" not in answer

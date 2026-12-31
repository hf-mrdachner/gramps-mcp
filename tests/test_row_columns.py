"""
Tests that every written row fills the columns Gramps keeps beside the JSON.

Gramps creates these columns without defaults, so one that is left out holds
NULL (issue #108).
"""

import sqlite3

import pytest
from gramps_schema import SCHEMA, column_mismatches

from gramps_mcp._gramps_sqlite import GrampsSqliteDB
from gramps_mcp.dna import DnaMatch, write_dna_match
from gramps_mcp.merge.operations import merge_persons, split_person

from .test_merge_tools import _eref, _event, _insert_event, _insert_person, _person

BIRTH, DEATH = 12, 13


@pytest.fixture
def conn():
    """Return an empty in-memory database with the schema of Gramps."""
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    connection.executescript(SCHEMA)
    yield connection
    connection.close()


def _row(conn, handle):
    """Return the columns of a person except the JSON."""
    row = dict(
        conn.execute("SELECT * FROM person WHERE handle=?", (handle,)).fetchone()
    )
    del row["json_data"]
    return row


@pytest.fixture
def pair(conn):
    """Add a winner without events and a private loser with birth and death."""
    _insert_event(conn, _event("h_death", "E1", DEATH, 1900))
    _insert_event(conn, _event("h_birth", "E2", BIRTH, 1830))
    _insert_person(
        conn, "Hans", "Meyer", 1, _person("h_w", "I_W", "Hans", "Meyer", 1, [])
    )
    refs = [_eref("h_death"), _eref("h_birth")]
    loser = _person("h_l", "I_L", "Johann", "Mayer", 1, refs, birth_idx=1)
    loser.update(death_ref_index=0, change=1234567890, private=True)
    _insert_person(conn, "Johann", "Mayer", 1, loser)
    conn.commit()


def test_split_fills_all_columns(conn, pair, tmp_path):
    """The restored person has the columns of its restored JSON."""
    backup = str(tmp_path / "merge_backups.json")
    merge_persons(conn, "h_w", "h_l", dry_run=False, backup_file=backup)
    split_person(conn, "I_W", backup)

    assert _row(conn, "h_l") == {
        "handle": "h_l",
        "given_name": "Johann",
        "surname": "Mayer",
        "gramps_id": "I_L",
        "gender": 1,
        "death_ref_index": 0,
        "birth_ref_index": 1,
        "change": 1234567890,
        "private": 1,
    }
    assert column_mismatches(conn, "person") == []


def test_merge_updates_the_columns_of_the_winner(conn, pair):
    """The winner's columns follow the events it takes over and the new time."""
    merge_persons(conn, "h_w", "h_l", dry_run=False)

    row = _row(conn, "h_w")
    assert (row["death_ref_index"], row["birth_ref_index"]) == (0, 1)
    assert row["change"] > 0
    assert column_mismatches(conn, "person") == []


@pytest.mark.parametrize(
    "table",
    ["person", "family", "event", "place", "source", "note", "media", "repository"],
)
def test_a_new_object_fills_all_columns(conn, table):
    """An object without any details gets no NULL where Gramps has a value."""
    GrampsSqliteDB(conn=conn, db_path=":memory:").put(table, {"private": False})

    assert column_mismatches(conn, table) == []


def test_enclosed_place_names_its_parent(conn):
    """Only a place without a parent gets the empty string."""
    db = GrampsSqliteDB(conn=conn, db_path=":memory:")
    parent = db.put("place", {"private": False})["handle"]
    db.put("place", {"private": False, "placeref_list": [{"ref": parent}]})

    rows = conn.execute("SELECT enclosed_by FROM place ORDER BY gramps_id")
    assert [row["enclosed_by"] for row in rows] == ["", parent]


def test_dna_note_fills_all_columns(conn, pair):
    """The note of a DNA match has a format, too."""
    match = DnaMatch(match_handle="h_l", source="Example", shared_cm=20.0)
    write_dna_match(conn, "h_w", "h_l", match)

    assert column_mismatches(conn, "note") == []

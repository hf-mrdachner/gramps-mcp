# gramps-mcp - AI-Powered Genealogy Research & Management
# Copyright (C) 2025 cabout.me
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published
# by the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.

"""
Tests for the attached notes shown by get_family (issue #65).

Runs against a fresh synthetic SQLite database per test. In it John (I0001) is
deceased and Jane (I0002) is living; F0001 is their family.
"""

import json
import sqlite3

import pytest

from gramps_mcp.handlers.family_detail_handler import format_family_detail
from gramps_mcp.handlers.person_detail_handler import format_person_detail
from gramps_mcp.sqlite_client import GrampsSqliteClient

from .conftest_sqlite import write_fixture_db

JOHN_NOTE = "- General: John Smith was a notable person in his community. (N0001)"


def _attach_note(path, text: str, **family_changes) -> None:
    """
    Give F0001 a note of its own as its only note.

    Args:
        path: SQLite database file.
        text (str): Text of the new note N0009.
        **family_changes: Further fields to replace in the family.
    """
    conn = sqlite3.connect(path)
    with conn:
        note = json.loads(
            conn.execute(
                "SELECT json_data FROM note WHERE handle='h_no_john'"
            ).fetchone()[0]
        )
        note.update(handle="h_no_family", gramps_id="N0009")
        note["text"]["string"] = text
        conn.execute(
            "INSERT INTO note (handle,gramps_id,json_data,format,change,private) "
            "VALUES ('h_no_family','N0009',?,0,0,0)",
            [json.dumps(note)],
        )
        family = json.loads(
            conn.execute(
                "SELECT json_data FROM family WHERE handle='h_fa_smith'"
            ).fetchone()[0]
        )
        family.update(note_list=["h_no_family"], **family_changes)
        conn.execute(
            "UPDATE family SET json_data=? WHERE handle='h_fa_smith'",
            [json.dumps(family)],
        )
    conn.close()


@pytest.fixture
def family_db(tmp_path):
    """Path of a fresh synthetic database file."""
    path = tmp_path / "sqlite.db"
    write_fixture_db(path)
    return path


async def _family_notes(path) -> str:
    """Return the notes section of F0001 as get_family shows it."""
    client = GrampsSqliteClient(str(path), read_only=True)
    try:
        text = await format_family_detail(client, "default", "h_fa_smith")
    finally:
        await client.close()
    return text.split("Attached notes:\n")[1].strip()


async def test_note_text_is_shown_as_in_get_person(family_db):
    client = GrampsSqliteClient(str(family_db), read_only=True)
    try:
        person = await format_person_detail(client, "default", "h_pe_john")
    finally:
        await client.close()
    assert person.strip().endswith(JOHN_NOTE)
    assert await _family_notes(family_db) == JOHN_NOTE


async def test_note_text_is_shown_on_the_xml_backend(client):
    text = await format_family_detail(client, "default", "h_fa_smith")
    assert "John Smith" in text.split("Attached notes:\n")[1]
    assert "(N0001)" in text


@pytest.mark.parametrize(
    "text,shown", [("x" * 50, "x" * 50), ("x" * 51, "x" * 50 + "..."), ("", "")]
)
async def test_long_note_text_is_shortened(family_db, text, shown):
    _attach_note(family_db, text)
    assert await _family_notes(family_db) == f"- General: {shown} (N0009)"


async def test_privacy_hides_note_of_family_with_living_partner(family_db, monkeypatch):
    _attach_note(family_db, "Jane moved to Secretville")
    monkeypatch.setenv("GRAMPS_PRIVACY_MODE", "true")
    assert await _family_notes(family_db) == "- General: [Living] (N0009)"
    monkeypatch.setenv("GRAMPS_PRIVACY_MODE", "false")
    assert "Jane moved to Secretville" in await _family_notes(family_db)


async def test_privacy_keeps_notes_of_deceased_persons(family_db, monkeypatch):
    """Same rule as get_note: hidden only if every owner is living."""
    monkeypatch.setenv("GRAMPS_PRIVACY_MODE", "true")
    # Also attached to John, who is deceased
    assert await _family_notes(family_db) == JOHN_NOTE
    # Attached to a family without a living partner
    _attach_note(family_db, "Family bible", mother_handle=None)
    assert await _family_notes(family_db) == "- General: Family bible (N0009)"


@pytest.mark.parametrize(
    "number, shown", [(0, "Verheiratet:"), (1, "Unverheiratet:"), (3, "Unbekannt:")]
)
async def test_relationship_is_shown(family_db, number, shown):
    conn = sqlite3.connect(family_db)
    with conn:
        conn.execute(
            "UPDATE family SET json_data=json_set(json_data, '$.type.value', ?)",
            [number],
        )
    conn.close()
    client = GrampsSqliteClient(str(family_db), read_only=True)
    try:
        text = await format_family_detail(client, "default", "h_fa_smith")
    finally:
        await client.close()

    assert f"\n{shown}\n" in text


async def _detail(path, **changes) -> str:
    """Change JSON values of all families and return what get_family shows."""
    conn = sqlite3.connect(path)
    with conn:
        for json_path, value in changes.items():
            conn.execute(
                "UPDATE family SET json_data=json_set(json_data, ?, json(?))",
                ["$." + json_path.replace("__", "."), json.dumps(value)],
            )
    conn.close()
    client = GrampsSqliteClient(str(path), read_only=True)
    try:
        return await format_family_detail(client, "default", "h_fa_smith")
    finally:
        await client.close()


_OWN_TYPE = {"_class": "FamilyRelType", "value": 4, "string": "Secretly engaged"}


@pytest.mark.parametrize("partner", ["father_handle", "mother_handle"])
async def test_privacy_hides_relationship_of_living_couple(
    family_db, monkeypatch, partner
):
    # Jane is living, John is deceased
    changes = {"type": _OWN_TYPE, "father_handle": None, "mother_handle": None}
    changes[partner] = "h_pe_jane"
    monkeypatch.setenv("GRAMPS_PRIVACY_MODE", "true")
    text = await _detail(family_db, **changes)
    assert "Secretly" not in text
    assert "\n[Living]:\n" in text

    monkeypatch.setenv("GRAMPS_PRIVACY_MODE", "false")
    assert "\nSecretly engaged:\n" in await _detail(family_db)


async def test_privacy_keeps_relationship_of_deceased_couple(family_db, monkeypatch):
    monkeypatch.setenv("GRAMPS_PRIVACY_MODE", "true")
    text = await _detail(family_db, type=_OWN_TYPE, mother_handle=None)
    assert "\nSecretly engaged:\n" in text


async def test_privacy_hides_how_a_living_child_belongs_to_the_family(
    family_db, monkeypatch
):
    foster = {"_class": "ChildRefType", "value": 5, "string": ""}
    child = {"_class": "ChildRef", "ref": "h_pe_child", "frel": foster, "mrel": foster}
    monkeypatch.setenv("GRAMPS_PRIVACY_MODE", "true")
    assert "Foster" not in await _detail(family_db, child_ref_list=[child])

    monkeypatch.setenv("GRAMPS_PRIVACY_MODE", "false")
    assert "[Foster]" in await _detail(family_db)

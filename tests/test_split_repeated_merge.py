"""
Tests for split_person after several merges of the same person (issue #100).

The backup file keeps the records of merges that were already undone. Only the
newest record of each loser describes the person as it was last deleted.
"""

import json
import sqlite3
from typing import List

import pytest

from gramps_mcp.merge.backup import load_backups
from gramps_mcp.merge.operations import merge_persons, split_person

from .test_merge_duplicate_events import _add_person, _load, _make_db, _merge, _rows
from .test_merge_tools import _eref, _event, _insert_event

BIRTH = 12


@pytest.fixture
def backup(tmp_path) -> str:
    """Path of the merge backup file."""
    return str(tmp_path / "merge_backups.json")


def _edit(conn: sqlite3.Connection, table: str, handle: str, **fields) -> dict:
    """Change fields of a stored object and return its new JSON."""
    new = {**_load(conn, table, handle), **fields}
    conn.execute(
        f"UPDATE {table} SET json_data=? WHERE handle=?", (json.dumps(new), handle)
    )
    conn.commit()
    return new


def _merge_into(
    conn: sqlite3.Connection, winner: str, loser: str, backup: str
) -> List[str]:
    """Merge two persons and return the changes."""
    return merge_persons(conn, winner, loser, dry_run=False, backup_file=backup)


def _delete(conn: sqlite3.Connection, table: str, handle: str) -> None:
    """Delete an object the way Gramps does, together with its rows."""
    conn.execute(f"DELETE FROM {table} WHERE handle=?", (handle,))
    conn.execute("DELETE FROM reference WHERE obj_handle=?", (handle,))
    conn.commit()


class TestSamePair:
    """The same two persons are merged more than once."""

    def test_later_edits_are_restored(self, backup):
        """Every split returns person and event as before the last merge."""
        conn = _make_db({"e1": {}, "e2": {}})
        for number in range(3):
            person = _edit(conn, "person", "h_l", note_list=[f"n{number}"])
            event = _edit(conn, "event", "e2", note_list=[f"m{number}"])
            _merge(conn, backup)
            assert _load(conn, "event", "e2") is None

            messages = split_person(conn, "I_W", backup)

            assert _load(conn, "person", "h_l") == person
            assert _load(conn, "event", "e2") == event
            assert ("Person", "Note", f"n{number}") in _rows(conn, "h_l")
            assert ("Event", "Note", f"m{number}") in _rows(conn, "e2")
            assert "Splitting 1 person(s) from I_W..." in messages
            assert "Restored: 1/1 person(s)" in messages
            assert not any("already" in m for m in messages)
        assert len(load_backups(backup)) == 3

    def test_event_kept_by_the_second_merge(self, backup):
        """An event that still exists keeps its edits."""
        conn = _make_db({"e1": {}, "e2": {}})
        _merge(conn, backup)
        split_person(conn, "I_W", backup)
        event = _edit(conn, "event", "e2", description="x", place="p2")
        _merge(conn, backup)
        assert _load(conn, "event", "e2") == event

        messages = split_person(conn, "I_W", backup)

        assert _load(conn, "event", "e2") == event
        assert not any("E2" in m for m in messages)

    def test_event_no_longer_referenced(self, backup):
        """An event the person had given up before the last merge stays away."""
        conn = _make_db({"e1": {}, "e2": {}})
        _merge(conn, backup)
        split_person(conn, "I_W", backup)
        person = _edit(conn, "person", "h_l", event_ref_list=[])
        _delete(conn, "event", "e2")
        _merge(conn, backup)

        split_person(conn, "I_W", backup)

        assert _load(conn, "person", "h_l") == person
        assert _load(conn, "event", "e2") is None

    def test_records_of_earlier_versions(self, backup):
        """Records without events are superseded in the same way."""
        conn = _make_db({"e1": {}, "e2": {}})
        _merge(conn, backup)
        records = load_backups(backup)
        split_person(conn, "I_W", backup)
        person = _edit(conn, "person", "h_l", note_list=["n1"])
        _merge(conn, backup)
        records += load_backups(backup)[1:]
        del records[0]["events"]
        with open(backup, "w", encoding="utf-8") as f:
            json.dump(records, f)

        split_person(conn, "I_W", backup)

        assert _load(conn, "person", "h_l") == person
        assert _load(conn, "event", "e2") is not None


class TestSeveralPersons:
    """Records of other persons are in the same file."""

    def test_several_losers(self, backup):
        """Each loser is restored from its own newest record."""
        conn = _make_db({"e1": {}, "e2": {}, "e3": {}})
        _add_person(conn, "h_m", [_eref("e3")])
        conn.commit()
        _merge(conn, backup)
        split_person(conn, "I_W", backup)
        expected = {"h_l": _edit(conn, "person", "h_l", note_list=["n1"])}
        event = _edit(conn, "event", "e2", note_list=["m1"])
        expected["h_m"] = _load(conn, "person", "h_m")
        _merge_into(conn, "h_w", "h_m", backup)
        _merge(conn, backup)

        messages = split_person(conn, "I_W", backup)

        for handle, person in expected.items():
            assert _load(conn, "person", handle) == person
        assert _load(conn, "event", "e2") == event
        assert _load(conn, "event", "e3") is not None
        assert "Restored: 2/2 person(s)" in messages

    def test_chain(self, backup):
        """A into B into C is undone from the end, with the newest state of B."""
        conn = _make_db({"e1": {}, "e2": {}, "e3": {}})
        _add_person(conn, "h_m", [_eref("e3")])
        conn.commit()
        middle = _load(conn, "person", "h_m")
        _merge_into(conn, "h_l", "h_m", backup)
        _merge(conn, backup)
        split_person(conn, "I_W", backup)
        loser = _edit(conn, "person", "h_l", note_list=["n1"])
        _merge(conn, backup)

        split_person(conn, "I_W", backup)
        assert _load(conn, "person", "h_l") == loser
        assert _load(conn, "person", "h_m") is None
        split_person(conn, "I_L", backup)
        assert _load(conn, "person", "h_m") == middle
        assert _load(conn, "event", "e3") is not None

    def test_loser_was_merged_into_someone_else_later(self, backup):
        """The old record is not used; the message names the later winner."""
        conn = _make_db({"e1": {}, "e2": {}, "e3": {}})
        _add_person(conn, "h_x", [_eref("e3")])
        conn.commit()
        _merge(conn, backup)
        split_person(conn, "I_W", backup)
        person = _edit(conn, "person", "h_l", note_list=["n1"])
        event = _edit(conn, "event", "e2", note_list=["m1"])
        _merge_into(conn, "h_x", "h_l", backup)

        messages = split_person(conn, "I_W", backup)

        assert _load(conn, "person", "h_l") is None
        assert _load(conn, "event", "e2") is None
        assert any("I_L" in m and "later merged into I_X" in m for m in messages)
        assert "Restored: 0/1 person(s)" in messages

        assert "Restored: 1/1 person(s)" in split_person(conn, "I_X", backup)
        assert _load(conn, "person", "h_l") == person
        assert _load(conn, "event", "e2") == event
        messages = split_person(conn, "I_W", backup)
        assert any("already taken" in m for m in messages)


class TestSharedEvents:
    """One event is in the records of several merges."""

    def test_newest_version_is_restored(self, backup):
        """An older record of another loser does not bring back an old event."""
        conn = _make_db({"e1": {}, "e2": {}})
        _add_person(conn, "h_m", [])
        conn.commit()
        _merge(conn, backup)
        split_person(conn, "I_W", backup)
        _delete(conn, "person", "h_l")
        event = _edit(conn, "event", "e2", note_list=["m1"])
        _edit(conn, "person", "h_m", event_ref_list=[_eref("e2")])
        _merge_into(conn, "h_w", "h_m", backup)
        assert _load(conn, "event", "e2") is None

        messages = split_person(conn, "I_W", backup)

        assert "Restored: 2/2 person(s)" in messages
        assert _load(conn, "event", "e2") == event

    def test_event_deleted_by_a_later_merge_of_the_winner(self, backup):
        """An event the newest record only references comes from another one."""
        conn = _make_db({"e1": {}, "e2": {}, "e3": {"place": "p2"}})
        _add_person(conn, "h_x", [_eref("e3")])
        conn.commit()
        _merge(conn, backup)
        split_person(conn, "I_W", backup)
        event = _edit(conn, "event", "e2", place="p2")
        _merge(conn, backup)
        _merge_into(conn, "h_x", "h_w", backup)
        assert _load(conn, "event", "e2") is None

        messages = split_person(conn, "I_W", backup)

        assert _load(conn, "event", "e2") == event
        assert "Restored event: E2" in messages
        assert not any("not in the backup" in m for m in messages)
        split_person(conn, "I_X", backup)
        assert _load(conn, "event", "e2") == event

    def test_existing_event_is_not_overwritten(self, backup):
        """An event that exists again wins over every record."""
        conn = _make_db({"e1": {}, "e2": {}})
        _merge(conn, backup)
        split_person(conn, "I_W", backup)
        _merge(conn, backup)
        newer = _event("e2", "E2", BIRTH, 1851)
        _insert_event(conn, newer)
        conn.commit()
        messages = split_person(conn, "I_W", backup)
        assert _load(conn, "event", "e2") == newer
        assert "Event E2 already exists — not overwritten." in messages

    @pytest.mark.parametrize("second", ["h_w", "h_x"])
    def test_outdated_version_is_not_restored(self, backup, second):
        """An event deleted by hand is not replaced by a version from before."""
        conn = _make_db({"e1": {}, "e2": {}, "e3": {}})
        _add_person(conn, "h_x", [_eref("e3")])
        conn.commit()
        _merge(conn, backup)
        split_person(conn, "I_W", backup)
        _edit(conn, "event", "e2", place="p2", note_list=["m1"])
        person = _load(conn, "person", "h_l")
        _merge_into(conn, second, "h_l", backup)
        assert _load(conn, "event", "e2") is not None
        refs = _load(conn, "person", second)["event_ref_list"]
        kept = [ref for ref in refs if ref["ref"] != "e2"]
        _edit(conn, "person", second, event_ref_list=kept)
        _delete(conn, "event", "e2")

        messages = split_person(conn, f"I_{second[2:].upper()}", backup)

        assert _load(conn, "person", "h_l") == person
        assert _load(conn, "event", "e2") is None
        assert not any("Restored event" in m for m in messages)
        assert any("e2" in m and "not in the backup" in m for m in messages)

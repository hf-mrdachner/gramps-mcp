"""
Tests for restoring the events merge_persons deleted (issue #85).

The backup holds the deleted events, and split_person brings them back without
touching events that exist again. Records of earlier versions have no events.
"""

import json

import pytest

from gramps_mcp.merge.operations import load_backups, split_person

from .test_merge_duplicate_events import _load, _make_db, _merge, _rows
from .test_merge_tools import _event, _insert_event

BIRTH, OCCUPATION = 12, 37


@pytest.fixture
def backup(tmp_path) -> str:
    """Path of the merge backup file."""
    return str(tmp_path / "merge_backups.json")


class TestSplit:
    """Deleted events are in the backup and come back."""

    def test_event_is_restored(self, backup):
        """Event row, reference rows and the loser are as before the merge."""
        fields = {"description": "x", "note_list": ["n1"], "private": True}
        conn = _make_db({"e1": {}, "e2": fields})
        conn.execute("INSERT INTO reference VALUES ('e2', 'Event', 'n1', 'Note')")
        conn.execute("UPDATE event SET private=1 WHERE handle='e2'")
        conn.commit()
        query = "SELECT * FROM event WHERE handle='e2'"
        event = tuple(conn.execute(query).fetchone())
        rows, loser = _rows(conn, "e2"), _load(conn, "person", "h_l")
        original = _load(conn, "event", "e2")

        _merge(conn, backup)
        assert load_backups(backup)[0]["events"] == [original]
        messages = split_person(conn, "I_W", backup)

        assert tuple(conn.execute(query).fetchone()) == event
        assert _rows(conn, "e2") == rows
        assert _load(conn, "person", "h_l") == loser
        assert "Restored event: E2" in messages

    def test_existing_event_is_not_overwritten(self, backup):
        """An event that exists again is newer than the backup."""
        conn = _make_db({"e1": {}, "e2": {}})
        _merge(conn, backup)
        newer = _event("e2", "E2", BIRTH, 1851)
        _insert_event(conn, newer)
        conn.commit()
        messages = split_person(conn, "I_W", backup)
        assert _load(conn, "event", "e2") == newer
        assert _rows(conn, "e2") == []
        assert any("E2 already exists" in m for m in messages)

    def test_reused_gramps_id_is_reported(self, backup):
        """The ID of a deleted event may have been given to a new one."""
        conn = _make_db({"e1": {}, "e2": {}})
        _merge(conn, backup)
        _insert_event(conn, _event("e9", "E2", OCCUPATION, 1870))
        conn.commit()
        messages = split_person(conn, "I_W", backup)
        assert _load(conn, "event", "e2")["gramps_id"] == "E2"
        assert any("E2" in m and "another event" in m for m in messages)

    @pytest.mark.parametrize("events", ["missing", None, []])
    def test_record_without_events(self, backup, events):
        """Older records restore the person and name what is missing."""
        conn = _make_db({"e1": {}, "e2": {}})
        loser = _load(conn, "person", "h_l")
        _merge(conn, backup)
        record = load_backups(backup)[0]
        record["events"] = events
        if events == "missing":
            del record["events"]
        with open(backup, "w", encoding="utf-8") as f:
            json.dump([record], f)

        messages = split_person(conn, "I_W", backup)
        assert _load(conn, "person", "h_l") == loser
        assert any("e2" in m and "not in the backup" in m for m in messages)

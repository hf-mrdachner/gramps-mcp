"""
Tests for delete_object tool — cascade delete with dry-run support.
Uses fresh in-memory SQLite DBs (session-scoped fixture would be mutated).
"""

import json
import sqlite3

import pytest
from gramps_schema import SCHEMA as _SCHEMA

from gramps_mcp._gramps_sqlite import GrampsSqliteDB


def _make_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(_SCHEMA)
    return conn


def _insert(conn, table, handle, gramps_id, data, **extra):
    data = {"handle": handle, "gramps_id": gramps_id, **data}
    cols = ["handle", "gramps_id", "json_data"] + list(extra.keys())
    vals = [handle, gramps_id, json.dumps(data)] + list(extra.values())
    ph = ",".join("?" * len(cols))
    conn.execute(f"INSERT INTO {table} ({','.join(cols)}) VALUES ({ph})", vals)
    conn.commit()


# ---------------------------------------------------------------------------
# Label tests
# ---------------------------------------------------------------------------


class TestLabel:
    def test_person_label(self):
        from gramps_mcp.tools._delete_labels import object_label

        conn = _make_conn()
        _insert(
            conn,
            "person",
            "h_john",
            "I0001",
            {
                "_class": "Person",
                "primary_name": {
                    "_class": "Name",
                    "first_name": "John",
                    "surname_list": [{"_class": "Surname", "surname": "Smith"}],
                },
            },
        )
        assert object_label(conn, "person", "h_john") == "John Smith (I0001)"

    def test_event_label_with_year(self):
        from gramps_mcp.tools._delete_labels import object_label

        conn = _make_conn()
        _insert(
            conn,
            "event",
            "h_ev",
            "E0001",
            {
                "_class": "Event",
                "type": {"_class": "EventType", "value": 12, "string": ""},
                "date": {"_class": "Date", "dateval": [15, 6, 1950, False]},
            },
        )
        label = object_label(conn, "event", "h_ev")
        assert "1950" in label
        assert "Birth" in label

    def test_place_label(self):
        from gramps_mcp.tools._delete_labels import object_label

        conn = _make_conn()
        _insert(
            conn,
            "place",
            "h_pl",
            "P0001",
            {
                "_class": "Place",
                "title": "Berlin, Germany",
            },
        )
        assert object_label(conn, "place", "h_pl") == "Berlin, Germany (P0001)"

    def test_unknown_handle_returns_handle(self):
        from gramps_mcp.tools._delete_labels import object_label

        conn = _make_conn()
        assert object_label(conn, "person", "nonexistent") == "nonexistent"

    def test_tag_label(self):
        from gramps_mcp.tools._delete_labels import object_label

        conn = _make_conn()
        conn.execute(
            "INSERT INTO tag (handle, json_data, name) VALUES (?, ?, ?)",
            ("h_tag", json.dumps({"handle": "h_tag", "name": "Bookmark"}), "Bookmark"),
        )
        conn.commit()
        assert object_label(conn, "tag", "h_tag") == "Bookmark"


# ---------------------------------------------------------------------------
# find_references tests
# ---------------------------------------------------------------------------


class TestFindReferences:
    def test_finds_father_handle_in_family(self):
        from gramps_mcp.tools._delete_plan import find_references

        conn = _make_conn()
        _insert(
            conn,
            "family",
            "h_fam",
            "F0001",
            {
                "_class": "Family",
                "father_handle": "h_john",
                "mother_handle": None,
                "child_ref_list": [],
            },
        )
        refs = find_references(conn, "person", "h_john")
        assert any(
            obj_type == "family" and obj_handle == "h_fam"
            for obj_type, obj_handle, _ in refs
        )

    def test_does_not_return_self(self):
        from gramps_mcp.tools._delete_plan import find_references

        conn = _make_conn()
        _insert(
            conn,
            "person",
            "h_john",
            "I0001",
            {
                "_class": "Person",
                "primary_name": {"first_name": "John", "surname_list": []},
                "event_ref_list": [{"_class": "EventRef", "ref": "h_ev"}],
            },
        )
        refs = find_references(conn, "person", "h_john")
        assert not any(h == "h_john" for _, h, _ in refs)

    def test_no_references_returns_empty(self):
        from gramps_mcp.tools._delete_plan import find_references

        conn = _make_conn()
        assert find_references(conn, "person", "handle_nobody_knows") == []


# ---------------------------------------------------------------------------
# remove_references tests
# ---------------------------------------------------------------------------


class TestRemoveHandleFromJson:
    def test_removes_father_handle(self):
        from gramps_mcp.tools._delete_unlink import remove_references

        data = {
            "_class": "Family",
            "father_handle": "h_john",
            "mother_handle": "h_jane",
        }
        updated, affected = remove_references(data, "person", "h_john")
        assert updated["father_handle"] is None
        assert updated["mother_handle"] == "h_jane"
        assert "father_handle" in [removal.field for removal in affected]

    def test_removes_from_event_ref_list(self):
        from gramps_mcp.tools._delete_unlink import remove_references

        data = {
            "_class": "Person",
            "event_ref_list": [
                {"_class": "EventRef", "ref": "h_ev1"},
                {"_class": "EventRef", "ref": "h_ev2"},
            ],
        }
        updated, affected = remove_references(data, "event", "h_ev1")
        assert len(updated["event_ref_list"]) == 1
        assert updated["event_ref_list"][0]["ref"] == "h_ev2"
        assert "event_ref_list" in [removal.field for removal in affected]

    def test_removes_from_plain_note_list(self):
        from gramps_mcp.tools._delete_unlink import remove_references

        data = {"note_list": ["h_note1", "h_note2"]}
        updated, affected = remove_references(data, "note", "h_note1")
        assert updated["note_list"] == ["h_note2"]
        assert "note_list" in [removal.field for removal in affected]

    def test_no_match_returns_empty_affected(self):
        from gramps_mcp.tools._delete_unlink import remove_references

        data = {"father_handle": "someone_else", "note_list": ["h_other"]}
        updated, affected = remove_references(data, "person", "h_john")
        assert affected == []
        assert updated == data

    def test_removes_family_handle_from_person(self):
        from gramps_mcp.tools._delete_unlink import remove_references

        data = {
            "_class": "Person",
            "family_list": ["h_fam1", "h_fam2"],
            "parent_family_list": ["h_fam_parent"],
        }
        updated, affected = remove_references(data, "family", "h_fam1")
        assert updated["family_list"] == ["h_fam2"]
        assert "family_list" in [removal.field for removal in affected]
        assert updated["parent_family_list"] == ["h_fam_parent"]


# ---------------------------------------------------------------------------
# cascade_plan tests
# ---------------------------------------------------------------------------


class TestCascadePlan:
    def _setup_person_with_events(self):
        """Person with two events, each owned exclusively by that person."""
        conn = _make_conn()
        _insert(
            conn,
            "event",
            "h_ev_birth",
            "E0001",
            {
                "_class": "Event",
                "type": {"_class": "EventType", "value": 12, "string": ""},
                "date": {"_class": "Date", "dateval": [1, 1, 1950, False]},
            },
        )
        _insert(
            conn,
            "event",
            "h_ev_death",
            "E0002",
            {
                "_class": "Event",
                "type": {"_class": "EventType", "value": 13, "string": ""},
                "date": {"_class": "Date", "dateval": [1, 1, 2020, False]},
            },
        )
        _insert(
            conn,
            "person",
            "h_john",
            "I0001",
            {
                "_class": "Person",
                "primary_name": {
                    "first_name": "John",
                    "surname_list": [{"surname": "Smith"}],
                },
                "event_ref_list": [
                    {"_class": "EventRef", "ref": "h_ev_birth"},
                    {"_class": "EventRef", "ref": "h_ev_death"},
                ],
            },
        )
        return conn

    def test_plan_includes_primary_object(self):
        from gramps_mcp.tools._delete_plan import cascade_plan

        conn = self._setup_person_with_events()
        plan = cascade_plan(conn, "person", "h_john")
        handles = [e.handle for e in plan.to_delete]
        assert "h_john" in handles

    def test_plan_cascades_orphaned_events(self):
        from gramps_mcp.tools._delete_plan import cascade_plan

        conn = self._setup_person_with_events()
        plan = cascade_plan(conn, "person", "h_john")
        handles = [e.handle for e in plan.to_delete]
        assert "h_ev_birth" in handles
        assert "h_ev_death" in handles

    def test_shared_event_not_cascaded(self):
        """Event referenced by two persons must NOT appear in to_delete."""
        from gramps_mcp.tools._delete_plan import cascade_plan

        conn = _make_conn()
        _insert(
            conn,
            "event",
            "h_ev_shared",
            "E0001",
            {
                "_class": "Event",
                "type": {"_class": "EventType", "value": 1, "string": ""},
                "date": {"_class": "Date", "dateval": [1, 1, 1975, False]},
            },
        )
        _insert(
            conn,
            "person",
            "h_john",
            "I0001",
            {
                "_class": "Person",
                "primary_name": {"first_name": "John", "surname_list": []},
                "event_ref_list": [{"_class": "EventRef", "ref": "h_ev_shared"}],
            },
        )
        _insert(
            conn,
            "person",
            "h_jane",
            "I0002",
            {
                "_class": "Person",
                "primary_name": {"first_name": "Jane", "surname_list": []},
                "event_ref_list": [{"_class": "EventRef", "ref": "h_ev_shared"}],
            },
        )
        plan = cascade_plan(conn, "person", "h_john")
        handles = [e.handle for e in plan.to_delete]
        assert "h_ev_shared" not in handles

    def test_plan_records_family_unlink(self):
        """Person who is father in a family: family appears in to_unlink."""
        from gramps_mcp.tools._delete_plan import cascade_plan

        conn = _make_conn()
        _insert(
            conn,
            "person",
            "h_john",
            "I0001",
            {
                "_class": "Person",
                "primary_name": {"first_name": "John", "surname_list": []},
                "event_ref_list": [],
            },
        )
        _insert(
            conn,
            "family",
            "h_fam",
            "F0001",
            {
                "_class": "Family",
                "father_handle": "h_john",
                "mother_handle": None,
                "child_ref_list": [],
                "event_ref_list": [],
            },
            father_handle="h_john",
        )
        plan = cascade_plan(conn, "person", "h_john")
        unlink_handles = [e.handle for e in plan.to_unlink]
        assert "h_fam" in unlink_handles

    def test_dry_run_does_not_modify_db(self):
        from gramps_mcp.tools._delete_plan import cascade_plan

        conn = self._setup_person_with_events()
        cascade_plan(conn, "person", "h_john")
        row = conn.execute("SELECT handle FROM person WHERE handle='h_john'").fetchone()
        assert row is not None


# ---------------------------------------------------------------------------
# _execute_cascade tests
# ---------------------------------------------------------------------------


class TestExecuteCascade:
    def _setup(self):
        conn = _make_conn()
        _insert(
            conn,
            "event",
            "h_ev_birth",
            "E0001",
            {
                "_class": "Event",
                "type": {"_class": "EventType", "value": 12, "string": ""},
                "date": {"_class": "Date", "dateval": [1, 1, 1950, False]},
            },
        )
        _insert(
            conn,
            "person",
            "h_john",
            "I0001",
            {
                "_class": "Person",
                "primary_name": {"first_name": "John", "surname_list": []},
                "event_ref_list": [{"_class": "EventRef", "ref": "h_ev_birth"}],
            },
        )
        _insert(
            conn,
            "family",
            "h_fam",
            "F0001",
            {
                "_class": "Family",
                "father_handle": "h_john",
                "mother_handle": None,
                "child_ref_list": [],
                "event_ref_list": [],
            },
            father_handle="h_john",
        )
        return conn

    def test_person_row_deleted(self):
        from gramps_mcp.tools._delete_plan import cascade_plan
        from gramps_mcp.tools.delete import _execute_cascade

        conn = self._setup()
        plan = cascade_plan(conn, "person", "h_john")
        _execute_cascade(conn, plan)
        row = conn.execute("SELECT handle FROM person WHERE handle='h_john'").fetchone()
        assert row is None

    def test_orphaned_event_deleted(self):
        from gramps_mcp.tools._delete_plan import cascade_plan
        from gramps_mcp.tools.delete import _execute_cascade

        conn = self._setup()
        plan = cascade_plan(conn, "person", "h_john")
        _execute_cascade(conn, plan)
        row = conn.execute(
            "SELECT handle FROM event WHERE handle='h_ev_birth'"
        ).fetchone()
        assert row is None

    def test_family_father_handle_nulled(self):
        from gramps_mcp.tools._delete_plan import cascade_plan
        from gramps_mcp.tools.delete import _execute_cascade

        conn = self._setup()
        plan = cascade_plan(conn, "person", "h_john")
        _execute_cascade(conn, plan)
        row = conn.execute(
            "SELECT json_data FROM family WHERE handle='h_fam'"
        ).fetchone()
        fam_data = json.loads(row[0])
        assert fam_data.get("father_handle") is None

    def test_rollback_on_error_leaves_db_unchanged(self):
        """If a write fails mid-transaction, no partial changes should persist."""
        from gramps_mcp.tools._delete_plan import cascade_plan
        from gramps_mcp.tools.delete import _execute_cascade

        conn = self._setup()
        plan = cascade_plan(conn, "person", "h_john")

        # Install a trigger that raises on DELETE from the event table
        conn.execute(
            "CREATE TRIGGER no_event_delete BEFORE DELETE ON event "
            "BEGIN SELECT RAISE(ABORT, 'blocked for test'); END"
        )
        with pytest.raises(Exception):
            _execute_cascade(conn, plan)

        conn.execute("DROP TRIGGER no_event_delete")
        # Person must still exist — transaction was rolled back
        row = conn.execute("SELECT handle FROM person WHERE handle='h_john'").fetchone()
        assert row is not None

    def test_shared_event_survives(self):
        from gramps_mcp.tools._delete_plan import cascade_plan
        from gramps_mcp.tools.delete import _execute_cascade

        conn = _make_conn()
        _insert(
            conn,
            "event",
            "h_ev_shared",
            "E0001",
            {
                "_class": "Event",
                "type": {"_class": "EventType", "value": 1, "string": ""},
                "date": {},
            },
        )
        _insert(
            conn,
            "person",
            "h_john",
            "I0001",
            {
                "_class": "Person",
                "primary_name": {"first_name": "John", "surname_list": []},
                "event_ref_list": [{"_class": "EventRef", "ref": "h_ev_shared"}],
            },
        )
        _insert(
            conn,
            "person",
            "h_jane",
            "I0002",
            {
                "_class": "Person",
                "primary_name": {"first_name": "Jane", "surname_list": []},
                "event_ref_list": [{"_class": "EventRef", "ref": "h_ev_shared"}],
            },
        )
        plan = cascade_plan(conn, "person", "h_john")
        _execute_cascade(conn, plan)
        row = conn.execute(
            "SELECT handle FROM event WHERE handle='h_ev_shared'"
        ).fetchone()
        assert row is not None


# ---------------------------------------------------------------------------
# Full tool tests
# ---------------------------------------------------------------------------


class TestDeleteObjectTool:
    def _make_db(self):
        conn = _make_conn()
        _insert(
            conn,
            "event",
            "h_ev_birth",
            "E0001",
            {
                "_class": "Event",
                "type": {"_class": "EventType", "value": 12, "string": ""},
                "date": {"_class": "Date", "dateval": [1, 1, 1950, False]},
            },
        )
        _insert(
            conn,
            "person",
            "h_john",
            "I0001",
            {
                "_class": "Person",
                "primary_name": {
                    "first_name": "John",
                    "surname_list": [{"surname": "Smith"}],
                },
                "event_ref_list": [{"_class": "EventRef", "ref": "h_ev_birth"}],
            },
        )
        db = GrampsSqliteDB(conn=conn, db_path=":memory:", read_only=False)
        return db, conn

    def test_dry_run_returns_would_delete(self):
        import asyncio

        from gramps_mcp.tools.delete import _delete_object_core as delete_object_tool

        db, conn = self._make_db()
        result = asyncio.run(
            delete_object_tool("person", "h_john", confirmed=False, db=db)
        )
        data = json.loads(result)
        assert "would_delete" in data
        assert "summary" in data
        handles = [e["handle"] for e in data["would_delete"]]
        assert "h_john" in handles

    def test_dry_run_does_not_delete(self):
        import asyncio

        from gramps_mcp.tools.delete import _delete_object_core as delete_object_tool

        db, conn = self._make_db()
        asyncio.run(delete_object_tool("person", "h_john", confirmed=False, db=db))
        row = conn.execute("SELECT handle FROM person WHERE handle='h_john'").fetchone()
        assert row is not None

    def test_confirmed_deletes_person(self):
        import asyncio

        from gramps_mcp.tools.delete import _delete_object_core as delete_object_tool

        db, conn = self._make_db()
        result = asyncio.run(
            delete_object_tool("person", "h_john", confirmed=True, db=db)
        )
        data = json.loads(result)
        assert "deleted" in data
        row = conn.execute("SELECT handle FROM person WHERE handle='h_john'").fetchone()
        assert row is None

    def test_unknown_handle_raises(self):
        import asyncio

        from gramps_mcp.client import GrampsAPIError
        from gramps_mcp.tools.delete import _delete_object_core as delete_object_tool

        db, _ = self._make_db()
        with pytest.raises(GrampsAPIError, match="not found"):
            asyncio.run(
                delete_object_tool("person", "no_such_handle", confirmed=False, db=db)
            )

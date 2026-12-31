"""
Tests for changes that another program commits just before a merge or split.

The write lock is taken before anything is read, so that no such change is
overwritten, and it is always released.
"""

import json
import sqlite3
from typing import Callable, List

import pytest

from gramps_mcp.client import get_client
from gramps_mcp.merge.operations import SelfMergeError, merge_persons, split_person
from gramps_mcp.tools.merge_persons import merge_persons_tool, split_person_tool

from .conftest import _reset_client_singletons
from .conftest_sqlite import write_fixture_db
from .test_merge_families import _add_family, _load
from .test_merge_tools import _cref, _insert_person, _person

MERGE = {"winner_id": "I_W", "loser_id": "I_L", "dry_run": False}
SPLIT = {"gramps_id": "I_W"}


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    """Temporary SQLite file, set as active database."""
    path = tmp_path / "sqlite.db"
    write_fixture_db(path)
    _reset_client_singletons()
    monkeypatch.setenv("GRAMPS_DB_PATH", str(path))
    yield path
    _reset_client_singletons()


@pytest.fixture(params=["wal", "delete"])
def conn(db_path, request):
    """Connection of the tools, with h_w, h_l, a friend h_x and a family."""
    connection = get_client()._db._conn
    connection.execute("PRAGMA busy_timeout=20")
    mode = connection.execute(f"PRAGMA journal_mode={request.param}").fetchone()[0]
    assert mode == request.param
    for name in "wlx":
        person = _person(f"h_{name}", f"I_{name.upper()}", "Hans", "Meyer", 1, [])
        if name == "l":
            person["family_list"] = ["f1"]
        if name == "x":
            person["person_ref_list"] = [{"_class": "PersonRef", "ref": "h_l"}]
        _insert_person(connection, "Hans", "Meyer", 1, person)
    _add_family(connection, "f1", father_handle="h_l")
    return connection


@pytest.fixture
def other(db_path):
    """Second connection that stands for another program; it never waits."""
    connection = sqlite3.connect(db_path, isolation_level=None, timeout=0)
    connection.row_factory = sqlite3.Row
    yield connection
    connection.close()


@pytest.fixture
def backup(db_path):
    """Path of the backup file."""
    return str(db_path.parent / "merge_backups.json")


def _before_lock(conn: sqlite3.Connection, action: Callable[[], None]) -> List[str]:
    """
    Run an action right before the connection starts its next transaction.

    Args:
        conn: Connection of the tools.
        action: Change that the other program commits.

    Returns:
        List that receives the statement the action ran before.
    """
    done: List[str] = []

    def callback(statement: str) -> None:
        # Reason: sqlite3 starts a transaction with BEGIN on its own, too.
        if statement.startswith("BEGIN") and not done:
            done.append(statement)
            action()

    conn.set_trace_callback(callback)
    return done


def _edit(other: sqlite3.Connection, table: str, handle: str, **fields) -> None:
    """Change fields of an object and commit."""
    data = json.dumps({**_load(other, table, handle), **fields})
    other.execute(f"UPDATE {table} SET json_data=? WHERE handle=?", (data, handle))


class TestConcurrentChanges:
    """What the other program commits before the lock is part of the result."""

    async def test_child_added_to_the_family(self, conn, other):
        """The merge keeps the new child."""
        done = _before_lock(
            conn, lambda: _edit(other, "family", "f1", child_ref_list=[_cref("h_x")])
        )
        assert (await merge_persons_tool(MERGE))[0].text.startswith("Merged")
        family = _load(other, "family", "f1")
        assert done
        assert family["father_handle"] == "h_w"
        assert family["child_ref_list"] == [_cref("h_x")]

    @pytest.mark.parametrize("handle", ["h_w", "h_l", "h_x"])
    async def test_note_added_to_a_person(self, conn, other, handle):
        """Winner, loser and a person who refers to the loser keep the note."""
        done = _before_lock(
            conn, lambda: _edit(other, "person", handle, note_list=["n_new"])
        )
        assert (await merge_persons_tool(MERGE))[0].text.startswith("Merged")
        assert done
        kept = "h_x" if handle == "h_x" else "h_w"
        assert _load(other, "person", kept)["note_list"] == ["n_new"]

    @pytest.mark.parametrize("name", ["w", "l"])
    async def test_person_deleted(self, conn, other, name):
        """The remaining person is not touched."""
        rows = other.execute("SELECT COUNT(*) FROM person").fetchone()[0]
        done = _before_lock(
            conn,
            lambda: other.execute("DELETE FROM person WHERE handle=?", (f"h_{name}",)),
        )
        text = (await merge_persons_tool(MERGE))[0].text
        assert done
        assert text == f"Person not found: I_{name.upper()}"
        left = other.execute("SELECT COUNT(*) FROM person").fetchone()[0]
        assert left == rows - 1
        assert not conn.in_transaction

    async def test_split_finds_the_person_again(self, conn, other):
        """A person who was recreated meanwhile is skipped, not an error."""
        person = _load(conn, "person", "h_l")
        await merge_persons_tool(MERGE)
        done = _before_lock(
            conn, lambda: _insert_person(other, "Hans", "Meyer", 1, person)
        )
        text = (await split_person_tool(SPLIT))[0].text
        assert done
        assert "already taken" in text
        assert "Restored: 0/1" in text
        assert not conn.in_transaction


class TestLockIsReleased:
    """No path leaves a transaction open or ends one of the caller."""

    def test_dry_run_starts_no_transaction(self, conn, other):
        """A preview neither takes the lock nor waits for one."""
        done = _before_lock(conn, lambda: None)
        other.execute("BEGIN IMMEDIATE")
        assert merge_persons(conn, "h_w", "h_l", dry_run=True)
        assert done == []

    @pytest.mark.parametrize(
        "loser, error", [("h_w", SelfMergeError), ("h_missing", TypeError)]
    )
    def test_error_while_reading(self, conn, other, loser, error):
        """The other program can write after a refused merge."""
        with pytest.raises(error):
            merge_persons(conn, "h_w", loser, dry_run=False)
        assert not conn.in_transaction
        other.execute("BEGIN IMMEDIATE")

    def test_split_without_a_record(self, conn, other, backup):
        """An early return releases the lock as well."""
        assert "No merge backup found" in split_person(conn, "I_W", backup)[0]
        assert not conn.in_transaction
        other.execute("BEGIN IMMEDIATE")

    def test_transaction_of_the_caller(self, conn, backup):
        """An open transaction survives a refused merge and an empty split."""
        conn.execute("UPDATE person SET surname='Changed' WHERE handle='h_x'")
        with pytest.raises(SelfMergeError):
            merge_persons(conn, "h_w", "h_w", dry_run=False)
        split_person(conn, "I_W", backup)
        assert conn.in_transaction
        row = conn.execute("SELECT surname FROM person WHERE handle='h_x'").fetchone()
        assert row["surname"] == "Changed"
        merge_persons(conn, "h_w", "h_l", dry_run=False)
        assert not conn.in_transaction

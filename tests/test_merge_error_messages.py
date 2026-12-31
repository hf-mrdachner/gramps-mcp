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
Tests for the messages of the merge tools in foreseeable failures (issue #105).

A damaged backup file, a database locked by another program and text that
cannot be stored must be explained, and nothing may be changed in any of them.
"""

import json
import os
import sqlite3
import sys
from contextlib import contextmanager
from typing import Iterator

import pytest

from gramps_mcp.client import GrampsAPIError, get_client
from gramps_mcp.merge.backup import MergeBackupError, load_backups
from gramps_mcp.merge.operations import merge_persons
from gramps_mcp.tools.database import open_database_tool
from gramps_mcp.tools.merge_persons import (
    find_duplicate_persons_tool,
    merge_persons_tool,
    split_person_tool,
)

from .conftest import _reset_client_singletons
from .conftest_sqlite import write_fixture_db

MERGE = {"winner_id": "I0001", "loser_id": "I0002", "dry_run": False}
SPLIT = {"gramps_id": "I0001"}

# The deferred constraint is checked by COMMIT, not by the DELETE statement
COMMIT_FAILS = """
CREATE TABLE pin (
    handle TEXT REFERENCES person(handle) DEFERRABLE INITIALLY DEFERRED
);
INSERT INTO pin VALUES ('h_pe_jane');
"""


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    """Temporary SQLite file with synthetic persons, set as active database."""
    path = tmp_path / "sqlite.db"
    write_fixture_db(path)
    _reset_client_singletons()
    monkeypatch.setenv("GRAMPS_DB_PATH", str(path))
    yield path
    _reset_client_singletons()


@pytest.fixture
def conn(db_path):
    """Connection of the tools, which gives up on a lock quickly."""
    connection = get_client()._db._conn
    connection.execute("PRAGMA busy_timeout=20")
    return connection


@pytest.fixture
def backup(db_path):
    """Path of the backup file, which does not exist yet."""
    return db_path.parent / "merge_backups.json"


@pytest.fixture
def other(db_path):
    """Second connection that stands for another program."""
    connection = sqlite3.connect(db_path, isolation_level=None)
    yield connection
    connection.close()


def _dump(connection: sqlite3.Connection) -> list:
    """Return the full content of a database."""
    return list(connection.iterdump())


def _use_rollback_journal(connection: sqlite3.Connection) -> None:
    """Switch to the journal mode of Gramps, in which readers block a commit."""
    mode = connection.execute("PRAGMA journal_mode=DELETE").fetchone()[0]
    assert mode == "delete"


@contextmanager
def _backup_in_use_at_commit(conn: sqlite3.Connection, backup) -> Iterator[None]:
    """Open the new backup file like another program as soon as COMMIT runs."""
    opened = []

    def open_backup(statement: str) -> None:
        if statement == "COMMIT":
            opened.append(open(backup, encoding="utf-8"))

    conn.set_trace_callback(open_backup)
    try:
        yield
    finally:
        conn.set_trace_callback(None)
        for file in opened:
            file.close()


def _assert_locked(result) -> None:
    """Check the message for a locked database."""
    text = result[0].text
    assert text.startswith("Error: Nothing was changed")
    assert "locked by another program" in text
    assert "Gramps Desktop" in text


class TestSplitWithDamagedBackup:
    """split_person explains which file is damaged and changes nothing."""

    @pytest.mark.parametrize(
        "content",
        [
            b"",
            b'[{"winner_id": "I0001", "lo',
            b'["\xff"]',
            b'{"winner_id": "I0001"}',
            b"null",
            b'["I0001"]',
            b'[{"winner_id": "I0001"}]',
            b'[{"winner_id": "I0001", "loser_id": "I9", "winner_handle": "w",'
            b' "loser_handle": ["l"], "loser_json": {}}]',
            b'[{"winner_id": "I0001", "loser_id": "I9", "winner_handle": "w",'
            b' "loser_handle": "l", "loser_json": "text"}]',
            b'[{"winner_id": "I0001", "loser_id": "I9", "winner_handle": "w",'
            b' "loser_handle": "l", "loser_json": {}, "events": [{}]}]',
            b'[{"winner_id": "I0001", "loser_id": "I9", "winner_handle": "w",'
            b' "loser_handle": "l", "loser_json": {}, "events": 1}]',
        ],
    )
    async def test_message(self, conn, backup, content):
        """The file is named and kept, and the message says what to do."""
        backup.write_bytes(content)
        before = _dump(conn)

        text = (await split_person_tool(SPLIT))[0].text

        assert text.startswith("Error: Nothing was changed")
        assert str(backup) in text
        assert "Repair it" in text
        assert backup.read_bytes() == content
        assert _dump(conn) == before
        assert not conn.in_transaction

    async def test_directory_in_place_of_file(self, conn, backup):
        """An operating system error is reported in the same way."""
        backup.mkdir()
        text = (await split_person_tool(SPLIT))[0].text
        assert text.startswith("Error: Nothing was changed")
        assert str(backup) in text


async def test_merge_with_damaged_note(conn):
    """A note that links to the loser but cannot be read is named."""
    conn.execute(
        "INSERT INTO note (handle, gramps_id, json_data) VALUES ('n1', 'N1', ?)",
        ('{"x": "gramps://Person/handle/h_pe_jane"',),
    )
    conn.commit()
    before = _dump(conn)
    text = (await merge_persons_tool(MERGE))[0].text
    assert text.startswith("Error: Nothing was changed: the data of note N1 is damaged")
    assert _dump(conn) == before


class TestLockedDatabase:
    """A lock held by another program is explained and leaves no trace."""

    @pytest.mark.parametrize("earlier", [False, True])
    async def test_merge_first_write(self, conn, other, backup, earlier):
        """The merge is refused, and works once the lock is gone."""
        if earlier:
            backup.write_text("[ ]", encoding="utf-8")
        before = _dump(conn)
        other.execute("BEGIN IMMEDIATE")

        _assert_locked(await merge_persons_tool(MERGE))

        assert not conn.in_transaction
        assert backup.exists() == earlier
        if earlier:
            assert backup.read_text(encoding="utf-8") == "[ ]"
        other.execute("ROLLBACK")
        assert _dump(conn) == before
        assert (await merge_persons_tool(MERGE))[0].text.startswith("Merged")

    async def test_merge_commit(self, conn, other, backup):
        """A reader blocks only the commit, after the backup was written."""
        _use_rollback_journal(conn)
        before = _dump(conn)
        other.execute("BEGIN")
        other.execute("SELECT * FROM person").fetchone()

        _assert_locked(await merge_persons_tool(MERGE))

        assert not conn.in_transaction
        assert load_backups(str(backup)) == []
        other.execute("ROLLBACK")
        assert _dump(conn) == before
        assert (await merge_persons_tool(MERGE))[0].text.startswith("Merged")
        assert len(load_backups(str(backup))) == 1

    @pytest.mark.parametrize("lock", ["BEGIN IMMEDIATE", "BEGIN"])
    async def test_split(self, conn, other, backup, lock):
        """split_person restores nothing at the first write or at the commit."""
        await merge_persons_tool(MERGE)
        _use_rollback_journal(conn)
        before, content = _dump(conn), backup.read_bytes()
        other.execute(lock)
        other.execute("SELECT * FROM person").fetchone()

        _assert_locked(await split_person_tool(SPLIT))

        assert not conn.in_transaction
        assert backup.read_bytes() == content
        other.execute("ROLLBACK")
        assert _dump(conn) == before
        assert "Restored: 1/1" in (await split_person_tool(SPLIT))[0].text

    @pytest.mark.parametrize(
        "tool, arguments",
        [
            (merge_persons_tool, MERGE),
            (merge_persons_tool, {**MERGE, "dry_run": True}),
            (split_person_tool, SPLIT),
            (find_duplicate_persons_tool, {}),
        ],
    )
    async def test_read(self, conn, other, backup, tool, arguments):
        """An exclusive lock blocks even the first read."""
        backup.write_text("[]", encoding="utf-8")
        _use_rollback_journal(conn)
        other.execute("BEGIN EXCLUSIVE")
        _assert_locked(await tool(arguments))
        assert backup.read_text(encoding="utf-8") == "[]"

    @pytest.mark.parametrize(
        "tool, arguments", [(merge_persons_tool, MERGE), (split_person_tool, SPLIT)]
    )
    async def test_open(self, db_path, other, tool, arguments):
        """The database may be locked when the tool opens it."""
        other.execute("BEGIN IMMEDIATE")
        _assert_locked(await tool(arguments))
        other.execute("ROLLBACK")
        assert "locked" not in (await tool(arguments))[0].text

    @pytest.mark.parametrize(
        "tool, arguments", [(merge_persons_tool, MERGE), (split_person_tool, SPLIT)]
    )
    async def test_lock_file_of_gramps(self, db_path, backup, tool, arguments):
        """Gramps Desktop marks an open tree with a lock file."""
        lock_file = db_path.parent / "lock"
        lock_file.write_text("somebody@host", encoding="utf-8")
        backup.write_text("[]", encoding="utf-8")

        text = (await tool(arguments))[0].text

        assert text.startswith("Error: Nothing was changed")
        assert "Gramps Desktop" in text
        assert backup.read_text(encoding="utf-8") == "[]"
        preview = await merge_persons_tool({**MERGE, "dry_run": True})
        assert preview[0].text.startswith("Would merge")

        assert f"call open_database with the path {db_path} " in text
        lock_file.unlink()
        await open_database_tool({"path": str(db_path)})
        assert (await merge_persons_tool(MERGE))[0].text.startswith("Merged")
        assert "Restored: 1/1" in (await split_person_tool(SPLIT))[0].text

    async def test_other_read_only_messages(self, db_path):
        """Opening and writing name a tool that exists, too."""
        (db_path.parent / "lock").write_text("somebody@host", encoding="utf-8")
        advice = f"call open_database with the path {db_path}"

        opened = await open_database_tool({"path": str(db_path)})

        assert advice in opened[0].text
        with pytest.raises(GrampsAPIError) as error:
            get_client()._db.put("note", {"handle": "h_new"})
        assert advice in str(error.value)

    @pytest.mark.skipif(
        sys.platform != "win32", reason="only Windows refuses to replace an open file"
    )
    async def test_record_that_cannot_be_removed(self, conn, other, backup):
        """The advice for a lock is given even if the cleanup fails as well."""
        _use_rollback_journal(conn)
        before = _dump(conn)
        other.execute("BEGIN")
        other.execute("SELECT * FROM person").fetchone()

        with _backup_in_use_at_commit(conn, backup):
            text = (await merge_persons_tool(MERGE))[0].text

        assert "Nothing was changed" not in text
        assert "database was not changed" in text
        assert str(backup) in text
        assert "Close the program that uses the database, e.g. Gramps Desktop" in text
        other.execute("ROLLBACK")
        assert _dump(conn) == before


class TestOtherErrors:
    """Other failures are not mistaken for a lock."""

    async def test_operational_error_stays_recognisable(self, conn, backup):
        """A missing table is a different problem."""
        conn.execute("DROP TABLE reference")
        with pytest.raises(sqlite3.OperationalError, match="no such table"):
            await merge_persons_tool(MERGE)
        assert not conn.in_transaction
        assert not backup.exists()

    async def test_text_that_cannot_be_stored(self, conn, backup):
        """A lone surrogate in the winner is explained."""
        row = conn.execute(
            "SELECT json_data FROM person WHERE gramps_id='I0001'"
        ).fetchone()
        person = json.loads(row[0])
        person["primary_name"]["title"] = "\ud800"
        conn.execute(
            "UPDATE person SET json_data=? WHERE gramps_id='I0001'",
            (json.dumps(person),),
        )
        conn.commit()
        before = _dump(conn)

        text = (await merge_persons_tool(MERGE))[0].text

        assert text.startswith("Error: Nothing was changed")
        assert "UTF-8" in text
        assert _dump(conn) == before
        assert not conn.in_transaction
        assert not backup.exists()

    @pytest.mark.skipif(
        sys.platform != "win32", reason="only Windows refuses to replace an open file"
    )
    def test_record_that_cannot_be_removed(self, conn, backup):
        """The message does not claim that the backup file is unchanged."""
        conn.executescript(COMMIT_FAILS)
        before = _dump(conn)

        with _backup_in_use_at_commit(conn, backup):
            with pytest.raises(MergeBackupError) as error:
                merge_persons(
                    conn,
                    "h_pe_john",
                    "h_pe_jane",
                    dry_run=False,
                    backup_file=str(backup),
                )

        text = str(error.value)
        assert "Nothing was changed" not in text
        assert "database was not changed" in text
        assert str(backup) in text
        assert "FOREIGN KEY" in text
        assert "Gramps Desktop" not in text
        assert _dump(conn) == before
        assert len(load_backups(str(backup))) == 1
        assert os.listdir(backup.parent).count(backup.name) == 1

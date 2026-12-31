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
Tests for writing the merge backup before the commit (issue #81).

A merge must not be committed without its undo record, a failed write must not
damage earlier backups, and a failed merge must not leave a record behind.
"""

import json
import os
import sqlite3
import stat
import sys
from typing import Optional

import pytest

from gramps_mcp.merge.backup import MergeBackupError
from gramps_mcp.merge.operations import load_backups, merge_persons, split_person
from gramps_mcp.tools.merge_persons import merge_persons_tool

from .conftest import _reset_client_singletons
from .conftest_sqlite import write_fixture_db
from .test_merge_tools import _SCHEMA, _insert_person, _person

# Backup file as written before issue #81 was fixed: a record of an earlier
# merge into the same winner
EARLIER_RECORD = {
    "timestamp": 1700000000,
    "winner_id": "I_W",
    "loser_id": "I_OLD",
    "winner_handle": "h_w",
    "loser_handle": "h_old",
    "loser_json": _person("h_old", "I_OLD", "Jörg", "Müller", 1, []),
}

# The deferred constraint is checked by COMMIT, not by the DELETE statement
COMMIT_FAILS = """
PRAGMA foreign_keys=ON;
CREATE TABLE pin (
    handle TEXT REFERENCES person(handle) DEFERRABLE INITIALLY DEFERRED
);
INSERT INTO pin VALUES ('{handle}');
"""


@pytest.fixture
def db():
    """In-memory database with the synthetic duplicates h_w and h_l."""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(_SCHEMA)
    for handle, gramps_id in (("h_w", "I_W"), ("h_l", "I_L")):
        person = _person(handle, gramps_id, "Hans", "Mueller", 1, [])
        _insert_person(conn, "Hans", "Mueller", 1, person)
    conn.commit()
    yield conn
    conn.close()


@pytest.fixture
def backup(tmp_path):
    """Path of the backup file in an otherwise empty directory."""
    directory = tmp_path / "backup"
    directory.mkdir()
    return directory / "merge_backups.json"


@pytest.fixture
def tool_db(tmp_path, monkeypatch):
    """Temporary SQLite file with synthetic persons, set as active database."""
    path = tmp_path / "sqlite.db"
    write_fixture_db(path)
    _reset_client_singletons()
    monkeypatch.setenv("GRAMPS_DB_PATH", str(path))
    yield path
    _reset_client_singletons()


def _write_earlier(backup) -> None:
    """Store a backup file in the format of the previous version."""
    with open(backup, "w", encoding="utf-8") as f:
        json.dump([EARLIER_RECORD], f, ensure_ascii=False, indent=2)


def _merge(conn: sqlite3.Connection, backup_file: Optional[object], **kwargs) -> list:
    """Merge h_l into h_w for real, unless dry_run is passed."""
    path = None if backup_file is None else str(backup_file)
    return merge_persons(
        conn, "h_w", "h_l", **{"dry_run": False, "backup_file": path, **kwargs}
    )


def _dump_file(path) -> list:
    """Return the full content of a database file."""
    conn = sqlite3.connect(path)
    try:
        return list(conn.iterdump())
    finally:
        conn.close()


class TestBackupCannotBeWritten:
    """Without an undo record the merge must not happen."""

    def test_missing_directory(self, db, tmp_path):
        """A missing directory is reported and the loser survives."""
        before = list(db.iterdump())

        with pytest.raises(MergeBackupError, match="Nothing was changed"):
            _merge(db, tmp_path / "missing" / "merge_backups.json")

        assert not db.in_transaction
        assert list(db.iterdump()) == before
        assert list(tmp_path.iterdir()) == []

    @pytest.mark.parametrize(
        "content",
        [b'[{"winner_id": "I_W", "lo', b"", b'["\xff"]', b'{"a": 1}'],
        ids=["truncated", "empty", "not_utf8", "not_a_list"],
    )
    def test_unreadable_file_is_kept(self, db, backup, content):
        """An existing file that cannot be read is never overwritten."""
        backup.write_bytes(content)
        before = list(db.iterdump())

        with pytest.raises(MergeBackupError, match="Nothing was changed"):
            _merge(db, backup)

        assert not db.in_transaction
        assert list(db.iterdump()) == before
        assert backup.read_bytes() == content
        assert os.listdir(backup.parent) == [backup.name]

    def test_interrupted_write_keeps_earlier_backups(self, db, backup):
        """A write that fails halfway leaves the old file and no temp file."""
        _write_earlier(backup)
        content = backup.read_bytes()
        # Reason: a lone surrogate is valid in JSON but cannot be encoded as
        # UTF-8, so writing the record fails after the earlier ones. The type of an
        # equal name is not merged, so the winner itself can be written.
        loser = _person("h_l", "I_L", "Hans", "Mueller", 1, [])
        loser["primary_name"]["type"]["string"] = "\ud800"
        db.execute(
            "UPDATE person SET json_data=? WHERE handle='h_l'", (json.dumps(loser),)
        )
        db.commit()
        before = list(db.iterdump())

        with pytest.raises(MergeBackupError, match="Nothing was changed"):
            _merge(db, backup)

        assert list(db.iterdump()) == before
        assert backup.read_bytes() == content
        assert os.listdir(backup.parent) == [backup.name]

    @pytest.mark.skipif(
        sys.platform != "win32",
        reason="POSIX allows replacing a read-only file, so the merge succeeds",
    )
    def test_read_only_file(self, db, backup):
        """A read-only file is kept and no copy of the records stays behind."""
        _write_earlier(backup)
        content = backup.read_bytes()
        before = list(db.iterdump())
        os.chmod(backup, stat.S_IREAD)

        try:
            with pytest.raises(MergeBackupError, match="Nothing was changed"):
                _merge(db, backup)

            assert os.listdir(backup.parent) == [backup.name]
            assert backup.read_bytes() == content
            assert list(db.iterdump()) == before
        finally:
            for path in backup.parent.iterdir():
                os.chmod(path, stat.S_IREAD | stat.S_IWRITE)


class TestToolReportsBackupError:
    """The user must learn that nothing was changed."""

    async def _assert_refused(self, tool_db, reason: str) -> None:
        """Run a real merge and check the error and the unchanged database."""
        before = _dump_file(tool_db)
        result = await merge_persons_tool(
            {"winner_id": "I0001", "loser_id": "I0002", "dry_run": False}
        )
        text = result[0].text
        assert text.startswith("Error: ")
        assert "Nothing was changed" in text
        assert "merge_backups.json" in text
        assert reason in text
        assert _dump_file(tool_db) == before

    async def test_invalid_json(self, tool_db, tmp_path):
        """Invalid JSON is reported and the file stays as it is."""
        path = tmp_path / "merge_backups.json"
        path.write_text("[{", encoding="utf-8")
        await self._assert_refused(tool_db, "cannot be read")
        assert path.read_text(encoding="utf-8") == "[{"

    async def test_directory_in_place_of_file(self, tool_db, tmp_path):
        """An operating system error is reported in the same way."""
        (tmp_path / "merge_backups.json").mkdir()
        await self._assert_refused(tool_db, "cannot be read")

    async def test_directory_removed(self, tool_db, tmp_path, monkeypatch):
        """A missing directory is reported (the path is redirected to one)."""
        from gramps_mcp.client import get_client

        client = get_client()
        monkeypatch.setattr(client, "_db_path", str(tmp_path / "gone" / "sqlite.db"))
        await self._assert_refused(tool_db, "cannot be written")


class TestFailedMergeLeavesNoRecord:
    """A record of a merge that did not happen must not stay behind."""

    def test_commit_fails(self, db, backup):
        """The new record is removed, an earlier one for the winner is kept."""
        _write_earlier(backup)
        db.executescript(COMMIT_FAILS.format(handle="h_l"))
        before = list(db.iterdump())

        with pytest.raises(sqlite3.IntegrityError):
            _merge(db, backup)

        assert not db.in_transaction
        assert list(db.iterdump()) == before
        assert load_backups(str(backup)) == [EARLIER_RECORD]
        assert os.listdir(backup.parent) == [backup.name]

    def test_statement_fails(self, db, backup):
        """A failure before the commit does not touch the backup file."""
        _write_earlier(backup)
        content = backup.read_bytes()
        db.executescript(
            "CREATE TRIGGER no_delete BEFORE DELETE ON person "
            "BEGIN SELECT RAISE(ABORT, 'locked person'); END;"
        )

        with pytest.raises(sqlite3.IntegrityError, match="locked person"):
            _merge(db, backup)

        assert backup.read_bytes() == content

    def test_leftover_record_is_ignored_by_split(self, db, backup):
        """After a crash before the commit, split_person skips the live loser."""
        loser = _person("h_l", "I_L", "Stale", "Copy", 1, [])
        leftover = {
            **EARLIER_RECORD,
            "loser_id": "I_L",
            "loser_handle": "h_l",
            "loser_json": loser,
        }
        backup.write_text(json.dumps([EARLIER_RECORD, leftover]), encoding="utf-8")
        query = "SELECT * FROM person WHERE handle='h_l'"
        before = tuple(db.execute(query).fetchone())

        messages = split_person(db, "I_W", str(backup))

        assert "Restored: 1/2 person(s)" in messages
        assert tuple(db.execute(query).fetchone()) == before


class TestUnchangedBehaviour:
    """Successful merges work as before."""

    def test_appends_to_file_of_previous_version(self, db, backup):
        """Old records stay readable and all losers can be restored."""
        _write_earlier(backup)

        _merge(db, backup)

        records = load_backups(str(backup))
        assert records[0] == EARLIER_RECORD
        assert [r["loser_id"] for r in records] == ["I_OLD", "I_L"]
        assert os.listdir(backup.parent) == [backup.name]
        assert "Restored: 2/2 person(s)" in split_person(db, "I_W", str(backup))

    def test_without_backup_file(self, db, tmp_path):
        """The merge is committed and no file is written."""
        _merge(db, None)

        assert not db.in_transaction
        assert db.execute("SELECT handle FROM person").fetchall()[0][0] == "h_w"
        assert db.execute("SELECT COUNT(*) FROM person").fetchone()[0] == 1
        assert list(tmp_path.iterdir()) == []

    def test_dry_run_ignores_the_backup_file(self, db, backup):
        """A dry run neither reads nor writes the backup file."""
        before = list(db.iterdump())
        _merge(db, backup, dry_run=True)
        assert os.listdir(backup.parent) == []

        backup.write_bytes(b"[{")
        _merge(db, backup, dry_run=True)
        assert backup.read_bytes() == b"[{"
        assert list(db.iterdump()) == before

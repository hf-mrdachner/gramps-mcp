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
Tests for refusing to merge a person into themselves (issue #78).

Without the check the merge updated the row and then deleted it, so the
person was lost while the tool still reported success.
"""

import sqlite3

import pytest

from gramps_mcp.merge.operations import merge_persons
from gramps_mcp.tools.merge_persons import merge_persons_tool

from .conftest import _reset_client_singletons
from .conftest_sqlite import write_fixture_db


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    """Temporary SQLite file with synthetic persons, set as active database."""
    path = tmp_path / "sqlite.db"
    write_fixture_db(path)
    _reset_client_singletons()
    monkeypatch.setenv("GRAMPS_DB_PATH", str(path))
    yield path
    _reset_client_singletons()


def _dump(path) -> list:
    """Return the full content of the database for before/after comparison."""
    conn = sqlite3.connect(path)
    try:
        return list(conn.iterdump())
    finally:
        conn.close()


@pytest.mark.parametrize("dry_run", [True, False], ids=["dry_run", "real"])
class TestSelfMergeIsRefused:
    """Winner and loser being the same person must never reach the database."""

    def test_function_raises_and_changes_nothing(self, db_path, tmp_path, dry_run):
        """merge_persons itself refuses, so standalone scripts are safe too."""
        before = _dump(db_path)
        backup = tmp_path / "backups.json"
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row

        try:
            with pytest.raises(ValueError, match="I0002.*themselves"):
                merge_persons(
                    conn,
                    "h_pe_jane",
                    "h_pe_jane",
                    dry_run=dry_run,
                    backup_file=str(backup),
                )
        finally:
            conn.close()

        assert _dump(db_path) == before
        assert not backup.exists()

    async def test_tool_reports_clear_error(self, db_path, tmp_path, dry_run):
        """The tool returns an error text instead of claiming success."""
        before = _dump(db_path)

        result = await merge_persons_tool(
            {"winner_id": "I0002", "loser_id": "I0002", "dry_run": dry_run}
        )

        assert result[0].text == (
            "Error: Cannot merge person I0002 into themselves: "
            "winner and loser are the same person."
        )
        assert _dump(db_path) == before
        assert not (tmp_path / "merge_backups.json").exists()

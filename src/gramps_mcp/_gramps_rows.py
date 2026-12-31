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
Writing a changed object together with everything Gramps derives from its JSON.

Gramps reads some of them instead of the JSON, for example enclosed_by for the
place tree, so a row whose columns are outdated is shown wrongly. The same goes
for the reference table, from which it reads all backlinks.
"""

import json
import sqlite3
import time
from typing import Any, Dict

from ._gramps_references import write_references
from ._gramps_sqlite import _TABLE, _secondaries


def row_columns(obj_type: str, obj: dict) -> Dict[str, Any]:
    """
    Return the columns of an object's row except the handle.

    Args:
        obj_type: Object type, e.g. "family".
        obj: Complete Gramps JSON of the object.

    Returns:
        Column name -> value, including json_data.
    """
    return {
        "json_data": json.dumps(obj, ensure_ascii=False),
        **_secondaries(obj_type, obj),
    }


def update_row(conn: sqlite3.Connection, obj_type: str, handle: str, obj: dict) -> None:
    """
    Write a changed object with its columns, reference rows and change time.

    Args:
        conn: SQLite connection (transaction managed by caller).
        obj_type: Object type, e.g. "family".
        handle: Handle of the existing row.
        obj: Complete new Gramps JSON; not modified.
    """
    columns = row_columns(obj_type, {**obj, "change": int(time.time())})
    # Reason: if the JSON has lost the ID, the column is the only place left
    # that knows it.
    if not columns["gramps_id"]:
        del columns["gramps_id"]
    assignments = ", ".join(f"{name}=?" for name in columns)
    conn.execute(
        f"UPDATE {_TABLE[obj_type]} SET {assignments} WHERE handle=?",  # noqa: S608
        (*columns.values(), handle),
    )
    write_references(conn, obj_type, handle, obj)

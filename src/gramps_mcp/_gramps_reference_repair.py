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
Correcting the reference table of a whole tree, for the repair script.

A handle is unique within a table only. Rows are therefore always compared per
class, and objects of different classes with the same handle are only reported.
"""

import json
import sqlite3
from typing import Dict, List, Tuple

from ._gramps_references import REFERENCES_BY_TABLE, write_references

_CLASSES = ", ".join(f"'{obj_class}'" for obj_class, _ in REFERENCES_BY_TABLE.values())
_NO_KNOWN_CLASS = f"(obj_class IS NULL OR obj_class NOT IN ({_CLASSES}))"


def repair_references(conn: sqlite3.Connection, dry_run: bool) -> Tuple[int, int]:
    """
    Correct the reference rows of a whole tree, like Rebuild Reference Maps.

    Rows of objects with damaged JSON or with a handle SQLite cannot store are
    not touched. Rows of a class this module does not know are only removed if
    their handle belongs to an object of a known class.

    Args:
        conn: SQLite connection (transaction managed by caller).
        dry_run: If True, only count.

    Returns:
        Number of objects read, and number of objects with wrong rows, including
        objects that no longer exist.
    """
    scanned = fixed = 0
    # Reason: found once for all, so that such a row is counted for one object
    # only if two share the handle.
    unknown = {
        row[0]
        for row in conn.execute(
            f"SELECT DISTINCT obj_handle FROM reference WHERE {_NO_KNOWN_CLASS}"
        )
    }
    for table, (obj_class, references) in REFERENCES_BY_TABLE.items():
        orphans = (
            f"FROM reference WHERE obj_class=? AND obj_handle NOT IN "
            f"(SELECT handle FROM {table})"
        )
        fixed += conn.execute(
            f"SELECT COUNT(DISTINCT obj_handle) {orphans}", (obj_class,)
        ).fetchone()[0]
        if not dry_run:
            conn.execute(f"DELETE {orphans}", (obj_class,))
        for handle, data in conn.execute(f"SELECT handle, json_data FROM {table}"):
            scanned += 1
            try:
                obj = json.loads(data)
            except (TypeError, ValueError):
                continue
            if not isinstance(obj, dict):
                continue
            rows = conn.execute(
                "SELECT ref_class, ref_handle FROM reference "
                "WHERE obj_handle=? AND obj_class=?",
                (handle, obj_class),
            )
            expected = references(obj)
            try:
                "".join(str(target) for _, target in expected).encode()
            except UnicodeEncodeError:
                continue
            correct = sorted(map(tuple, rows), key=repr) == sorted(expected, key=repr)
            if correct and handle not in unknown:
                continue
            fixed += 1
            if handle in unknown:
                unknown.remove(handle)
                if not dry_run:
                    conn.execute(
                        "DELETE FROM reference "
                        f"WHERE obj_handle=? AND {_NO_KNOWN_CLASS}",
                        (handle,),
                    )
            if not dry_run:
                write_references(conn, table, handle, obj)
    return scanned, fixed


def shared_handles(conn: sqlite3.Connection) -> List[str]:
    """
    List the handles that objects of more than one class have.

    Args:
        conn: SQLite connection.

    Returns:
        One line per handle with the table and Gramps ID of each object. A tag
        has no ID and is listed with its name.
    """
    names = {**dict.fromkeys(REFERENCES_BY_TABLE, "gramps_id"), "tag": "name"}
    # Reason: the handles alone are read from the indexes, without the JSON.
    handles = " UNION ALL ".join(f"SELECT handle FROM {table}" for table in names)
    shared: Dict[str, List[str]] = {
        row[0]: []
        for row in conn.execute(
            f"SELECT handle FROM ({handles}) GROUP BY handle HAVING COUNT(*) > 1"
        )
    }
    for handle, objects in shared.items():
        for table, name in names.items():
            row = conn.execute(
                f"SELECT {name} FROM {table} WHERE handle=?", (handle,)
            ).fetchone()
            if row:
                objects.append(f"{table} {row[0]}")
    return [f"{handle}: {', '.join(objects)}" for handle, objects in shared.items()]

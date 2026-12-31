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
Merging two records of one type that the user has chosen by Gramps ID.

The part all types have in common: finding and locking the records, and writing
the result in one transaction. What is combined and which other records refer to
the loser is decided by a planning function per type, e.g. plan_event_records().
"""

import json
import sqlite3
from dataclasses import dataclass, field
from typing import Callable, Dict, Iterator, List, Optional, Tuple

from .._gramps_rows import update_row
from .locking import write_lock
from .references import REFERENCES_BY_TABLE, rebuild_references


class RecordMergeError(ValueError):
    """Raised when two records cannot be merged; nothing was changed."""


@dataclass
class RecordMerge:
    """
    Planned result of merging two records.

    Attributes:
        summary: One line that names both records.
        details: Descriptions of all changes and of everything that is dropped.
        updated: Table -> handle -> new JSON of each record that changes.
    """

    summary: str
    details: List[str] = field(default_factory=list)
    updated: Dict[str, Dict[str, dict]] = field(default_factory=dict)

    def update(self, table: str, handle: str, obj: dict) -> None:
        """
        Add a changed record.

        Args:
            table: Table of the record, one of REFERENCES_BY_TABLE.
            handle: DB handle of the record.
            obj: Complete new Gramps JSON.
        """
        self.updated.setdefault(table, {})[handle] = obj


# Receives the connection and the JSON of winner and loser, and writes nothing.
# Both hold the handle and Gramps ID of their row.
Planner = Callable[[sqlite3.Connection, dict, dict], RecordMerge]


def parse_record(row: sqlite3.Row, table: str) -> dict:
    """
    Return the JSON of a row, with the handle and Gramps ID of its columns.

    Args:
        row: Row with handle, gramps_id and json_data.
        table: Table of the row, for the error message.

    Returns:
        Gramps JSON dict.

    Raises:
        RecordMergeError: If the row holds no Gramps object.
    """
    try:
        obj = json.loads(row["json_data"])
    except (TypeError, ValueError):
        obj = None
    if not isinstance(obj, dict):
        raise RecordMergeError(
            f"Nothing was changed: the data of {table} "
            f"{row['gramps_id'] or row['handle']} is damaged."
        )
    known_id = row["gramps_id"] or obj.get("gramps_id")
    return {**obj, "handle": row["handle"], "gramps_id": known_id}


def _find_record(
    conn: sqlite3.Connection, table: str, gramps_id: str, role: str
) -> dict:
    """
    Load the record with a Gramps ID.

    Args:
        conn: SQLite connection.
        table: Table to search.
        gramps_id: Gramps ID given by the user.
        role: "Winner" or "Loser", for the error message.

    Returns:
        Gramps JSON dict.

    Raises:
        RecordMergeError: If there is not exactly one such record.
    """
    rows = conn.execute(
        f"SELECT handle, gramps_id, json_data FROM {table} WHERE gramps_id=?",
        (gramps_id,),
    ).fetchall()
    if not rows:
        raise RecordMergeError(f"{role} {gramps_id} nicht gefunden")
    if len(rows) > 1:
        # Reason: split_person can restore an event whose ID is in use again.
        raise RecordMergeError(
            f"Nothing was changed: {len(rows)} records in the {table} table have "
            f"the ID {gramps_id}. Change one of the IDs in Gramps first."
        )
    return parse_record(rows[0], table)


def load_record(conn: sqlite3.Connection, table: str, handle: str) -> Optional[dict]:
    """
    Load the record with a handle.

    Args:
        conn: SQLite connection.
        table: Table to search.
        handle: Handle of the record.

    Returns:
        Gramps JSON dict, or None if there is no such record.

    Raises:
        RecordMergeError: If the record is damaged.
    """
    row = conn.execute(
        f"SELECT handle, gramps_id, json_data FROM {table} WHERE handle=?", (handle,)
    ).fetchone()
    return parse_record(row, table) if row else None


def records_mentioning(
    conn: sqlite3.Connection, table: str, handle: str
) -> Iterator[Tuple[str, dict]]:
    """
    Read the records whose JSON contains a handle anywhere.

    The reference table is not used, because the MCP tools write no rows for
    some records.

    Args:
        conn: SQLite connection.
        table: Table to search; it is read once.
        handle: Handle to look for.

    Yields:
        Handle and JSON of each record.

    Raises:
        RecordMergeError: If such a record is damaged.
    """
    for row in conn.execute(
        f"SELECT handle, gramps_id, json_data FROM {table} "
        "WHERE instr(json_data, ?)",
        (f'"{handle}"',),
    ):
        yield row["handle"], parse_record(row, table)


def merge_records(
    conn: sqlite3.Connection,
    table: str,
    winner_id: str,
    loser_id: str,
    plan: Planner,
    dry_run: bool = True,
) -> RecordMerge:
    """
    Merge the loser into the winner and delete the loser.

    Unless this is a dry run, the database is locked for other programs before
    anything is read, and everything is written in one transaction.

    Args:
        conn: SQLite connection to a Gramps database.
        table: Table of both records.
        winner_id: Gramps ID of the record to keep.
        loser_id: Gramps ID of the record to absorb.
        plan: Function that computes the result for this type.
        dry_run: If True, compute the result without writing.

    Returns:
        The result, which is the same for a dry run.

    Raises:
        RecordMergeError: If the records cannot be merged.
        sqlite3.Error: If the database refuses the merge, for example because it
            is locked; nothing is changed.
    """
    if dry_run:
        return _plan(conn, table, winner_id, loser_id, plan)[0]
    with write_lock(conn):
        merge, loser_handle = _plan(conn, table, winner_id, loser_id, plan)
        with conn:
            _write(conn, merge, table, loser_handle)
        return merge


def _plan(
    conn: sqlite3.Connection, table: str, winner_id: str, loser_id: str, plan: Planner
) -> Tuple[RecordMerge, str]:
    """
    Load both records and compute the merge.

    Args:
        conn: SQLite connection.
        table: Table of both records.
        winner_id: Gramps ID of the record to keep.
        loser_id: Gramps ID of the record to absorb.
        plan: Function that computes the result for this type.

    Returns:
        The result and the handle of the loser.

    Raises:
        RecordMergeError: If the records cannot be merged.
    """
    if winner_id == loser_id:
        raise RecordMergeError("Winner und Loser sind identisch.")
    winner = _find_record(conn, table, winner_id, "Winner")
    loser = _find_record(conn, table, loser_id, "Loser")
    return plan(conn, winner, loser), loser["handle"]


def _write(
    conn: sqlite3.Connection, merge: RecordMerge, table: str, loser_handle: str
) -> None:
    """
    Write all changed records with their reference rows and delete the loser.

    Args:
        conn: SQLite connection (transaction managed by caller).
        merge: Planned result.
        table: Table of the loser.
        loser_handle: Handle of the loser.
    """
    for name, objects in merge.updated.items():
        obj_class, references = REFERENCES_BY_TABLE[name]
        for handle, obj in objects.items():
            update_row(conn, name, handle, obj)
            rebuild_references(conn, obj_class, handle, references(obj))
    conn.execute(f"DELETE FROM {table} WHERE handle=?", (loser_handle,))
    # Reason: rows of others that still point to the loser are outdated, because
    # everything whose JSON refers to it has been rewritten.
    conn.execute(
        "DELETE FROM reference WHERE obj_handle=? OR ref_handle=?",
        (loser_handle, loser_handle),
    )

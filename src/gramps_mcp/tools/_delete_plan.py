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
Planning what the tool delete_object deletes and which other objects change.

Nothing is written here, so the dry run and the deletion use the same plan.
"""

import json
import sqlite3
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Tuple

from gramps_mcp._gramps_references import REFERENCES_BY_TABLE
from gramps_mcp._gramps_schema import LISTS_BY_NAME, OBJECT_CLASS, SCHEMAS
from gramps_mcp._gramps_sqlite import _TABLE
from gramps_mcp.merge.records import RecordMergeError, parse_record

from ._delete_labels import (
    describe_dropped,
    describe_place,
    hides_details,
    object_label,
)
from ._delete_leftover import find_leftover
from ._delete_unlink import Removal, remove_references

# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------


@dataclass
class DeleteEntry:
    """One object that will be (or was) deleted."""

    obj_type: str
    handle: str
    label: str


@dataclass
class UnlinkEntry:
    """
    One field in one object that will have the deleted handle removed.

    Attributes:
        obj_type: Type of the object that changes.
        handle: Its handle.
        label: Its name for the user.
        field: Path of the field, e.g. "alternate_names[0].citation_list".
        description: The same in words, e.g. "citation on alternate name 1".
        ref_type: Type of the deleted object the field referred to.
        ref_handle: Its handle.
        lost: What is removed together with the reference, e.g. its notes.
    """

    obj_type: str
    handle: str
    label: str
    field: str
    description: str
    ref_type: str
    ref_handle: str
    lost: List[str]


@dataclass
class CascadeResult:
    """
    Full dry-run plan: what to delete and what to unlink.

    Attributes:
        to_delete: Objects to delete, the requested one first.
        to_unlink: Every field that changes in other objects.
        updated: Type and handle -> new JSON of each object in to_unlink.
    """

    to_delete: List[DeleteEntry] = field(default_factory=list)
    to_unlink: List[UnlinkEntry] = field(default_factory=list)
    updated: Dict[Tuple[str, str], dict] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Reference scanning
# ---------------------------------------------------------------------------


def find_references(
    conn: Any,
    target_type: str,
    handle: str,
    tables: Iterable[str] = tuple(REFERENCES_BY_TABLE),
) -> List[Tuple[str, str, sqlite3.Row]]:
    """
    Find all objects in the DB that contain handle in their json_data.

    The rows are for the caller to inspect, because an object of another type can
    have the same handle. Does not return the object itself. The reference table
    is not used, because rows are missing in trees written by earlier versions.

    Args:
        conn: Open sqlite3.Connection.
        target_type: Type of the object to search for.
        handle: Its handle.
        tables: Tables to search; by default all except tag, as tags refer to
            nothing.

    Returns:
        List of (obj_type, obj_handle, row) tuples, the row as parse_record()
        needs it.
    """
    # Reason: without quotes, so that links in notes and damaged JSON are found.
    return [
        (table, row["handle"], row)
        for table in tables
        for row in conn.execute(
            f"SELECT handle, gramps_id, json_data FROM {table} "  # noqa: S608
            "WHERE instr(json_data, ?)",
            (handle,),
        ).fetchall()
        if (table, row["handle"]) != (target_type, handle)
    ]


def _refers_to_event(row: sqlite3.Row, table: str, handle: str) -> bool:
    """
    Return whether a person or family refers to an event.

    Args:
        row: Row of the person or family, which contains the handle.
        table: Its table.
        handle: Handle of the event.

    Returns:
        True if it does, or if the JSON is damaged.
    """
    try:
        record = parse_record(row, table)
    except RecordMergeError:
        return True
    new, removals = remove_references(record, "event", handle)
    return bool(removals or find_leftover(new, "event", handle))


# ---------------------------------------------------------------------------
# Cascade plan (dry-run)
# ---------------------------------------------------------------------------

# Object types whose events are "owned" — orphaned events get cascade-deleted
_OWNS_EVENTS: frozenset = frozenset({"person", "family"})


def _orphaned_events(conn: Any, obj_type: str, handle: str) -> List[str]:
    """
    Find the events that belong to a person or family alone.

    Args:
        conn: Open sqlite3.Connection.
        obj_type: "person" or "family".
        handle: Handle of the person or family.

    Returns:
        Handles of the existing events no other person or family refers to.
    """
    row = conn.execute(
        f"SELECT json_data FROM {_TABLE[obj_type]} WHERE handle = ?",  # noqa: S608
        (handle,),
    ).fetchone()
    try:
        own_data = json.loads(row[0])
    except (TypeError, ValueError):
        own_data = None
    refs = own_data.get("event_ref_list") if isinstance(own_data, dict) else None
    events = [e.get("ref") for e in refs or [] if isinstance(e, dict)]
    return [
        event
        for event in dict.fromkeys(e for e in events if e and isinstance(e, str))
        if conn.execute("SELECT 1 FROM event WHERE handle = ?", (event,)).fetchone()
        and not any(
            (table, owner) != (obj_type, handle)
            and _refers_to_event(other, table, event)
            for table, owner, other in find_references(
                conn, "event", event, sorted(_OWNS_EVENTS)
            )
        )
    ]


def _unlink_entries(
    conn: Any,
    referrer: Tuple[str, str],
    target: Tuple[str, str],
    removals: List[Removal],
) -> List[UnlinkEntry]:
    """
    Describe the references that are removed from one object.

    Args:
        conn: Open sqlite3.Connection.
        referrer: Type and handle of the object that changes.
        target: Type and handle of the deleted object.
        removals: Changed fields of the object.

    Returns:
        One entry per field.
    """
    label = object_label(conn, *referrer)
    dropped = any(removal.dropped for removal in removals)
    hidden = dropped and hides_details(conn, referrer, target)
    fields = {**LISTS_BY_NAME, **SCHEMAS[OBJECT_CLASS[referrer[0]]]}
    return [
        UnlinkEntry(
            *referrer,
            label,
            removal.field,
            describe_place(removal),
            *target,
            lost=[
                text
                for ref in removal.dropped
                for text in describe_dropped(
                    conn, fields[removal.path[-1]].cls, ref, hidden
                )
            ],
        )
        for removal in removals
    ]


def cascade_plan(conn: Any, obj_type: str, handle: str) -> CascadeResult:
    """
    Build a deletion plan without touching the database.

    Finds all back-references (objects to unlink) and orphaned owned
    dependents (events to cascade-delete) for the given object.

    Args:
        conn: Open sqlite3.Connection.
        obj_type: Type of the object to delete.
        handle: Handle of the object to delete.

    Returns:
        CascadeResult with all fields populated.

    Raises:
        RecordMergeError: If a damaged record mentions a deleted object.
    """
    result = CascadeResult()
    targets = [(obj_type, handle)]
    if obj_type in _OWNS_EVENTS:
        targets += [("event", ev) for ev in _orphaned_events(conn, obj_type, handle)]
    result.to_delete = [DeleteEntry(t, h, object_label(conn, t, h)) for t, h in targets]
    for target in targets:
        for ref_type, ref_handle, row in find_references(conn, *target):
            referrer = (ref_type, ref_handle)
            if referrer in targets:
                continue
            # Reason: an object can refer to several of the deleted ones.
            old = result.updated.get(referrer) or parse_record(row, ref_type)
            new, removals = remove_references(old, *target)
            leftover = find_leftover(new, *target)
            if leftover:
                raise RecordMergeError(
                    f"Nothing was changed: {ref_type} "
                    f"{new['gramps_id'] or ref_handle} is damaged. Its field "
                    f"{leftover} refers to the {target[0]} to delete in a form that "
                    "cannot be corrected."
                )
            if removals:
                result.updated[referrer] = new
                result.to_unlink += _unlink_entries(conn, referrer, target, removals)
    return result

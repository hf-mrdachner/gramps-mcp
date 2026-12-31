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
Combining the events that both merged persons have as separate records.

An event of the loser is deleted only if one of the winner's events can take
over everything it holds. If the two contradict each other, or if anything but
a family still refers to the loser's event, both events are kept.
"""

import json
import sqlite3
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple

from .._gramps_references import (
    REFERENCES_BY_TABLE,
    delete_all_references,
    write_references,
)
from .._gramps_rows import row_columns, update_row
from .details import get_list, ref_target, reference_values
from .event_details import combine_events, compare_events, events_match

# Classes whose JSON is searched, because their rows are missing in trees written
# by earlier versions of the MCP tools
_SEARCHED_CLASSES = ("Person", "Family", "Note")


@dataclass
class EventMerge:
    """
    Result of comparing the events of two persons.

    Attributes:
        updated: Handle -> new JSON of the winner's events that change.
        deleted: Handle -> original JSON of the loser's events to delete.
        replacements: Handle of each deleted event -> the event replacing it.
        labels: Handle -> Gramps ID, for descriptions.
        changes: Descriptions of all changes and of the events kept twice.
    """

    updated: Dict[str, dict] = field(default_factory=dict)
    deleted: Dict[str, dict] = field(default_factory=dict)
    replacements: Dict[str, str] = field(default_factory=dict)
    labels: Dict[str, str] = field(default_factory=dict)
    changes: List[str] = field(default_factory=list)


def _load_events(conn: sqlite3.Connection, person: dict) -> Dict[str, dict]:
    """
    Return the existing events a person references, in that order.

    Args:
        conn: SQLite connection.
        person: Person JSON.

    Returns:
        Handle -> event JSON.
    """
    events: Dict[str, dict] = {}
    for handle in map(ref_target, get_list(person, "event_ref_list")):
        row = conn.execute(
            "SELECT json_data FROM event WHERE handle=?", (handle,)
        ).fetchone()
        if row is not None:
            events[handle] = json.loads(row["json_data"])
    return events


def _event_roles(person: dict) -> Dict[str, list]:
    """Return the roles in which a person takes part in each event."""
    roles: Dict[str, list] = {}
    refs = get_list(person, "event_ref_list")
    for ref, role in zip(refs, reference_values(person, "event_ref_list")):
        roles.setdefault(ref_target(ref), []).append(role)
    return roles


def _refers_to_event(cls: str, data: str, handle: str) -> bool:
    """
    Return whether an object refers to an event.

    Args:
        cls: Class of the object, "Person" or "Note".
        data: Stored JSON of the object.
        handle: Handle of the event.

    Returns:
        True if it does, or if the JSON is damaged and contains the handle.
    """
    # Reason: a note stores the handle at the end of a gramps:// link.
    if f'"{handle}"' not in data and f'/{handle}"' not in data:
        return False
    try:
        obj = json.loads(data)
    except ValueError:
        return True
    # Reason: the handle can also belong to an object of another class.
    references = REFERENCES_BY_TABLE[cls.lower()][1]
    return not isinstance(obj, dict) or ("Event", handle) in references(obj)


def _find_users(
    conn: sqlite3.Connection, handles: List[str], ignored: Tuple[str, str]
) -> Dict[str, str]:
    """
    Find objects that would still refer to an event after the merge.

    Families are left out, because their references are replaced.

    Args:
        conn: SQLite connection.
        handles: Handles of the events.
        ignored: Handles of the two merged persons.

    Returns:
        Handle of each event in use -> class and Gramps ID of the first object
        that refers to it.
    """
    users: Dict[str, str] = {}
    if not handles:
        return users
    # Reason: a note can have the same handle as one of the persons.
    for cls, skipped in (("Person", ignored), ("Note", ("", ""))):
        # Reason: these tables are large, so they are read once for all events.
        # Searching in Python is faster than one instr() per event in SQL.
        for row in conn.execute(
            f"SELECT gramps_id, json_data FROM {cls.lower()} "
            "WHERE handle NOT IN (?, ?) AND json_data IS NOT NULL",
            skipped,
        ):
            data = row["json_data"]
            for handle in handles:
                if handle not in data or handle in users:
                    continue
                if _refers_to_event(cls, data, handle):
                    users[handle] = f"{cls} {row['gramps_id']}"
    for handle in handles:
        if handle in users:
            continue
        row = conn.execute(
            "SELECT obj_class, obj_handle FROM reference WHERE ref_handle=? "
            "AND ref_class='Event' "
            f"AND obj_class NOT IN ({','.join('?' * len(_SEARCHED_CLASSES))})",
            (handle, *_SEARCHED_CLASSES),
        ).fetchone()
        if row is not None:
            users[handle] = f"{row['obj_class']} {row['obj_handle']}"
    return users


def plan_event_merge(conn: sqlite3.Connection, winner: dict, loser: dict) -> EventMerge:
    """
    Find the loser's events that one of the winner's events can replace.

    Nothing is written, and neither person is modified.

    Args:
        conn: SQLite connection.
        winner: Person JSON to keep.
        loser: Person JSON to absorb.

    Returns:
        The events to update and delete, with descriptions of all changes.
    """
    merge = EventMerge()
    winner_events = _load_events(conn, winner)
    loser_events = _load_events(conn, loser)
    winner_roles, loser_roles = _event_roles(winner), _event_roles(loser)
    for handle, event in {**loser_events, **winner_events}.items():
        merge.labels[handle] = event.get("gramps_id") or handle

    # Reason: combining events changes nothing that events_match() looks at, so
    # no other event can find a counterpart below.
    candidates = [
        handle
        for handle, event in loser_events.items()
        if handle not in winner_events
        and any(events_match(kept, event) for kept in winner_events.values())
    ]
    users = _find_users(conn, candidates, (winner["handle"], loser["handle"]))

    for old, event in loser_events.items():
        # Reason: the winner needs its own events, even if two of them are equal.
        if old in winner_events:
            continue
        conflicts: List[str] = []
        best: Optional[Tuple[str, List[str]]] = None
        for new, kept in winner_events.items():
            if not events_match(kept, event):
                continue
            different, missing = compare_events(kept, event)
            # Reason: someone who only witnessed an event is not the person it
            # happened to, so another role hints at another event.
            pairs = [(a, b) for a in winner_roles[new] for b in loser_roles[old]]
            if not any(a == b or None in (a, b) for a, b in pairs):
                different.append("role")
            if different:
                conflicts.append(
                    f"{merge.labels[new]}: different {', '.join(different)}"
                )
            elif best is None or len(missing) < len(best[1]):
                best = (new, missing)
        label = f"event {merge.labels[old]}"
        if best is None:
            if conflicts:
                merge.changes.append(f"{label} kept next to {'; '.join(conflicts)}")
            continue
        new, missing = best
        if old in users:
            merge.changes.append(
                f"{label} kept next to {merge.labels[new]}: still used by {users[old]}"
            )
            continue
        before = deepcopy(winner_events[new])
        details = combine_events(winner_events[new], event, missing)
        if winner_events[new] != before:
            merge.updated[new] = winner_events[new]
        merge.deleted[old] = event
        merge.replacements[old] = new
        text = f"{label} merged into {merge.labels[new]}"
        merge.changes.append(f"{text}: {'; '.join(details)}" if details else text)

    if merge.deleted:
        types = [
            (event.get("type") or {}).get("string") or "?"
            for event in merge.deleted.values()
        ]
        summary = f"dedupliziert {len(types)} Event(s): {', '.join(types)}"
        merge.changes.insert(0, summary)
    return merge


def with_replaced_events(person: dict, merge: EventMerge) -> dict:
    """
    Return a copy of the loser that refers to the winner's events.

    Args:
        person: Person JSON of the loser; not modified.
        merge: Events that are replaced.

    Returns:
        Copy of the person whose references point to no deleted event.
    """
    refs = [
        (
            {**ref, "ref": merge.replacements[ref["ref"]]}
            if ref_target(ref) in merge.replacements
            else ref
        )
        for ref in get_list(person, "event_ref_list")
    ]
    return {**person, "event_ref_list": refs}


def apply_event_merge(conn: sqlite3.Connection, merge: EventMerge) -> None:
    """
    Write the events and their reference rows.

    The references of the two persons and of families are left to the caller.

    Args:
        conn: SQLite connection (transaction managed by caller).
        merge: Result of plan_event_merge().
    """
    for handle, event in merge.updated.items():
        update_row(conn, "event", handle, event)

    for handle in merge.deleted:
        conn.execute("DELETE FROM event WHERE handle=?", (handle,))
        delete_all_references(conn, "event", handle)


def restore_events(
    conn: sqlite3.Connection, backup: dict, stored: Dict[str, dict]
) -> List[str]:
    """
    Re-insert the deleted events of a restored person, with their reference rows.

    These are the events its merge deleted and those a later merge deleted while
    they belonged to the winner. An event that exists again is not touched.

    Args:
        conn: SQLite connection (transaction managed by caller).
        backup: Backup record as written by save_backup(); records of earlier
            versions contain no events.
        stored: Result of newest_events() for this record and all later ones.

    Returns:
        Human-readable list of results.
    """
    messages: List[str] = []
    person = backup["loser_json"]
    targets = map(ref_target, get_list(person, "event_ref_list"))
    referenced = [handle for handle in targets if handle]
    deleted = [event["handle"] for event in get_list(backup, "events")]
    for handle in dict.fromkeys(deleted + referenced):
        if handle not in stored:
            continue
        # Reason: another merge may have deleted the event again after an edit.
        event = stored[handle]
        label = event.get("gramps_id") or handle
        if conn.execute("SELECT 1 FROM event WHERE handle=?", (handle,)).fetchone():
            if handle in deleted:
                messages.append(f"Event {label} already exists — not overwritten.")
            continue
        messages.append(f"Restored event: {label}")
        if conn.execute(
            "SELECT 1 FROM event WHERE gramps_id=?", (event.get("gramps_id"),)
        ).fetchone():
            messages.append(
                f"NOTE: The ID {label} is now also used by another event — "
                "change one of them in Gramps."
            )
        columns = {"handle": handle, **row_columns("event", event)}
        conn.execute(
            f"INSERT INTO event ({', '.join(columns)}) "
            f"VALUES ({', '.join('?' * len(columns))})",
            tuple(columns.values()),
        )
        write_references(conn, "event", handle, event)

    existing: Set[str] = set(_load_events(conn, person))
    for handle in dict.fromkeys(referenced):
        if handle not in existing:
            messages.append(
                f"NOTE: Event {handle} of {backup['loser_id']} does not exist and "
                "is not in the backup."
            )
    return messages

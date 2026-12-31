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
import time
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set, Tuple

from .details import get_list, merge_references, reference_values
from .event_details import combine_events, compare_events, events_match
from .references import event_references, rebuild_references

# Classes whose JSON is searched, because the MCP tools write no rows for them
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
    for ref in get_list(person, "event_ref_list"):
        row = conn.execute(
            "SELECT json_data FROM event WHERE handle=?", (ref["ref"],)
        ).fetchone()
        if row is not None:
            events[ref["ref"]] = json.loads(row["json_data"])
    return events


def _event_roles(person: dict) -> Dict[str, list]:
    """Return the roles in which a person takes part in each event."""
    roles: Dict[str, list] = {}
    refs = get_list(person, "event_ref_list")
    for ref, role in zip(refs, reference_values(person, "event_ref_list")):
        roles.setdefault(ref["ref"], []).append(role)
    return roles


def _find_user(
    conn: sqlite3.Connection, handle: str, ignored: Tuple[str, str]
) -> Optional[str]:
    """
    Find an object that would still refer to an event after the merge.

    Families are left out, because their references are replaced.

    Args:
        conn: SQLite connection.
        handle: Handle of the event.
        ignored: Handles of the two merged persons.

    Returns:
        Class and Gramps ID of the object, or None.
    """
    for cls in ("Person", "Note"):
        # Reason: a note stores the handle at the end of a gramps:// link.
        row = conn.execute(
            f"SELECT gramps_id FROM {cls.lower()} WHERE handle NOT IN (?, ?) "
            "AND (instr(json_data, ?) OR instr(json_data, ?))",
            (*ignored, f'"{handle}"', f'/{handle}"'),
        ).fetchone()
        if row is not None:
            return f"{cls} {row['gramps_id']}"
    row = conn.execute(
        "SELECT obj_class, obj_handle FROM reference WHERE ref_handle=? "
        f"AND obj_class NOT IN ({','.join('?' * len(_SEARCHED_CLASSES))})",
        (handle, *_SEARCHED_CLASSES),
    ).fetchone()
    return None if row is None else f"{row['obj_class']} {row['obj_handle']}"


def _replace_in_family(family: dict, merge: EventMerge) -> List[str]:
    """
    Let a family refer to the winner's events instead of the deleted ones.

    Args:
        family: Family JSON, modified in place.
        merge: Events that are replaced.

    Returns:
        Descriptions of the changes.
    """
    changes: List[str] = []
    for old, new in merge.replacements.items():
        refs = get_list(family, "event_ref_list")
        moved = [{**ref, "ref": new} for ref in refs if ref["ref"] == old]
        if not moved:
            continue
        details: List[str] = []
        if any(ref["ref"] == new for ref in refs):
            family["event_ref_list"] = [ref for ref in refs if ref["ref"] != old]
            details, _ = merge_references(
                family, {"event_ref_list": moved}, "event_ref_list"
            )
        else:
            family["event_ref_list"] = [
                {**ref, "ref": new} if ref["ref"] == old else ref for ref in refs
            ]
        text = f"event {merge.labels[old]} replaced by {merge.labels[new]}"
        changes.append("; ".join([text, *details]))
    return changes


def _replace_in_families(
    conn: sqlite3.Connection, merge: EventMerge
) -> List[Tuple[str, dict, List[str]]]:
    """
    Return the families that refer to a deleted event, already corrected.

    Args:
        conn: SQLite connection.
        merge: Events that are replaced.

    Returns:
        Handle, new JSON and descriptions of the changes of each family.
    """
    families: Dict[str, dict] = {}
    for handle in merge.replacements:
        for row in conn.execute(
            "SELECT handle, json_data FROM family WHERE instr(json_data, ?)",
            (f'"{handle}"',),
        ):
            families[row["handle"]] = json.loads(row["json_data"])
    result = []
    for handle, family in families.items():
        changes = _replace_in_family(family, merge)
        if changes:
            result.append((handle, family, changes))
    return result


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
        user = _find_user(conn, old, (winner["handle"], loser["handle"]))
        if user:
            merge.changes.append(
                f"{label} kept next to {merge.labels[new]}: still used by {user}"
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
            event.get("type", {}).get("string", "?") or "?"
            for event in merge.deleted.values()
        ]
        summary = f"dedupliziert {len(types)} Event(s): {', '.join(types)}"
        merge.changes.insert(0, summary)
    for _, family, changes in _replace_in_families(conn, merge):
        label = family.get("gramps_id") or family.get("handle")
        merge.changes += [f"family {label}: {change}" for change in changes]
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
        {**ref, "ref": merge.replacements.get(ref["ref"], ref["ref"])}
        for ref in get_list(person, "event_ref_list")
    ]
    return {**person, "event_ref_list": refs}


def _columns(event: dict) -> Dict[str, Any]:
    """Return the columns of the event table except the handle."""
    return {
        "json_data": json.dumps(event, ensure_ascii=False),
        "gramps_id": event.get("gramps_id"),
        "description": event.get("description"),
        "place": event.get("place"),
        "change": event.get("change"),
        "private": int(bool(event.get("private"))),
    }


def apply_event_merge(conn: sqlite3.Connection, merge: EventMerge) -> None:
    """
    Write the events, the families and their reference rows.

    The references of the two persons are left to the caller.

    Args:
        conn: SQLite connection (transaction managed by caller).
        merge: Result of plan_event_merge().
    """
    for handle, event in merge.updated.items():
        columns = _columns({**event, "change": int(time.time())})
        assignments = ", ".join(f"{name}=?" for name in columns)
        conn.execute(
            f"UPDATE event SET {assignments} WHERE handle=?",
            (*columns.values(), handle),
        )
        rebuild_references(conn, "Event", handle, event_references(event))

    # Reason: read again, the merge may have replaced the loser as a parent.
    for handle, family, _ in _replace_in_families(conn, merge):
        conn.execute(
            "UPDATE family SET json_data=? WHERE handle=?",
            (json.dumps(family, ensure_ascii=False), handle),
        )
        # Reason: rows the merge would duplicate are removed by the caller.
        conn.executemany(
            "INSERT INTO reference (obj_handle, obj_class, ref_handle, ref_class) "
            "VALUES (?, 'Family', ?, 'Event')",
            [
                (handle, new)
                for new in dict.fromkeys(merge.replacements.values())
                if any(ref["ref"] == new for ref in family["event_ref_list"])
            ],
        )

    for handle in merge.deleted:
        conn.execute("DELETE FROM event WHERE handle=?", (handle,))
        conn.execute(
            "DELETE FROM reference WHERE obj_handle=? OR ref_handle=?",
            (handle, handle),
        )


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
    referenced = [ref["ref"] for ref in get_list(person, "event_ref_list")]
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
        columns = {"handle": handle, **_columns(event)}
        conn.execute(
            f"INSERT INTO event ({', '.join(columns)}) "
            f"VALUES ({', '.join('?' * len(columns))})",
            tuple(columns.values()),
        )
        rebuild_references(conn, "Event", handle, event_references(event))

    existing: Set[str] = set(_load_events(conn, person))
    for handle in dict.fromkeys(referenced):
        if handle not in existing:
            messages.append(
                f"NOTE: Event {handle} of {backup['loser_id']} does not exist and "
                "is not in the backup."
            )
    return messages

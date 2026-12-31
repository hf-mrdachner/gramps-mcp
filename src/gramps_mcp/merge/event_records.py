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
Merging two events that the user considers to be the same.

Unlike merge_persons(), which combines only events that do not contradict each
other, this follows a decision of the user: the winner keeps its own values, and
each different value of the loser is reported as dropped.
"""

import json
import sqlite3
from copy import deepcopy
from typing import List, Tuple

from .._gramps_sqlite import _type_str
from ..privacy import LIVING, LocalPrivacy, is_privacy_mode, redact_event
from .backlinks import move_note_links
from .details import get_entries, get_list, ref_target, replace_reference, type_key
from .event_details import combine_events, compare_records, date_text
from .records import RecordMerge, records_mentioning

# Index field of a person -> type of the event it points to
_INDEX_TYPES = {"birth_ref_index": 12, "death_ref_index": 13}
_ROLE_PRIMARY = 1


def _value_text(conn: sqlite3.Connection, name: str, event: dict) -> str:
    """
    Return a field of an event for display.

    Args:
        conn: SQLite connection.
        name: Name of the field.
        event: Event JSON, redacted if the event is private.

    Returns:
        Text for the user.
    """
    value = event.get(name)
    if name == "date":
        return date_text(event)
    if event.get("living") and name != "type":
        return LIVING
    if name == "type":
        return _type_str(value)
    if name == "place":
        place = LocalPrivacy(conn).get("place", value) or {}
        title = (place.get("name") or {}).get("value") or place.get("title") or "?"
        return f"{title} ({place.get('gramps_id') or value})"
    return repr(value)


def _for_display(conn: sqlite3.Connection, events: List[dict]) -> List[dict]:
    """
    Redact events of the same occurrence if one of them is private.

    Args:
        conn: SQLite connection.
        events: Event JSON dicts; not modified.

    Returns:
        The events, without date, place and description if necessary.
    """
    privacy = LocalPrivacy(conn)
    handles = [event["handle"] for event in events]
    private = is_privacy_mode() and [h for h in handles if privacy.event_private(h)]
    if not private:
        return events
    # Reason: the events are duplicates, so one would reveal the other.
    hide_year = any(privacy.event_year_private(handle) for handle in private)
    return [redact_event(event, hide_year) for event in events]


def _describe_conflicts(
    conn: sqlite3.Connection, names: List[str], shown: List[dict]
) -> List[str]:
    """
    Name the values of the loser that are dropped.

    Args:
        conn: SQLite connection.
        names: Fields that contradict each other.
        shown: Winner and loser as returned by _for_display().

    Returns:
        One line per field.
    """
    lines: List[str] = []
    for name in names:
        kept, dropped = (_value_text(conn, name, event) for event in shown)
        if kept == dropped and not shown[0].get("living"):
            # Reason: for example, the calendar of a date is not displayed.
            kept, dropped = (
                json.dumps(event.get(name), ensure_ascii=False) for event in shown
            )
        lines.append(f"Different {name}: kept {kept}, dropped {dropped}")
    return lines


def _other_own_event(
    privacy: LocalPrivacy, person: dict, event: dict, event_type: int
) -> Tuple[int, str]:
    """
    Find another event of a type that is the person's own.

    Args:
        privacy: Access to the stored events.
        person: Person JSON.
        event: Event that is not meant.
        event_type: Value of the event type.

    Returns:
        Position of the first such reference and the Gramps ID of the event, or
        -1 and an empty string.
    """
    for index, ref in enumerate(get_list(person, "event_ref_list")):
        handle = ref_target(ref)
        if handle in (None, event["handle"]):
            continue
        if type_key(ref.get("role")) not in (None, _ROLE_PRIMARY):
            continue
        found = privacy.get("event", handle) or {}
        if type_key(found.get("type")) == event_type:
            return index, found.get("gramps_id") or handle
    return -1, ""


def _update_indices(privacy: LocalPrivacy, person: dict, event: dict) -> List[str]:
    """
    Correct the birth and death of a person whose event got another type.

    Args:
        privacy: Access to the stored events.
        person: Person JSON that refers to the event, modified in place.
        event: Merged event.

    Returns:
        Descriptions of the changes.
    """
    changes: List[str] = []
    refs = get_list(person, "event_ref_list")
    for name, event_type in _INDEX_TYPES.items():
        index = person.get(name)
        is_type = type_key(event.get("type")) == event_type
        if index is None or index < 0:
            own = [
                i
                for i, ref in enumerate(refs)
                if ref_target(ref) == event["handle"]
                and type_key(ref.get("role")) in (None, _ROLE_PRIMARY)
            ]
            if is_type and own:
                person[name] = own[0]
                changes.append(f"{name} set")
        elif index < len(refs) and ref_target(refs[index]) == event["handle"]:
            if not is_type:
                person[name], other = _other_own_event(
                    privacy, person, event, event_type
                )
                result = f"moved to {other}" if other else "removed"
                changes.append(f"{name} {result}, the event has another type")
    return changes


def plan_event_records(
    conn: sqlite3.Connection, winner: dict, loser: dict
) -> RecordMerge:
    """
    Compute the merge of two events; to be used with merge_records().

    Args:
        conn: SQLite connection.
        winner: Event JSON to keep; not modified.
        loser: Event JSON to absorb; not modified.

    Returns:
        The changed event, persons, families and notes with a description.
    """
    old, new = loser["handle"], winner["handle"]
    shown = _for_display(conn, [winner, loser])
    merge = RecordMerge(
        f"{loser['gramps_id']} ({date_text(shown[1])}) → "
        f"{winner['gramps_id']} ({date_text(shown[0])})"
    )

    event = deepcopy(winner)
    conflicts, missing = compare_records(winner, loser)
    changes = combine_events(event, loser, missing)
    if event != winner:
        merge.update("event", new, event)
    counts = [len(get_entries(e, "citation_list")) for e in (winner, loser, event)]
    merge.details.append("Citations: {} + {} → {}".format(*counts))
    if changes:
        merge.details.append(f"{winner['gramps_id']}: {'; '.join(changes)}")
    merge.details += _describe_conflicts(conn, conflicts, shown)

    # Reason: persons without this difference keep their indices as they are.
    new_type = type_key(event.get("type")) != type_key(loser.get("type"))
    privacy = LocalPrivacy(conn)
    lines: List[str] = []
    for table in ("person", "family"):
        for handle, obj in records_mentioning(conn, table, old):
            details = replace_reference(obj, "event_ref_list", old, new)
            if details is None:
                continue
            if table == "person" and new_type:
                details += _update_indices(privacy, obj, event)
            merge.update(table, handle, obj)
            label = obj["gramps_id"] or handle
            text = f"* Familie ({label})"
            if table == "person":
                text = f"* Person: {privacy.name(obj)} ({label})"
            lines.append(": ".join([text, "; ".join(details)] if details else [text]))
    persons, families = (len(merge.updated.get(t, {})) for t in ("person", "family"))
    merge.details.append(
        f"Personen betroffen: {persons}, Familien betroffen: {families}"
    )
    merge.details += ["", *lines]
    for handle, note in move_note_links(conn, "Event", old, new).items():
        merge.update("note", handle, note)
        merge.details.append(f"* Link in note {note.get('gramps_id') or handle}")
    return merge

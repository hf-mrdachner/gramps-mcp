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
Merging two places that the user considers to be the same.

Events, enclosed places, LDS ordinances and links in notes follow to the winner.
Unlike in Gramps, the places that enclose the loser are not taken over: a
duplicate often lies in the wrong place, so this is reported and left to the user.
"""

import sqlite3
from copy import deepcopy
from typing import Dict, List, Tuple

from .._gramps_types import type_name
from ..privacy import LIVING, LocalPrivacy, is_privacy_mode
from .backlinks import move_note_links
from .details import get_entries, ref_target
from .event_details import date_text
from .place_details import (
    combine_places,
    enclosing_places,
    place_name,
    replace_enclosing_place,
    same_enclosure,
)
from .records import RecordMerge, RecordMergeError, load_record, records_mentioning


def _label(place: dict) -> str:
    """Return the name and Gramps ID of a place, or its handle without an ID."""
    return f"{place_name(place)} ({place.get('gramps_id') or place['handle']})"


def _path_to(conn: sqlite3.Connection, place: dict, target: str) -> List[dict]:
    """
    Find the way from a place through its enclosing places to another one.

    Args:
        conn: SQLite connection.
        place: Place JSON to start with.
        target: Handle to look for.

    Returns:
        All places from the start to the target, or an empty list if the place
        does not lie in the target.

    Raises:
        RecordMergeError: If a place on the way is damaged.
    """
    paths = [[place]]
    # Reason: the tree may already contain a cycle.
    visited = {place["handle"]}
    while paths:
        path = paths.pop()
        for ref in enclosing_places(path[-1]):
            handle = ref_target(ref)
            if handle in visited:
                continue
            visited.add(handle)
            found = load_record(conn, "place", handle)
            if found is None:
                continue
            if handle == target:
                return [*path, found]
            paths.append([*path, found])
    return []


def _refuse_cycle(conn: sqlite3.Connection, winner: dict, loser: dict) -> None:
    """
    Refuse to merge a place into one that lies inside it.

    Args:
        conn: SQLite connection.
        winner: Place JSON to keep.
        loser: Place JSON to absorb.

    Raises:
        RecordMergeError: If the winner lies in the loser, directly or not.
    """
    path = _path_to(conn, winner, loser["handle"])
    if not path:
        return
    # Reason: leaving out the link instead would silently take the winner, or a
    # place between both, out of the hierarchy.
    advice = "Correct the enclosing places first"
    if not _path_to(conn, loser, winner["handle"]):
        advice += (
            f", or keep {loser['gramps_id']} by swapping winner_id and loser_id if "
            "both really are the same place"
        )
    raise RecordMergeError(
        "Nothing was changed: the winner lies in the loser and would enclose "
        f"itself: {' in '.join(map(_label, path))}. {advice}."
    )


def _describe_enclosing(privacy: LocalPrivacy, winner: dict, loser: dict) -> List[str]:
    """
    Name the places that enclose the loser only.

    Args:
        privacy: Access to the stored places.
        winner: Place JSON to keep.
        loser: Place JSON to absorb.

    Returns:
        Lines for the user.
    """
    own = enclosing_places(winner)
    lost = [
        ref
        for ref in enclosing_places(loser)
        if not any(same_enclosure(ref, other) for other in own)
    ]
    lines: List[str] = []
    names: List[str] = []
    for ref in lost:
        handle = ref_target(ref)
        if handle == loser["handle"]:
            continue
        if handle == winner["handle"]:
            lines.append("Loser lag im Winner; diese Zuordnung entfällt.")
            continue
        place = {"handle": handle, **(privacy.get("place", handle) or {})}
        date = date_text(ref)
        names.append(_label(place) + (f" {date}" if date != "date unknown" else ""))
    if names:
        lines.append(
            f"Loser hatte {len(names)} übergeordnete(n) Ort(e) — "
            "wird NICHT übernommen (ggf. manuell auf dem Winner setzen): "
            f"{', '.join(names)}"
        )
    return lines


def _move_reference(table: str, obj: dict, old: str, new: str) -> Tuple[bool, str]:
    """
    Let a record refer to another place.

    Args:
        table: Table of the record.
        obj: Gramps JSON dict, modified in place.
        old: Handle of the place to delete.
        new: Handle of the place that replaces it.

    Returns:
        Whether the record referred to the old place, and a note for the user.
    """
    if table == "event":
        found = obj.get("place") == old
        if found:
            obj["place"] = new
        return found, ""
    if table == "place":
        details = replace_enclosing_place(obj, old, new)
        return details is not None, "; ".join(details or [])
    moved = [o for o in get_entries(obj, "lds_ord_list") if o.get("place") == old]
    for ordinance in moved:
        ordinance["place"] = new
    return bool(moved), "lds_ord_list"


def _describe_record(privacy: LocalPrivacy, table: str, obj: dict) -> str:
    """
    Name a record that referred to the loser.

    Args:
        privacy: Decides what is shown about living persons.
        table: Table of the record.
        obj: Gramps JSON dict.

    Returns:
        One line for the user.
    """
    label = f"({obj['gramps_id'] or obj['handle']})"
    # Reason: the ID of a living person or their event would reveal the place.
    if table == "place":
        return f"* Ort: {_label(obj)}"
    if table == "event":
        event = privacy.event(obj)
        if event.get("living"):
            return f"* Event: {LIVING}"
        return f"* Event: {type_name(obj.get('type')) or '?'} {date_text(obj)} {label}"
    if table == "person":
        if is_privacy_mode() and privacy.person_living(obj):
            return f"* Person: {LIVING}"
        return f"* Person: {privacy.name(obj)} {label}"
    if is_privacy_mode() and privacy.family_living(obj):
        return f"* Familie: {LIVING}"
    return f"* Familie {label}"


def plan_place_records(
    conn: sqlite3.Connection, winner: dict, loser: dict
) -> RecordMerge:
    """
    Compute the merge of two places; to be used with merge_records().

    Args:
        conn: SQLite connection.
        winner: Place JSON to keep; not modified.
        loser: Place JSON to absorb; not modified.

    Returns:
        The changed place and all records that refer to the loser, with a
        description.

    Raises:
        RecordMergeError: If the winner lies in the loser, or if a record that
            matters for the merge is damaged.
    """
    old, new = loser["handle"], winner["handle"]
    _refuse_cycle(conn, winner, loser)
    privacy = LocalPrivacy(conn)
    merge = RecordMerge(f"{_label(loser)} → {_label(winner)}")

    place = deepcopy(winner)
    changes, dropped = combine_places(place, loser)
    if place != winner:
        merge.update("place", new, place)

    counts: Dict[str, int] = {}
    lines: List[str] = []
    for table in ("event", "place", "person", "family"):
        counts[table] = 0
        for handle, obj in records_mentioning(conn, table, old):
            if table == "place" and handle in (old, new):
                continue
            found, detail = _move_reference(table, obj, old, new)
            if found:
                merge.update(table, handle, obj)
                counts[table] += 1
                line = _describe_record(privacy, table, obj)
                lines.append(f"{line}: {detail}" if detail else line)
    notes = move_note_links(conn, "Place", old, new)
    for handle, note in notes.items():
        merge.update("note", handle, note)
        lines.append(f"* Link in note {note['gramps_id'] or handle}")

    merge.details.append(
        "{event} Events, {place} untergeordnete Orte, {person} Personen, "
        "{family} Familien, {notes} Notizen betroffen".format(
            **counts, notes=len(notes)
        )
    )
    if changes:
        merge.details.append(f"{winner['gramps_id']}: {'; '.join(changes)}")
    merge.details += dropped
    merge.details += _describe_enclosing(privacy, winner, loser)
    merge.details += ["", *lines]
    return merge

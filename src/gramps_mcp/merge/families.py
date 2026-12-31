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
Families of a merged person and of the events that are deleted with them.

A family refers to its parents, children and events. All of these references
are replaced in one pass, so the family table is read only once per merge.
"""

import json
import sqlite3
from dataclasses import dataclass, field
from typing import Dict, List, Tuple

from .._gramps_rows import update_row
from .details import (
    append_to_list,
    get_entries,
    get_list,
    ref_target,
    replace_reference,
)
from .events import EventMerge

# Role in a family -> list of the person that Gramps expects the family in
_PERSON_LISTS = {
    "father": "family_list",
    "mother": "family_list",
    "child": "parent_family_list",
}


@dataclass
class FamilyMerge:
    """
    Families that refer to the loser or a deleted event, already corrected.

    Attributes:
        families: Handle -> new JSON of the families that change.
        event_changes: Descriptions of the replaced event references.
        unlisted: Handle, label and role of the loser for each family that is
            missing from the loser's own list.
        rows: Object, class, target and target class of new reference rows.
    """

    families: Dict[str, dict] = field(default_factory=dict)
    event_changes: List[str] = field(default_factory=list)
    unlisted: List[Tuple[str, str, str]] = field(default_factory=list)
    rows: List[Tuple[str, str, str, str]] = field(default_factory=list)


def _replace_events(family: dict, merge: EventMerge) -> List[str]:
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
        details = replace_reference(family, "event_ref_list", old, new)
        if details is None:
            continue
        text = f"event {merge.labels[old]} replaced by {merge.labels[new]}"
        changes.append("; ".join([text, *details]))
    return changes


def _combine_children(family: dict) -> bool:
    """
    Combine child references of a family that point to the same person.

    The first entry keeps its frel/mrel and takes over the citations and notes
    of the others, so nothing is silently lost.

    Args:
        family: Family JSON, modified in place.

    Returns:
        True if the family had such entries.
    """
    child_refs = get_entries(family, "child_ref_list")
    kept_by_ref: Dict[str, dict] = {}
    for child in child_refs:
        # Reason: entries that refer to nobody are no duplicates.
        ref = ref_target(child) or f"#{len(kept_by_ref)}"
        kept = kept_by_ref.setdefault(ref, child)
        if kept is child:
            continue
        for name in ("citation_list", "note_list"):
            for item in get_entries(child, name):
                if item not in get_list(kept, name):
                    append_to_list(kept, name, item)
    if len(kept_by_ref) == len(child_refs):
        return False
    family["child_ref_list"] = list(kept_by_ref.values())
    return True


def _replace_person(family: dict, old: str, new: str) -> List[str]:
    """
    Let a family refer to the winner instead of the loser.

    Args:
        family: Family JSON, modified in place.
        old: Handle of the loser.
        new: Handle of the winner.

    Returns:
        The roles the loser had in the family.
    """
    roles: List[str] = []
    for role in ("father", "mother"):
        if family.get(f"{role}_handle") == old:
            family[f"{role}_handle"] = new
            roles.append(role)
    children = [
        ref for ref in get_list(family, "child_ref_list") if ref_target(ref) == old
    ]
    for ref in children:
        ref["ref"] = new
    return [*roles, "child"] if children else roles


def plan_family_merge(
    conn: sqlite3.Connection, winner: dict, loser: dict, events: EventMerge
) -> FamilyMerge:
    """
    Find the families that refer to the loser or to a deleted event.

    Nothing is written, and neither person is modified.

    Args:
        conn: SQLite connection.
        winner: Person JSON to keep.
        loser: Person JSON to absorb.
        events: Events that are replaced.

    Returns:
        The families to update, with descriptions of the changes.
    """
    merge = FamilyMerge()
    old, new = loser["handle"], winner["handle"]
    listed = {
        handle for name in _PERSON_LISTS.values() for handle in get_list(loser, name)
    }
    # Reason: the lists of the loser may be incomplete, and the MCP tools write
    # no reference rows for families, so the JSON is searched. One pass finds
    # the loser and all events.
    needles = [f'"{handle}"' for handle in events.replacements]
    found: List[Tuple[int, str, dict]] = []
    for row in conn.execute(
        "SELECT handle, json_data FROM family WHERE json_data IS NOT NULL"
    ):
        handle, data = row["handle"], row["json_data"]
        first = next((i for i, n in enumerate(needles) if n in data), len(needles))
        if first < len(needles) or handle in listed or f'"{old}"' in data:
            found.append((first, handle, json.loads(data)))

    # Reason: report the families in the order of the deleted events.
    for _, handle, family in sorted(found, key=lambda item: item[0]):
        label = family.get("gramps_id") or handle
        roles = _replace_person(family, old, new)
        combined = _combine_children(family) if roles or handle in listed else False
        changes = _replace_events(family, events)
        if roles or combined or changes:
            merge.families[handle] = family
        merge.event_changes += [f"family {label}: {change}" for change in changes]
        if changes:
            targets = set(map(ref_target, family["event_ref_list"]))
            merge.rows += [
                (handle, "Family", event, "Event")
                for event in dict.fromkeys(events.replacements.values())
                if event in targets
            ]
        for role in roles:
            if handle not in get_list(loser, _PERSON_LISTS[role]):
                merge.unlisted.append((handle, label, role))
                merge.rows.append((handle, "Family", new, "Person"))
    return merge


def link_unlisted_families(winner: dict, loser: dict, merge: FamilyMerge) -> List[str]:
    """
    Add the families the loser did not list to the lists of the winner.

    Args:
        winner: Person JSON to keep, already with the families the loser listed;
            modified in place.
        loser: Person JSON to absorb.
        merge: Result of plan_family_merge().

    Returns:
        Descriptions of these families, also of those the winner already lists.
    """
    changes: List[str] = []
    labels = [person.get("gramps_id") or person["handle"] for person in (loser, winner)]
    for handle, label, role in merge.unlisted:
        name = _PERSON_LISTS[role]
        text = (
            f"family {label}: {role} {labels[0]} replaced by {labels[1]}, "
            f"was missing in {name} of {labels[0]}"
        )
        if handle not in get_list(winner, name):
            append_to_list(winner, name, handle)
            text += f"; +1 {name}"
        changes.append(text)
    return changes


def apply_family_merge(conn: sqlite3.Connection, merge: FamilyMerge) -> None:
    """
    Write the families and their new reference rows.

    Args:
        conn: SQLite connection (transaction managed by caller).
        merge: Result of plan_family_merge().
    """
    for handle, family in merge.families.items():
        update_row(conn, "family", handle, family)
    # Reason: rows the merge would duplicate are removed by the caller.
    conn.executemany(
        "INSERT INTO reference (obj_handle, obj_class, ref_handle, ref_class) "
        "VALUES (?, ?, ?, ?)",
        merge.rows,
    )

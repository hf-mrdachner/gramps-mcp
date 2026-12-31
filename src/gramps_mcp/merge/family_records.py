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
Merging two families that the user considers to be the same.

A parent of the loser takes an empty place in the winner. If the winner has
somebody else there, that person stays, the other one is reported as dropped,
and no longer lists the family. Unlike in Gramps, the two are not merged, because
that is a decision of its own.
"""

import sqlite3
from copy import deepcopy
from typing import Dict, List, Tuple

from ..privacy import LIVING, LocalPrivacy, is_privacy_mode
from .backlinks import move_note_links
from .details import get_entries, get_list, ref_target
from .family_details import ROLES, Conflict, combine_families, family_members
from .records import RecordMerge, RecordMergeError, load_record, records_mentioning


class _Persons:
    """The persons who belong to the loser or refer to it, with their names."""

    def __init__(self, conn: sqlite3.Connection, loser: dict):
        """
        Load the persons.

        Args:
            conn: SQLite connection.
            loser: Family JSON to absorb.

        Raises:
            RecordMergeError: If one of them is damaged.
        """
        self._conn = conn
        self.privacy = LocalPrivacy(conn)
        self.objects: Dict[str, dict] = {}
        mentioning = dict(records_mentioning(conn, "person", loser["handle"]))
        parents = [loser.get(f"{role}_handle") for role in ROLES]
        children = get_entries(loser, "child_ref_list")
        # Reason: a member may not list the family, so both sides are followed.
        for handle in [*parents, *(ref.get("ref") for ref in children), *mentioning]:
            if handle and handle not in self.objects:
                person = mentioning.get(handle) or load_record(conn, "person", handle)
                if person is not None:
                    self.objects[handle] = person

    def label(self, handle: str) -> str:
        """Return the name and Gramps ID of a person, or [Living] and the ID."""
        person = self.objects.get(handle) or self.privacy.get("person", handle)
        if not person:
            return handle
        return f"{self.privacy.name(person)} ({person.get('gramps_id') or handle})"

    def living(self, handle: str) -> bool:
        """Return True if data about a person must not be shown."""
        person = self.objects.get(handle) or self.privacy.get("person", handle)
        return is_privacy_mode() and self.privacy.person_living(person)


def _refuse_loops(persons: _Persons, winner: dict, loser: dict) -> None:
    """
    Refuse to merge families of which one holds the parents of the other.

    Args:
        persons: Persons, for the error message.
        winner: Family JSON to keep.
        loser: Family JSON to absorb.

    Raises:
        RecordMergeError: If a parent of one family is a child of the other.
    """
    members = [family_members(family) for family in (winner, loser)]
    # Reason: a parent who would be dropped counts as well, because otherwise
    # the grandchildren would become children of their grandparents.
    both = (members[0][0] | members[1][0]) & (members[0][1] | members[1][1])
    for parents, children in members:
        # Reason: an error that one of the families already had is kept.
        both -= parents & children
    if both:
        names = ", ".join(persons.label(handle) for handle in sorted(both))
        raise RecordMergeError(
            f"Nothing was changed: {names} would be parent and child of the same "
            "family. The two families are not duplicates."
        )


def _describe_parent(persons: _Persons, conflict: Conflict, loser: dict) -> List[str]:
    """
    Name a parent who is dropped, and the children this affects.

    Args:
        persons: Persons, for their names.
        conflict: Two different parents.
        loser: Family JSON to absorb.

    Returns:
        Lines for the user.
    """
    kept, dropped = persons.label(conflict.kept), persons.label(conflict.dropped)
    lines = [f"Different {conflict.name}: kept {kept}, dropped {dropped}"]
    refs = map(ref_target, get_entries(loser, "child_ref_list"))
    children = [persons.label(handle) for handle in dict.fromkeys(refs) if handle]
    if children:
        lines.append(
            f"  Children who lose {dropped} and get {kept} instead: "
            f"{', '.join(children)}"
        )
    lines.append(
        "  If both are the same person, merge them with merge_persons before "
        "merging the families."
    )
    return lines


def _describe_conflict(
    persons: _Persons, conflict: Conflict, loser: dict, couple_living: bool
) -> List[str]:
    """
    Name a value of the loser that is dropped.

    Args:
        persons: Persons, for their names.
        conflict: Contradiction found by combine_families().
        loser: Family JSON to absorb.
        couple_living: Whether data about the parents must not be shown.

    Returns:
        Lines for the user.
    """
    name, kept, dropped, child = conflict
    if name in ROLES:
        return _describe_parent(persons, conflict, loser)
    if persons.living(child) if child else couple_living:
        kept = dropped = LIVING
    owner = f" of {persons.label(child)}" if child else ""
    return [f"Different {name}{owner}: kept {kept}, dropped {dropped}"]


def _move_ordinances(obj: dict, old: str, new: str) -> List[str]:
    """
    Let the LDS ordinances of a person or family refer to another family.

    Args:
        obj: Person or family JSON, modified in place.
        old: Handle of the family to delete.
        new: Handle of the family that replaces it.

    Returns:
        Descriptions of the changes.
    """
    moved = [o for o in get_entries(obj, "lds_ord_list") if o.get("famc") == old]
    for ordinance in moved:
        ordinance["famc"] = new
    return ["lds_ord_list now refers to the winner"] if moved else []


def _move_links(
    person: dict, field: str, old: str, family: dict, belongs: bool
) -> Tuple[bool, List[str]]:
    """
    Correct one family list of a person.

    Args:
        person: Person JSON, modified in place.
        field: "family_list" or "parent_family_list".
        old: Handle of the family to delete.
        family: Merged family.
        belongs: Whether the merged family names the person in this role.

    Returns:
        Whether the list changed, and descriptions of what is not obvious.
    """
    new = family["handle"]
    listed = get_list(person, field)
    moved: List[str] = []
    for handle in listed:
        handle = new if handle == old else handle
        # Reason: the family must be listed once, and only if it names the
        # person, too; other entries stay as they are.
        if handle != new or (belongs and new not in moved):
            moved.append(handle)
    details: List[str] = []
    if belongs and new not in moved:
        moved.append(new)
        details.append(f"was missing in {field}")
    if moved == listed:
        return False, []
    if not belongs:
        details.append(
            f"removed from {field}, {family['gramps_id']} does not name this person"
        )
    person[field] = moved
    return True, details


def _plan_persons(
    merge: RecordMerge, persons: _Persons, old: str, family: dict
) -> List[str]:
    """
    Let all persons refer to the merged family, and only if it names them.

    Args:
        merge: Receives the persons that change.
        persons: Persons who belong to the loser or refer to it.
        old: Handle of the family to delete.
        family: Merged family.

    Returns:
        The number of parents and children, and one line per change.
    """
    lines: List[str] = []
    counts = {"Elternteil": 0, "Kind": 0}
    parents, children = family_members(family)
    roles = (
        ("Elternteil", "family_list", parents),
        ("Kind", "parent_family_list", children),
    )
    for handle, person in persons.objects.items():
        found: List[str] = []
        text = f"* {persons.label(handle)}"
        for role, field, members in roles:
            moved, details = _move_links(person, field, old, family, handle in members)
            if moved:
                counts[role] += 1
                found.append(": ".join([f"{text} — {role}", *details]))
        details = _move_ordinances(person, old, family["handle"])
        found += [f"{text}: {detail}" for detail in details]
        if found:
            merge.update("person", handle, person)
        lines += found
    numbers = "{Elternteil} Elternteile, {Kind} Kinder betroffen".format(**counts)
    return [numbers, *lines]


def plan_family_records(
    conn: sqlite3.Connection, winner: dict, loser: dict
) -> RecordMerge:
    """
    Compute the merge of two families; to be used with merge_records().

    Args:
        conn: SQLite connection.
        winner: Family JSON to keep; not modified.
        loser: Family JSON to absorb; not modified.

    Returns:
        The changed families, persons and notes with a description.

    Raises:
        RecordMergeError: If a parent of one family is a child of the other, or if
            a record that refers to the loser is damaged.
    """
    old, new = loser["handle"], winner["handle"]
    merge = RecordMerge(f"{loser['gramps_id']} → {winner['gramps_id']}")
    persons = _Persons(conn, loser)
    _refuse_loops(persons, winner, loser)
    couple_living = is_privacy_mode() and any(
        persons.privacy.family_living(family) for family in (winner, loser)
    )

    family, absorbed = deepcopy(winner), deepcopy(loser)
    # Reason: equal ordinances of both families are only found if they already
    # refer to the same family.
    changes = _move_ordinances(family, old, new)
    _move_ordinances(absorbed, old, new)
    filled, combined, conflicts = combine_families(family, absorbed)
    if family != winner:
        merge.update("family", new, family)

    lines = _plan_persons(merge, persons, old, family)
    children, events = (
        len(get_list(family, name)) - len(get_list(winner, name))
        for name in ("child_ref_list", "event_ref_list")
    )
    merge.details += [
        lines[0],
        f"+{children} Kinder, +{events} Events vom Loser übernommen",
    ]
    for role in filled:
        label = persons.label(family[f"{role}_handle"])
        merge.details.append(f"{role} taken over: {label}")
    if changes or combined:
        text = "; ".join([*changes, *combined])
        merge.details.append(f"{winner['gramps_id']}: {text}")
    for conflict in conflicts:
        merge.details += _describe_conflict(persons, conflict, loser, couple_living)
    merge.details += ["", *lines[1:]]

    for handle, other in records_mentioning(conn, "family", old):
        details = [] if handle in (old, new) else _move_ordinances(other, old, new)
        if details:
            merge.update("family", handle, other)
            label = other["gramps_id"] or handle
            merge.details.append(f"* Familie ({label}): {'; '.join(details)}")
    for handle, note in move_note_links(conn, "Family", old, new).items():
        merge.update("note", handle, note)
        merge.details.append(f"* Link in note {note['gramps_id'] or handle}")
    return merge

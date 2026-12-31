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
Combining the data of two families that the user considers to be the same.

The family that is kept wins every contradiction. Everything it lacks is taken
over, and each value that is dropped is returned, so that it can be reported.
"""

from copy import deepcopy
from typing import Any, Dict, List, NamedTuple, Optional, Set, Tuple

from .._gramps_sqlite import _type_str
from .details import (
    _canonical,
    append_to_list,
    combine_details,
    get_entries,
    merge_references,
    merge_tags,
    ref_target,
)

ROLES = ("father", "mother")
_CHILD_TYPES = {"frel": "ChildRefType", "mrel": "ChildRefType"}
_FAMILY_TYPES = {"type": "FamilyRelType"}
# Fields that are not compared, because they are combined or identify the record
_COMBINED = frozenset("_class private citation_list note_list".split())
_CHILD_COMBINED = _COMBINED | {"ref"}
_FAMILY_COMBINED = _COMBINED | frozenset(
    "handle gramps_id change father_handle mother_handle child_ref_list "
    "event_ref_list media_list attribute_list lds_ord_list tag_list".split()
)


class Conflict(NamedTuple):
    """
    Two values that contradict each other.

    Attributes:
        name: Field, or role of a parent.
        kept: Value that stays; a handle for parents.
        dropped: Value that is lost; a handle for parents.
        child: Handle of the child whose reference has the field, if any.
    """

    name: str
    kept: str
    dropped: str
    child: Optional[str] = None


def family_members(family: dict) -> Tuple[Set[str], Set[str]]:
    """
    Return the persons a family refers to.

    Args:
        family: Family JSON.

    Returns:
        Tuple of the handles of the parents and those of the children.
    """
    parents = {family.get(f"{role}_handle") for role in ROLES}
    children = set(map(ref_target, get_entries(family, "child_ref_list")))
    return parents - {None, ""}, children - {None}


def _type_text(value: Any, type_class: str) -> str:
    """
    Return the name of a family or child relationship.

    Args:
        value: Type object, or the bare value some writers store.
        type_class: Gramps class of the type.

    Returns:
        The name, or an empty string if the relationship is not known.
    """
    if isinstance(value, int):
        value = {"value": value}
    if isinstance(value, dict):
        if value.get("value") is None and not value.get("string"):
            return ""
        value = _type_str({**value, "_class": type_class})
    # Reason: a custom type without a text says nothing, either.
    return "" if value in (None, "Unknown", "Custom") else value


def _merge_fields(
    kept: dict, other: dict, types: Dict[str, str], ignored: frozenset
) -> Tuple[List[str], List[Conflict]]:
    """
    Fill the empty fields of an object and find the contradictions.

    Args:
        kept: Gramps JSON dict, modified in place.
        other: Gramps JSON dict that is going to be dropped; not modified.
        types: Field -> Gramps class of each field that holds a type.
        ignored: Fields that are left alone.

    Returns:
        Descriptions of the changes, and the contradictions.
    """
    changes: List[str] = []
    conflicts: List[Conflict] = []
    for name, value in other.items():
        if name in ignored:
            continue
        own = kept.get(name)
        if name in types:
            texts = [_type_text(item, types[name]) for item in (own, value)]
        else:
            texts = [
                "" if item is None or item in ("", [], {}) else repr(item)
                for item in (own, value)
            ]
        if not texts[1] or texts[0] == texts[1]:
            continue
        if texts[0]:
            conflicts.append(Conflict(name, *texts))
        else:
            kept[name] = deepcopy(value)
            changes.append(f"{name} taken over")
    return changes, conflicts


def _merge_parents(family: dict, loser: dict) -> Tuple[List[str], List[Conflict]]:
    """
    Take over the parents of the loser for whom there is a place.

    Args:
        family: Family JSON to keep, modified in place.
        loser: Family JSON to absorb.

    Returns:
        The roles that were filled, and the parents that are dropped.
    """
    filled: List[str] = []
    conflicts: List[Conflict] = []
    parents = family_members(loser)[0]
    for role, other_role in (ROLES, ROLES[::-1]):
        handle = loser.get(f"{role}_handle")
        if not handle or handle in family_members(family)[0]:
            continue
        own = family.get(f"{role}_handle")
        # Reason: if the couple is entered the other way round, the person in
        # this place is the partner and not somebody else in the same role.
        if own in parents and not family.get(f"{other_role}_handle"):
            role, own = other_role, None
        if own:
            conflicts.append(Conflict(role, own, handle))
        else:
            family[f"{role}_handle"] = handle
            filled.append(role)
    return filled, conflicts


def _is_swapped(family: dict, loser: dict) -> bool:
    """Return True if a parent has the other role in the loser."""
    return any(
        family.get(f"{role}_handle")
        and family.get(f"{role}_handle") == loser.get(f"{other}_handle")
        and family.get(f"{role}_handle") != loser.get(f"{role}_handle")
        for role, other in (ROLES, ROLES[::-1])
    )


def _merge_children(family: dict, loser: dict) -> Tuple[List[str], List[Conflict]]:
    """
    Add the children of the loser, or their details if the family has them.

    Args:
        family: Family JSON to keep, already with all parents; modified in place.
        loser: Family JSON to absorb.

    Returns:
        Descriptions of the changes to existing children, and contradictions.
    """
    changes: List[str] = []
    conflicts: List[Conflict] = []
    swapped = _is_swapped(family, loser)
    for ref in deepcopy(get_entries(loser, "child_ref_list")):
        if swapped:
            # Reason: frel and mrel belong to the place of the parent.
            ref["frel"], ref["mrel"] = ref.get("mrel"), ref.get("frel")
        handle = ref_target(ref)
        own = get_entries(family, "child_ref_list")
        same = [r for r in own if r == ref or (handle and ref_target(r) == handle)]
        if not same:
            append_to_list(family, "child_ref_list", ref)
            continue
        filled, different = _merge_fields(same[0], ref, _CHILD_TYPES, _CHILD_COMBINED)
        details = filled + combine_details(same[0], ref)
        if details:
            changes.append(f"child_ref_list {handle}: {'; '.join(details)}")
        conflicts += [conflict._replace(child=handle) for conflict in different]
    return changes, conflicts


def _merge_ordinances(family: dict, loser: dict) -> List[str]:
    """
    Add the LDS ordinances of the loser, combining equal ones.

    Args:
        family: Family JSON to keep, modified in place.
        loser: Family JSON to absorb.

    Returns:
        Descriptions of the changes.
    """

    def key(ordinance: dict) -> str:
        """Return a text that is equal for ordinances that differ in notes."""
        return _canonical(
            {
                name: value
                for name, value in ordinance.items()
                if name not in _COMBINED and value not in (None, "", [], {})
            }
        )

    changes: List[str] = []
    added = 0
    for ordinance in get_entries(loser, "lds_ord_list"):
        own = get_entries(family, "lds_ord_list")
        same = [item for item in own if key(item) == key(ordinance)]
        if same:
            details = combine_details(same[0], ordinance)
            changes += [f"lds_ord_list: {detail}" for detail in details]
        else:
            append_to_list(family, "lds_ord_list", deepcopy(ordinance))
            added += 1
    return ([f"+{added} lds_ord_list"] if added else []) + changes


def combine_families(
    family: dict, loser: dict
) -> Tuple[List[str], List[str], List[Conflict]]:
    """
    Add everything another family holds to a family.

    Args:
        family: Family JSON to keep, modified in place.
        loser: Family JSON that is going to be deleted; not modified.

    Returns:
        The roles for which a parent was taken over, descriptions of the other
        changes, and everything that is dropped.
    """
    filled, conflicts = _merge_parents(family, loser)
    changes, different = _merge_fields(family, loser, _FAMILY_TYPES, _FAMILY_COMBINED)
    conflicts += different
    changes += combine_details(family, loser)
    changes += merge_tags(family, loser)
    details, different = _merge_children(family, loser)
    changes += details
    conflicts += different
    for name in ("event_ref_list", "media_list"):
        changes += merge_references(family, loser, name)[0]
    changes += _merge_ordinances(family, loser)
    return filled, changes, conflicts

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
Comparing and combining the names of two persons that are merged.
"""

from copy import deepcopy
from typing import Any, List, Tuple

from .details import append_to_list, combine_details, get_entries, get_list, type_key

# Reason: these are compared or combined on their own. The type is ignored, as
# in name_is_covered().
_SPECIAL_FIELDS = frozenset(
    "_class type first_name surname_list citation_list note_list private".split()
)
_SURNAME_PARTS = ("prefix", "connector", "origintype")
# Values of NameOriginType that hold no information: unknown and none
_NO_ORIGIN = (None, -1, 1, (0, ""))


def _drop_empty(value: Any) -> Any:
    """
    Remove properties that hold no information from a Gramps JSON value.

    Args:
        value: Any value from a Gramps JSON object.

    Returns:
        The value without empty properties, or None if nothing is left. List
        entries keep their position.
    """
    if isinstance(value, dict):
        kept = {k: v for k, v in ((k, _drop_empty(v)) for k, v in value.items()) if v}
        return kept if kept.keys() - {"_class"} else None
    if isinstance(value, list):
        items = [_drop_empty(item) for item in value]
        return items if any(items) else None
    return value or None


def name_is_covered(name: dict, existing: dict) -> bool:
    """
    Return True if an existing name already holds everything another name does.

    All parts of the name must be equal, not only first name and surname. The
    type is ignored. The existing name may have more citations, more notes or
    a date that the other name lacks, but not the other way round.

    Args:
        name: Gramps Name dict that would be added.
        existing: Gramps Name dict that is already stored.

    Returns:
        True if leaving out the name loses nothing but its type.
    """
    # Reason: a property may be missing, null or an explicit default, depending
    # on what wrote the name.
    new = _drop_empty(name) or {}
    old = _drop_empty(existing) or {}
    for field in ("citation_list", "note_list"):
        if not set(new.pop(field, [])) <= set(old.pop(field, [])):
            return False
    if "date" not in new:
        old.pop("date", None)
    new.pop("type", None)
    old.pop("type", None)
    return new == old


def primary_surname(name: dict) -> str:
    """
    Return the first surname of a Gramps name.

    Args:
        name: Gramps Name dict with surname_list.

    Returns:
        Surname string, or empty string if absent.
    """
    surnames = get_entries(name, "surname_list")
    return (surnames[0].get("surname") or "") if surnames else ""


def _text_key(text: Any) -> str:
    """Return a name part in the form in which two persons' names are compared."""
    return (text or "").strip().lower()


def _names_differ(name: dict, other: dict) -> bool:
    """Return True if two names have a different first name or first surname."""
    if _text_key(name.get("first_name")) != _text_key(other.get("first_name")):
        return True
    return _text_key(primary_surname(name)) != _text_key(primary_surname(other))


def _value_key(field: str, value: Any) -> Any:
    """Return a comparable form of a name or surname property, None if empty."""
    if field == "origintype":
        key = type_key(value)
        return None if key in _NO_ORIGIN else key
    if field == "date" and isinstance(value, dict):
        # Reason: both follow from the date or how it is shown, and not every
        # writer fills them.
        value = {k: v for k, v in value.items() if k not in ("sortval", "format")}
    return _drop_empty(value)


def _fill_empty(
    kept: dict, other: dict, fields: List[str]
) -> Tuple[List[str], List[str]]:
    """
    Copy properties from one object to another where the other one has none.

    Args:
        kept: Gramps JSON dict, modified in place.
        other: Gramps JSON dict; not modified.
        fields: Properties to look at.

    Returns:
        Tuple of the filled properties, and of those with contradicting values.
    """
    filled: List[str] = []
    conflicts: List[str] = []
    for field in fields:
        own = _value_key(field, kept.get(field))
        new = _value_key(field, other.get(field))
        if new is None or own == new:
            continue
        if own is None:
            kept[field] = deepcopy(other[field])
            filled.append(field)
        else:
            conflicts.append(field)
    return filled, conflicts


def _used_surnames(name: dict) -> List[dict]:
    """Return the entries of a name's surname list that are not empty."""
    return [
        entry
        for entry in get_entries(name, "surname_list")
        if any(_value_key(f, entry.get(f)) for f in ("surname", *_SURNAME_PARTS))
    ]


def _fill_surnames(kept: dict, other: dict) -> Tuple[bool, bool]:
    """
    Add prefix, connector and origin of the surnames of one name to another.

    Args:
        kept: Gramps Name dict, modified in place.
        other: Gramps Name dict; not modified.

    Returns:
        Tuple of whether something was added, and whether the surnames
        contradict each other.
    """
    own, new = _used_surnames(kept), _used_surnames(other)
    if not new:
        return False, False

    def identity(surnames: List[dict]) -> tuple:
        """Return the surnames and the position of the main one."""
        main = next((i for i, s in enumerate(surnames) if s.get("primary")), 0)
        return [_text_key(s.get("surname")) for s in surnames], main

    if identity(own) != identity(new):
        return False, True
    results = [_fill_empty(a, b, list(_SURNAME_PARTS)) for a, b in zip(own, new)]
    return any(filled for filled, _ in results), any(bad for _, bad in results)


def _combine_names(name: dict, other: dict) -> Tuple[dict, List[str], List[str]]:
    """
    Combine two names with the same first name and first surname.

    Args:
        name: Gramps Name dict to keep; not modified.
        other: Gramps Name dict that is going to be dropped; not modified.

    Returns:
        Tuple of the combined name, the descriptions of its changes, and the
        properties that contradict each other. If there are any of these, the
        combined name must not be used.
    """
    combined = deepcopy(name)
    fields = [f for f in other if f not in _SPECIAL_FIELDS]
    filled, conflicts = _fill_empty(combined, other, fields)
    surnames_filled, surnames_differ = _fill_surnames(combined, other)
    if surnames_filled:
        filled.append("surname_list")
    if surnames_differ:
        conflicts.append("surname_list")
    changes = [f"{', '.join(filled)} taken over"] if filled else []
    return combined, changes + combine_details(combined, other), conflicts


def merge_names(kept: dict, other: dict) -> List[str]:
    """
    Add the names of one person to another.

    The primary name of the other person is combined with that of the kept one
    if first name and first surname are equal and no detail contradicts. If not,
    it becomes an alternate name. Alternate names are added as they are. A name
    the kept person already has is left out.

    Args:
        kept: Person JSON, modified in place.
        other: Person JSON that is going to be deleted; not modified.

    Returns:
        Descriptions of the changes. They contain no parts of the names.
    """
    changes: List[str] = []
    own_name = kept.get("primary_name") or {}
    other_name = other.get("primary_name") or {}

    def is_stored(name: dict, stored: List[dict]) -> bool:
        """Return True if one of the stored names covers the name."""
        return any(name_is_covered(name, entry) for entry in stored)

    # Reason: only names kept had before count as stored, so that two names of
    # the other person stay two. It may have them from an earlier merge that was
    # undone with split_person, which leaves the winner unchanged.
    alternates = list(get_list(kept, "alternate_names"))
    if other_name and not is_stored(other_name, [own_name, *alternates]):
        note = ""
        # Reason: filling a null name would leave an incomplete Name object.
        add = not own_name or _names_differ(own_name, other_name)
        if not add:
            combined, details, conflicts = _combine_names(own_name, other_name)
            if conflicts:
                add = True
                note = f", different {', '.join(conflicts)}"
            else:
                kept["primary_name"] = combined
                if details:
                    changes.append(f"primary_name: {'; '.join(details)}")
        if add:
            alternate = deepcopy(other_name)
            alternate["type"] = {"_class": "NameType", "value": 2, "string": ""}
            append_to_list(kept, "alternate_names", alternate)
            changes.append(f"added alternate name{note}")

    stored = [kept.get("primary_name") or {}, *alternates]
    new = [n for n in get_entries(other, "alternate_names") if not is_stored(n, stored)]
    for name in new:
        append_to_list(kept, "alternate_names", deepcopy(name))
    if new:
        changes.append(f"+{len(new)} alternate_names")
    return changes

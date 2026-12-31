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
Comparing and combining two events, or two citations, that may be the same.

As Event.merge() in gramps.gen.lib, this combines notes, citations, media,
attributes, tags and privacy. Gramps drops the other event's description and
date; here an empty value is filled, and a different one is a contradiction.
Citations have the same combined fields as events.
"""

from copy import deepcopy
from typing import Any, List, Tuple

from ..handlers.date_handler import format_date
from .details import (
    combine_details,
    get_list,
    merge_references,
    merge_tags,
    type_key,
)

# Reason: like in Gramps, these are combined or belong to the record itself, so
# a difference is no contradiction.
_NO_CONFLICT = frozenset(
    "_class handle gramps_id change private citation_list note_list "
    "attribute_list media_list tag_list".split()
)
_UNKNOWN_TYPES = (None, "", -1, (0, ""))
_DATE_NUMBERS = ("calendar", "modifier", "quality", "newyear")


def _date_key(ev: dict) -> Tuple[int, int, int]:
    """
    Return (year, month, day) from a Gramps event — (0, 0, 0) if absent.

    Args:
        ev: Gramps event JSON dict.

    Returns:
        Tuple of (year, month, day).
    """
    dv = get_list(ev.get("date") or {}, "dateval") or [0, 0, 0, False]
    return (int(dv[2] or 0), int(dv[1] or 0), int(dv[0] or 0))


def events_match(ev1: dict, ev2: dict) -> bool:
    """
    Return True if two events represent the same occurrence.

    Matches on type + date (year/month/day) + place handle.

    Args:
        ev1: Gramps event JSON dict.
        ev2: Gramps event JSON dict.

    Returns:
        True if events are considered duplicates.
    """
    type1, type2 = ev1.get("type") or {}, ev2.get("type") or {}
    if type1.get("value") != type2.get("value"):
        return False
    if _date_key(ev1) != _date_key(ev2):
        return False
    if ev1.get("place") != ev2.get("place"):
        return False
    return True


def _date_state(event: dict) -> list:
    """Return all properties of an event's date except its text."""
    date = event.get("date") or {}
    values = date.get("dateval") or [0, 0, 0, False]
    return [date.get(key) or 0 for key in _DATE_NUMBERS] + [
        value or 0 for value in values
    ]


def _is_empty(value: Any) -> bool:
    """Return True for the values that mean "not set"."""
    return value is None or value in ("", [], {})


def compare_events(event: dict, other: dict) -> Tuple[List[str], List[str]]:
    """
    Compare two matching events apart from what can always be combined.

    Args:
        event: Event JSON to keep.
        other: Event JSON to drop.

    Returns:
        Tuple of the fields that contradict each other, and the fields that
        only the other event has.
    """
    conflicts: List[str] = []
    missing: List[str] = []
    for name in dict.fromkeys([*event, *other]):
        if name in _NO_CONFLICT:
            continue
        own, new = event.get(name), other.get(name)
        if name == "type":
            own, new = type_key(own), type_key(new)
        elif name == "date":
            if _date_state(event) != _date_state(other):
                conflicts.append(name)
                continue
            own, new = (own or {}).get("text"), (new or {}).get("text")
        if own == new or _is_empty(new):
            continue
        (missing if _is_empty(own) else conflicts).append(name)
    return conflicts, missing


def _is_unset(name: str, value: Any) -> bool:
    """
    Check whether a type or date says nothing about the record.

    Args:
        name: Field of the event or citation.
        value: Value of the field.

    Returns:
        True if it is not set, always False for other fields.
    """
    if name == "type":
        return type_key(value) in _UNKNOWN_TYPES
    if name == "date":
        return not (value or {}).get("text") and not any(_date_state({"date": value}))
    return False


def compare_records(event: dict, other: dict) -> Tuple[List[str], List[str]]:
    """
    Compare two events or two citations that may differ in every field.

    Args:
        event: Event or citation JSON to keep.
        other: Event or citation JSON to drop.

    Returns:
        Tuple of the fields that contradict each other, and the fields that
        only the other one has.
    """
    # Reason: compare_events() expects the same type and date, so it takes an
    # unknown one for a contradiction.
    conflicts, missing = compare_events(event, other)
    for name in list(conflicts):
        if _is_unset(name, other.get(name)):
            conflicts.remove(name)
        elif _is_unset(name, event.get(name)):
            conflicts.remove(name)
            missing.append(name)
    return conflicts, missing


def date_text(event: dict) -> str:
    """
    Return the formatted date of an event or citation.

    Args:
        event: Event or citation JSON; its date may have null values.

    Returns:
        Text for the user.
    """
    date = event.get("date") or {}
    values = [value or 0 for value in get_list(date, "dateval")]
    numbers = {name: date.get(name) or 0 for name in ("modifier", "quality")}
    return format_date({**date, **numbers, "dateval": values})


def combine_events(event: dict, other: dict, missing: List[str]) -> List[str]:
    """
    Add everything another event or citation holds to one of the same type.

    Args:
        event: Event or citation JSON, modified in place.
        other: JSON that is going to be deleted; not modified.
        missing: Fields only the other one has, from compare_events() or
            compare_records().

    Returns:
        Descriptions of the changes.
    """
    changes = [f"{name} taken over" for name in missing]
    for name in missing:
        event[name] = deepcopy(other[name])
    changes += combine_details(event, other)
    changes += merge_tags(event, other)
    return changes + merge_references(event, other, "media_list")[0]

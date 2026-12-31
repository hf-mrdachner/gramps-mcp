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
Comparing and combining two events that may be the same.

As Event.merge() in gramps.gen.lib, this combines notes, citations, media,
attributes, tags and privacy. Gramps drops the other event's description and
date; here an empty value is filled, and a different one is a contradiction.
"""

from copy import deepcopy
from typing import Any, List, Tuple

from .details import (
    append_to_list,
    combine_details,
    get_entries,
    get_list,
    merge_references,
    type_key,
)

# Reason: like in Gramps, these are combined or belong to the record itself, so
# a difference is no contradiction.
_NO_CONFLICT = frozenset(
    "_class handle gramps_id change private citation_list note_list "
    "attribute_list media_list tag_list".split()
)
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


def combine_events(event: dict, other: dict, missing: List[str]) -> List[str]:
    """
    Add everything another event holds to an event.

    Args:
        event: Event JSON, modified in place.
        other: Event JSON that is going to be deleted; not modified.
        missing: Fields only the other event has, from compare_events().

    Returns:
        Descriptions of the changes.
    """
    changes = [f"{name} taken over" for name in missing]
    for name in missing:
        event[name] = deepcopy(other[name])
    changes += combine_details(event, other)
    own_tags = set(get_list(event, "tag_list"))
    tags = [t for t in get_entries(other, "tag_list") if t not in own_tags]
    for tag in dict.fromkeys(tags):
        append_to_list(event, "tag_list", tag)
    if tags:
        changes.append(f"+{len(set(tags))} tag_list")
    return changes + merge_references(event, other, "media_list")[0]

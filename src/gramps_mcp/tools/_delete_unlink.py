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
Removing the references to a deleted object from the JSON of another one.

The rules are those of remove_handle_references() in gramps.gen.lib, but applied
at every depth: from a list of handles only the handle is removed, a field with a
single handle is emptied, and a reference object such as an EventRef or MediaRef
is removed with its role, notes, citations and attributes. A link in a note loses
its text tag, while the text stays.
"""

import copy
from dataclasses import dataclass, field
from typing import Any, Dict, List, Tuple, Union

from gramps_mcp._gramps_schema import KEY_ALIASES
from gramps_mcp.merge.records import RecordMergeError

# Each field is given with the type of the objects it refers to, because objects
# of different types can have the same handle.

# Fields that hold a single handle. Reason: earlier versions of the tools stored
# famc as family_handle.
SINGLE_HANDLES = {
    "father_handle": "person",
    "mother_handle": "person",
    "place": "place",
    "source_handle": "source",
    "famc": "family",
    "family_handle": "family",
}

# Lists of plain handles
HANDLE_LISTS = {
    "citation_list": "citation",
    "note_list": "note",
    "tag_list": "tag",
    "family_list": "family",
    "parent_family_list": "family",
}

# Lists of reference objects
REFERENCE_LISTS = {
    "event_ref_list": "event",
    "child_ref_list": "person",
    "media_list": "media",
    "placeref_list": "place",
    "reporef_list": "repository",
    "person_ref_list": "person",
}
_LIST_TARGETS = {**HANDLE_LISTS, **REFERENCE_LISTS}
# List of the formatting and links of a note text
LINK_LIST = "tags"

# Keys under which a reference object can hold its handle
REF_KEYS = {"ref"} | {
    alias
    for aliases in KEY_ALIASES.values()
    for alias, key in aliases.items()
    if key == "ref"
}

Path = Tuple[Union[str, int], ...]


@dataclass
class Removal:
    """
    One field from which references were removed.

    Attributes:
        path: Keys and list positions that lead to the field, as stored before.
        dropped: The reference objects that were removed as a whole.
    """

    path: Path
    dropped: List[dict] = field(default_factory=list)

    @property
    def field(self) -> str:
        """Return the path as text, e.g. "alternate_names[0].citation_list"."""
        text = ""
        for part in self.path:
            text += f"[{part}]" if isinstance(part, int) else f".{part}"
        return text[1:]


def _refers(entry: Any, handle: str) -> bool:
    """Return whether an entry of a list of handles or references has a handle."""
    if isinstance(entry, dict):
        return any(entry.get(key) == handle for key in REF_KEYS)
    return entry == handle


def _move_event_indices(data: Dict, old: List, new: List) -> None:
    """
    Let birth_ref_index and death_ref_index follow their event references.

    Args:
        data: Raw Gramps JSON dict, modified in place.
        old: References before the removal.
        new: The remaining entries of old; an index to a removed one becomes -1.
    """
    for name in ("birth_ref_index", "death_ref_index"):
        index = data.get(name)
        if index is not None and 0 <= index < len(old):
            kept = (i for i, ref in enumerate(new) if ref is old[index])
            data[name] = next(kept, -1)


def _filter_list(data: Dict, name: str, target: Tuple[str, str], path: Path) -> list:
    """
    Remove the references to an object from one list, but not from its entries.

    Args:
        data: Object that owns the list, modified in place.
        name: Key of the list.
        target: Type and handle of the deleted object.
        path: Path of the list.

    Returns:
        The removal, or an empty list if there was no such reference.

    Raises:
        RecordMergeError: If there is a text or an object instead of the list, and
            it contains the handle.
    """
    entries, (target_type, handle) = data[name], target
    if name == LINK_LIST:
        link = f"gramps://{target_type.capitalize()}/handle/{handle}"
        kept = [
            tag
            for tag in entries or []
            if not (isinstance(tag, dict) and tag.get("value") == link)
        ]
    elif not isinstance(entries, list):
        if entries and handle in str(entries):
            raise RecordMergeError(
                f"Nothing was changed: {Removal(path).field} contains the handle "
                f"{handle}, but is not a list."
            )
        return []
    else:
        kept = [entry for entry in entries if not _refers(entry, handle)]
    if len(kept) == len(entries or []):
        return []
    if name == "event_ref_list":
        _move_event_indices(data, entries, kept)
    data[name] = kept
    dropped = [
        entry
        for entry in entries
        if name in REFERENCE_LISTS
        and isinstance(entry, dict)
        and _refers(entry, handle)
    ]
    return [Removal(path, dropped)]


def _remove(value: Any, target: Tuple[str, str], path: Path) -> List[Removal]:
    """
    Remove all references to an object from a JSON value.

    Args:
        value: Gramps JSON dict, or any value inside it; modified in place.
        target: Type and handle of the deleted object.
        path: Path of the value.

    Returns:
        One entry per changed field.
    """
    removals: List[Removal] = []
    if isinstance(value, list):
        for index, item in enumerate(value):
            removals += _remove(item, target, (*path, index))
    if not isinstance(value, dict):
        return removals
    for name in list(value):
        here = (*path, name)
        if SINGLE_HANDLES.get(name) == target[0] and value[name] == target[1]:
            # Reason: a place that is not set is an empty text in Gramps.
            value[name] = "" if name == "place" else None
            removals.append(Removal(here))
            continue
        is_link_list = name == LINK_LIST and isinstance(value[name], list)
        if is_link_list or _LIST_TARGETS.get(name) == target[0]:
            removals += _filter_list(value, name, target, here)
        removals += _remove(value[name], target, here)
    return removals


def remove_references(
    data: Dict, target_type: str, handle: str
) -> Tuple[Dict, List[Removal]]:
    """
    Remove all references to an object from the JSON of another one.

    Args:
        data: Raw Gramps JSON dict; not modified.
        target_type: Type of the deleted object, e.g. "event".
        handle: Its handle.

    Returns:
        Tuple of the new JSON and the changed fields, in stored order.

    Raises:
        RecordMergeError: If a reference is in a field too damaged to change.
    """
    data = copy.deepcopy(data)
    return data, _remove(data, (target_type, handle), ())

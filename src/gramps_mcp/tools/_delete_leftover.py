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
Finding references to a deleted object that could not be removed.

Everything Gramps itself writes is handled by remove_references(). In a damaged
record, a handle can be where no rule expects it, for example in a list inside a
list. Such a record must not be left behind silently.
"""

import re
from typing import Any, Optional, Tuple

from gramps_mcp._gramps_schema import KEY_ALIASES, OBJECT_CLASS, SCHEMAS, TEXT_KEYS

from ._delete_unlink import (
    HANDLE_LISTS,
    LINK_LIST,
    LIST_TARGETS,
    REF_KEYS,
    REFERENCE_LISTS,
    SINGLE_HANDLES,
    Path,
    path_text,
)

_TARGETS = {**SINGLE_HANDLES, **LIST_TARGETS}
_LINK = re.compile(r"gramps://([^/]+)/handle/(.+)", re.IGNORECASE)


def _plain_keys() -> frozenset:
    """Return the keys whose value is a text or number, but never a reference."""
    plain = {"_class", "gramps_id", "change"}
    for fields in SCHEMAS.values():
        for name, kind in fields.items():
            # Reason: a plain string can stand for some objects, e.g. a surname.
            is_text = kind.cls in TEXT_KEYS and "ref" not in SCHEMAS[kind.cls]
            if is_text or kind.kind not in ("handle", "handles", "object", "objects"):
                plain.add(name)
    for aliases in KEY_ALIASES.values():
        plain |= {alias for alias, key in aliases.items() if key in plain}
    return frozenset(plain - set(_TARGETS) - {LINK_LIST})


_PLAIN_KEYS = _plain_keys()


def _context(outer: str, name: str) -> str:
    """
    Return the key that tells what a value refers to.

    Args:
        outer: The same for the object that has the value.
        name: Key of the value.

    Returns:
        The key itself, or outer if the key only belongs to the reference there.
    """
    if name in _TARGETS:
        return name
    if outer in HANDLE_LISTS or outer in SINGLE_HANDLES:
        return outer
    if outer in REFERENCE_LISTS and name in REF_KEYS:
        return outer
    return outer if outer == LINK_LIST and name == "value" else name


def _mentions(text: str, target: Tuple[str, str], context: str) -> bool:
    """
    Return whether a text is a reference to an object, or may be one.

    Args:
        text: Value in the JSON.
        target: Type and handle of the object.
        context: Key that tells what the text refers to, see _context().

    Returns:
        False for a reference to another type and for plain text.
    """
    target_type, handle = target
    link = _LINK.fullmatch(text) if context == LINK_LIST else None
    if link:
        link_type = link[1].lower()
        known = link_type in OBJECT_CLASS and link_type != target_type
        return link[2] == handle and not known
    if text != handle or context in _PLAIN_KEYS:
        return False
    return _TARGETS.get(context, target_type) == target_type


def _find(
    value: Any, target: Tuple[str, str], context: str, path: Path
) -> Optional[Path]:
    """
    Search a JSON value for a reference to an object.

    Args:
        value: Gramps JSON dict, or any value inside it.
        target: Type and handle of the object.
        context: Key that tells what the value refers to, see _context().
        path: Path of the value.

    Returns:
        Path of the first reference, or None.
    """
    if isinstance(value, str):
        # Reason: a text instead of a list can hold several handles.
        is_joined = path[-1] in LIST_TARGETS and LIST_TARGETS[path[-1]] == target[0]
        found = _mentions(value, target, context) or (is_joined and target[1] in value)
        return path if found else None
    if isinstance(value, dict):
        # Reason: the handle of the record itself is no reference.
        children = [
            (_context(context, name), name, item)
            for name, item in value.items()
            if path or name != "handle"
        ]
    elif isinstance(value, list):
        children = [(context, index, item) for index, item in enumerate(value)]
    else:
        return None
    results = (_find(item, target, key, (*path, at)) for key, at, item in children)
    return next((result for result in results if result), None)


def find_leftover(data: dict, target_type: str, handle: str) -> str:
    """
    Find a reference that remove_references() had to leave in a record.

    Args:
        data: Gramps JSON dict after the removal.
        target_type: Type of the deleted object, e.g. "event".
        handle: Its handle.

    Returns:
        Path of the first field that refers to the object, or has the handle
        where nobody can tell what it means. Empty if there is none.
    """
    return path_text(_find(data, (target_type, handle), "", ()) or ())

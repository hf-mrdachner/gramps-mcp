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
Check of stored JSON for everything Gramps 6.0 cannot work with.

complete_object() keeps what it does not understand. This module finds it, so that
the repair script can name it instead of leaving it behind silently.
"""

from typing import Any, Iterator, List, Tuple

from ._gramps_schema import (
    LISTS_BY_NAME,
    NUMBER_NAMES,
    SCHEMAS,
    STORED_CLASS,
    TEXT_TAGS,
    Field,
)
from ._gramps_types import TYPE_CLASSES

Problem = Tuple[str, str]


def _check_unknown(value: Any, path: str) -> Iterator[Problem]:
    """Check a value for which Gramps has no field; it only has to be loadable."""
    if isinstance(value, list):
        for index, entry in enumerate(value):
            yield from _check_unknown(entry, f"{path}[{index}]")
    elif isinstance(value, dict):
        cls = value.get("_class")
        if not isinstance(cls, str) or cls not in SCHEMAS.keys() | TYPE_CLASSES:
            yield path, "is an object of no class Gramps has"
        elif cls in SCHEMAS:
            yield from _check_object(cls, value, path)
        else:
            yield from _check_type(value, cls, path)


def _check_type(value: Any, cls: str, path: str) -> Iterator[Problem]:
    """Check a type object."""
    if (
        not isinstance(value, dict)
        or value.get("_class") != cls
        or type(value.get("value")) is not int
        or not isinstance(value.get("string"), str)
    ):
        yield path, f"is not a {cls}"


def _check_date(date: dict, path: str) -> Iterator[Problem]:
    """Check the numbers of a date, which Gramps reads by position."""
    numbers = date.get("dateval")
    needed = 8 if date.get("modifier") in (4, 5) else 4
    if (
        not isinstance(numbers, list)
        or len(numbers) < needed
        or not all(isinstance(number, int) for number in numbers)
    ):
        yield f"{path}.dateval", f"is not a list of at least {needed} numbers"


def _is_scalar_ok(field: Field, value: Any) -> bool:
    """Return whether a text, number, flag or handle has the right type."""
    if field.kind == "text":
        return isinstance(value, str)
    if field.kind == "handle":
        return value is None or isinstance(value, str)
    if field.kind == "newyear" and isinstance(value, list):
        return _is_numbers(value, 2)
    if field.kind == "flag":
        return isinstance(value, int) and value in (0, 1)
    if field.kind in NUMBER_NAMES and value not in NUMBER_NAMES[field.kind].values():
        return False
    # Reason: true for 1 comes from check boxes in Gramps and does no harm.
    return isinstance(value, int)


def _is_numbers(value: Any, count: int) -> bool:
    """Return whether a value is a list with this many numbers."""
    return (
        isinstance(value, list)
        and len(value) == count
        and all(isinstance(number, int) for number in value)
    )


def _check_field(field: Field, value: Any, path: str) -> Iterator[Problem]:
    """Check the value of one key."""
    if field.kind == "type":
        yield from _check_type(value, field.cls, path)
    elif field.kind == "object":
        yield from _check_object(field.cls, value, path)
    elif field.kind == "any":
        yield from _check_unknown(value, path)
    elif field.kind == "rect":
        if value is not None and not _is_numbers(value, 4):
            yield path, "is not a list of 4 numbers"
    elif field.kind == "ranges":
        if not isinstance(value, list) or not all(_is_numbers(v, 2) for v in value):
            yield path, "is not a list of [start, end]"
    elif field.kind in ("objects", "handles"):
        if not isinstance(value, list):
            yield path, "is not a list"
            return
        for index, entry in enumerate(value):
            if field.kind == "objects":
                yield from _check_object(field.cls, entry, f"{path}[{index}]")
            elif not isinstance(entry, str):
                yield f"{path}[{index}]", "is not a handle"
    elif field.kind != "dateval" and not _is_scalar_ok(field, value):
        named = "valid number" if field.kind in NUMBER_NAMES else field.kind
        yield path, f"is not a {named}"


def _check_object(cls: str, value: Any, path: str) -> Iterator[Problem]:
    """Check an object and everything in it."""
    stored_class = STORED_CLASS.get(cls, cls)
    if not isinstance(value, dict) or value.get("_class") != stored_class:
        yield path, f"is not a {stored_class}"
        return
    fields = SCHEMAS[cls]
    prefix = f"{path}." if path else ""
    if "ref" in fields and value.get("ref", "") in (None, ""):
        yield f"{prefix}ref", "is missing"
    if cls == "Date":
        yield from _check_date(value, path)
    if cls == "StyledTextTag" and isinstance(value.get("name"), dict):
        name = value["name"].get("value")
        if name in (*TEXT_TAGS,) and not isinstance(value.get("value"), str):
            yield f"{prefix}value", "is not a text"
    for key, field in fields.items():
        if key not in value and key != "ref":
            yield f"{prefix}{key}", "is missing"
        elif key in value:
            yield from _check_field(field, value[key], f"{prefix}{key}")
    for key in value.keys() - fields.keys() - {"_class"}:
        if key in LISTS_BY_NAME:
            yield from _check_field(LISTS_BY_NAME[key], value[key], f"{prefix}{key}")
        else:
            yield from _check_unknown(value[key], f"{prefix}{key}")


def find_problems(cls: str, data: Any) -> List[Problem]:
    """
    List everything in the JSON of an object that Gramps cannot work with.

    Args:
        cls: Class of the object, a key of SCHEMAS.
        data: Gramps JSON of the object.

    Returns:
        Path and description of each problem, without the value itself.
    """
    found = list(_check_object(cls, data, ""))
    for key, kind, named in (("handle", str, "text"), ("change", int, "number")):
        if isinstance(data, dict) and not isinstance(data.get(key), kind):
            found.append((key, f"is not a {named}"))
    if isinstance(data, dict) and not isinstance(
        data.get("gramps_id"), (str, type(None))
    ):
        found.append(("gramps_id", "is not a text"))
    return sorted(found)

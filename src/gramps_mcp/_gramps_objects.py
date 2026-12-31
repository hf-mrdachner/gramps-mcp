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
Complete JSON of Gramps 6.0 objects at every nesting level.

Gramps rebuilds an object from exactly the keys that are stored. A missing
``_class``, a missing key or a plain string in place of an object makes it fail
for the whole table.

Data of a caller is completed strictly: what Gramps cannot store is refused.
Data already stored is completed leniently: what cannot be understood stays.
"""

from typing import Any, Dict, List, Tuple

from ._gramps_schema import (
    KEY_ALIASES,
    LISTS_BY_NAME,
    NUMBER,
    NUMBER_NAMES,
    OBJECT_CLASS,
    SCHEMAS,
    STORED_CLASS,
    TEXT_KEYS,
    Field,
)
from ._gramps_types import TYPE_CLASSES, complete_type
from .client import GrampsAPIError

_EMPTY_DATEVAL: Tuple = (0, 0, 0, False)
_RANGE, _SPAN, _TEXT_ONLY = 4, 5, 6


def _refuse(value: Any, path: str, expected: str, strict: bool) -> Any:
    """
    Handle a value that does not fit its place.

    Args:
        value: The value.
        path: Where it belongs.
        expected: What is needed there.
        strict: Whether the value comes from a caller.

    Returns:
        The unchanged value, if it is already stored.

    Raises:
        GrampsAPIError: If strict.
    """
    if strict:
        raise GrampsAPIError(f"{path}: must be {expected}, not {value!r}")
    return value


def _complete_scalar(field: Field, value: Any, path: str, strict: bool) -> Any:
    """Return a text, number, flag or handle; see complete_field for arguments."""
    if value is None:
        return field.default
    if field.kind == "handle":
        if not isinstance(value, str):
            return _refuse(value, path, "a handle", strict)
        return value
    if field.kind == "text" and type(value) in (int, float):
        return str(value)
    if not strict:
        return value
    if field.kind == "text":
        if not isinstance(value, str):
            _refuse(value, path, "a text", strict)
        return value
    if isinstance(value, str) and value.strip().lstrip("-").isdecimal():
        value = int(value)
    if field.kind == "flag" and isinstance(value, str):
        value = {"true": True, "false": False}.get(value.strip().lower(), value)
    if not isinstance(value, (int, float)) or value != int(value):
        _refuse(
            value, path, "true or false" if field.kind == "flag" else "a number", strict
        )
    return bool(value) if field.kind == "flag" else int(value)


def _complete_number_name(field: Field, value: Any, path: str, strict: bool) -> Any:
    """Return the number of an LDS type or status given as number, name or type."""
    if isinstance(value, dict):
        # Reason: earlier versions stored a class LdsOrdStatus Gramps does not have.
        value = value.get("string") or value.get("value")
    if value is None:
        return field.default
    if isinstance(value, str):
        names = NUMBER_NAMES[field.kind]
        number = names.get(value.strip().lower().replace("_", " "))
        if number is None and value.strip().isdecimal():
            number = int(value)
        if number is None:
            return _refuse(value, path, f"one of {list(names)}", strict)
        return number
    return _complete_scalar(field, value, path, strict)


def _complete_dateval(value: Any, path: str, strict: bool) -> Any:
    """Return the numbers of a date with at least day, month, year and slash."""
    if not value:
        return list(_EMPTY_DATEVAL)
    if not isinstance(value, (list, tuple)):
        return _refuse(value, path, "a list [day, month, year, false]", strict)
    numbers = [0 if part is None else part for part in value]
    if strict:
        numbers = [
            (
                part
                if isinstance(part, bool)
                else _complete_scalar(NUMBER, part, path, strict)
            )
            for part in numbers
        ]
    # Reason: Gramps reads the year and the slash flag by position.
    return numbers + list(_EMPTY_DATEVAL[len(numbers) :])


def complete_field(field: Field, value: Any, path: str, strict: bool) -> Any:
    """
    Convert the value of one key to the form Gramps stores.

    Args:
        field: Description of the key.
        value: The value, None if there is none.
        path: Where the value belongs, for the error message.
        strict: Whether to refuse what Gramps cannot store.

    Returns:
        Complete value.

    Raises:
        GrampsAPIError: If strict and the value cannot be stored.
    """
    if field.kind == "type":
        return complete_type(value, field.cls, path, strict, field.default)
    if field.kind == "object":
        return complete_object(field.cls, value, path, strict)
    if field.kind == "dateval":
        return _complete_dateval(value, path, strict)
    if field.kind in NUMBER_NAMES:
        return _complete_number_name(field, value, path, strict)
    if field.kind not in ("objects", "handles", "list", "any"):
        return _complete_scalar(field, value, path, strict)
    if value is None:
        is_list = field.kind in ("objects", "handles") or field.default is not None
        return [] if is_list else None
    if field.kind == "any":
        return _complete_unknown("", value, path, strict)
    if not isinstance(value, (list, tuple)):
        return _refuse(value, path, "a list", strict)
    if field.kind == "handles":
        for index, handle in enumerate(value):
            if not isinstance(handle, str):
                _refuse(handle, f"{path}[{index}]", "a handle", strict)
        return list(value)
    if field.kind == "list":
        return list(value)
    # Reason: a null entry holds no data, but indexes count it, so it stays.
    return [
        (
            None
            if entry is None
            else complete_object(field.cls, entry, f"{path}[{index}]", strict)
        )
        for index, entry in enumerate(value)
    ]


def _complete_unknown(key: str, value: Any, path: str, strict: bool) -> Any:
    """
    Convert the value of a key Gramps does not have on this object.

    Gramps keeps such a key if it can load it, so nothing is lost.

    Args:
        key: Name of the key.
        value: The value.
        path: Where it belongs, for the error message.
        strict: Whether to refuse what Gramps cannot load.

    Returns:
        Value that Gramps can load.

    Raises:
        GrampsAPIError: If strict and the value contains an object of no known class.
    """
    if key in LISTS_BY_NAME and isinstance(value, list):
        return complete_field(LISTS_BY_NAME[key], value, path, strict)
    if isinstance(value, (list, tuple)):
        return [_complete_unknown("", v, path, strict) for v in value]
    if not isinstance(value, dict):
        return value
    cls = value.get("_class")
    if cls in SCHEMAS:
        return complete_object(cls, value, path, strict)
    if cls in TYPE_CLASSES:
        return complete_type(value, cls, path, strict)
    return _refuse(value, path, "something Gramps has a field for", strict)


def _rename_keys(cls: str, data: Dict, path: str, strict: bool) -> None:
    """Replace other names of keys in data by those of Gramps, in place."""
    for alias, key in KEY_ALIASES.get(cls, {}).items():
        if alias not in data:
            continue
        if data.get(key) in (None, "", {}) or data[key] == data[alias]:
            data[key] = data.pop(alias)
        elif data[alias] in (None, "", {}):
            del data[alias]
        else:
            _refuse(data[alias], f"{path}.{alias}", f"the same as {key}", strict)


def _prepare_date(value: Dict, data: Dict, path: str, strict: bool) -> None:
    """Refuse a date without any known content, and show a text-only date as such."""
    if data.get("dateval") or not strict:
        return
    if data.get("text"):
        # Reason: Gramps shows the text only for this modifier.
        if data.get("modifier") is None:
            data["modifier"] = _TEXT_ONLY
    elif any(data[key] for key in data.keys() - SCHEMAS["Date"].keys()):
        _refuse(value, path, "a date with dateval or string", strict)


def complete_object(cls: str, value: Any, path: str = "", strict: bool = True) -> Any:
    """
    Convert any form of a Gramps object to its complete JSON.

    Args:
        cls: Class of the object, a key of SCHEMAS.
        value: Dict with or without ``_class``, a plain string where one key
            says it all, or None for a new object.
        path: Where the object belongs, for the error message.
        strict: Whether to refuse what Gramps cannot store.

    Returns:
        New dict with all keys Gramps needs, at every level. Keys Gramps does not
        have are kept. A complete object is returned with the same content.

    Raises:
        GrampsAPIError: If strict and something cannot be stored.
    """
    path = path or cls
    if isinstance(value, str) and cls in TEXT_KEYS:
        value = {TEXT_KEYS[cls]: value}
    if not isinstance(value, (dict, type(None))):
        return _refuse(value, path, "an object", strict)
    data = {key: val for key, val in (value or {}).items() if key != "_class"}
    _rename_keys(cls, data, path, strict)
    fields = SCHEMAS[cls]
    if cls == "Date":
        _prepare_date(value or {}, data, path, strict)
    elif cls == "Name" and strict and isinstance(data.get("surname"), str):
        if not data.get("surname_list"):
            data["surname_list"] = [data.pop("surname")]
    elif cls == "SrcAttribute":
        # Reason: attributes of sources and citations have neither citations nor
        # notes. Empty lists come from the class Attribute stored by mistake.
        for key in ("citation_list", "note_list"):
            if key in data and not data[key]:
                del data[key]
    if strict and "ref" in fields and not data.get("ref"):
        _refuse(value, path, "a reference with the handle in 'ref'", strict)
    result: Dict[str, Any] = {"_class": STORED_CLASS.get(cls, cls)}
    for key, field in fields.items():
        if field.kind == "handle" and key in data and data[key] is None:
            # Reason: null is as good as the empty string for a missing place.
            result[key] = data.pop(key)
            continue
        entry = data.pop(key, None)
        result[key] = complete_field(field, entry, f"{path}.{key}", strict)
    for key, extra in data.items():
        result[key] = _complete_unknown(key, extra, f"{path}.{key}", strict)
    if cls == "Date" and result["modifier"] in (_RANGE, _SPAN):
        # Reason: Gramps reads the second date of a range or span by position.
        if isinstance(result["dateval"], list) and len(result["dateval"]) < 8:
            result["dateval"] = (result["dateval"] + list(_EMPTY_DATEVAL))[:8]
    return result


def new_object(obj_type: str) -> Dict[str, Any]:
    """
    Return the JSON of an empty object as Gramps creates it.

    Args:
        obj_type: One of ``person``, ``family``, ``event``, etc.

    Returns:
        Complete dict without handle, gramps_id and change.
    """
    if obj_type not in OBJECT_CLASS:
        return {"_class": obj_type.title()}
    created = complete_object(OBJECT_CLASS[obj_type], None, strict=False)
    if obj_type == "family":
        # Reason: Gramps writes this unused key, but works without it.
        created["complete"] = 0
    return created


def find_unloadable(data: Any, path: str = "") -> List[str]:
    """
    List the places in stored JSON where Gramps finds no class it knows.

    Args:
        data: Gramps JSON of an object.
        path: Where data belongs.

    Returns:
        Paths of the dicts that Gramps cannot load.
    """
    if isinstance(data, list):
        return [
            p for i, v in enumerate(data) for p in find_unloadable(v, f"{path}[{i}]")
        ]
    if not isinstance(data, dict):
        return []
    known = data.get("_class") in TYPE_CLASSES or data.get("_class") in SCHEMAS
    return ([] if known else [path or "object"]) + [
        p
        for key, value in data.items()
        for p in find_unloadable(value, f"{path}.{key}" if path else key)
    ]

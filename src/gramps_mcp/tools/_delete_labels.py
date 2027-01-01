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
Names and descriptions in the answers of the tool delete_object.
"""

import json
from typing import Any, List, Tuple

from gramps_mcp._gramps_schema import ANY, SCHEMAS, Field
from gramps_mcp._gramps_sqlite import _TABLE
from gramps_mcp._gramps_types import EVENT_TYPE, complete_type, type_name
from gramps_mcp.merge.event_details import date_text
from gramps_mcp.privacy import LIVING, LocalPrivacy, is_privacy_mode

from ._delete_unlink import HANDLE_LISTS, LINK_LIST, REF_KEYS, Removal


def object_label(conn: Any, obj_type: str, handle: str) -> str:
    """
    Return a human-readable label for any Gramps object.

    Reads raw Gramps JSON directly (not normalised) so it works without
    a GrampsSqliteDB instance.

    Args:
        conn: Open sqlite3.Connection.
        obj_type: One of the keys in _TABLE.
        handle: Gramps handle.

    Returns:
        str: Human-readable label, e.g. "John Smith (I0001)".
             Falls back to handle if object not found.
    """
    table = _TABLE.get(obj_type)
    if not table:
        return handle

    # Tags have no gramps_id column — query only json_data and name
    if obj_type == "tag":
        row = conn.execute(
            f"SELECT json_data, name FROM {table} WHERE handle = ?",  # noqa: S608
            (handle,),
        ).fetchone()
        if not row:
            return handle
        try:
            data = json.loads(row[0])
        except Exception:
            return handle
        name = data.get("name") or (row[1] if row[1] else handle)
        return name

    row = conn.execute(
        f"SELECT json_data, gramps_id FROM {table} WHERE handle = ?",  # noqa: S608
        (handle,),
    ).fetchone()
    if not row:
        return handle
    try:
        data = json.loads(row[0])
    except Exception:
        return handle
    if not isinstance(data, dict):
        return handle
    gid = data.get("gramps_id") or (row[1] if row[1] else handle)

    privacy = LocalPrivacy(conn)
    if obj_type == "person":
        if is_privacy_mode() and privacy.person_living(data):
            return f"{LIVING} ({gid})"
        name = data.get("primary_name") or {}
        first = name.get("first_name") or ""
        surnames = [
            s.get("surname", "")
            for s in name.get("surname_list") or []
            if isinstance(s, dict)
        ]
        surname = " ".join(s for s in surnames if s)
        full = f"{first} {surname}".strip()
        return f"{full} ({gid})" if full else gid

    if obj_type == "family":
        return f"Family {gid}"

    if obj_type == "event":
        raw_type = data.get("type") or {}
        if isinstance(raw_type, dict):
            val = raw_type.get("value", 0)
            type_str = EVENT_TYPE.get(val, raw_type.get("string", "Event"))
        else:
            type_str = str(raw_type)
        if is_privacy_mode() and privacy.event_private(handle):
            return f"{type_str} {LIVING}"
        date = data.get("date") or {}
        dateval = (date.get("dateval") if isinstance(date, dict) else None) or []
        year = str(dateval[2]) if len(dateval) >= 3 and dateval[2] else ""
        return f"{type_str} {year}".strip() if year else type_str

    if obj_type == "place":
        title = data.get("title", gid)
        return f"{title} ({gid})"

    return gid


# ---------------------------------------------------------------------------
# Removed references
# ---------------------------------------------------------------------------

# Field -> what one entry of it is called
_FIELD_NAMES = {
    "primary_name": "primary name",
    "alternate_names": "alternate name",
    "address_list": "address",
    "attribute_list": "attribute",
    "lds_ord_list": "LDS ordinance",
    "event_ref_list": "event reference",
    "child_ref_list": "child reference",
    "media_list": "media reference",
    "placeref_list": "enclosing place",
    "reporef_list": "repository reference",
    "person_ref_list": "association",
    "father_handle": "father",
    "mother_handle": "mother",
    "place": "place",
    "source_handle": "source",
    "famc": "family of the parents",
    "family_handle": "family of the parents",
    "citation_list": "citation",
    "note_list": "note",
    "tag_list": "tag",
    "family_list": "family",
    "parent_family_list": "parent family",
}


def describe_place(removal: Removal) -> str:
    """
    Say in words where a reference was removed.

    Args:
        removal: Changed field.

    Returns:
        For example "citation on attribute 2 of event reference 1".
    """
    if removal.path[-1] == LINK_LIST:
        return "link in the text"
    parts: List[str] = []
    for part in removal.path:
        if isinstance(part, int):
            parts[-1] += f" {part + 1}"
        else:
            parts.append(_FIELD_NAMES.get(part, part))
    last = parts.pop()
    return f"{last} on {' of '.join(reversed(parts))}" if parts else last


def _gramps_ids(conn: Any, table: str, handles: List[Any]) -> str:
    """Return the Gramps IDs of objects, or the handle of those that have none."""
    ids = []
    for handle in handles:
        row = conn.execute(
            f"SELECT gramps_id FROM {table} WHERE handle = ?",  # noqa: S608
            (str(handle),),
        ).fetchone()
        ids.append(str((row and row[0]) or handle))
    return ", ".join(ids)


def _describe_value(conn: Any, name: str, kind: Field, obj: dict, hidden: bool) -> str:
    """
    Describe one field of a reference object, or of an attribute of it.

    Args:
        conn: Open sqlite3.Connection.
        name: Key of the field.
        kind: Field of the schema.
        obj: The object that has the field.
        hidden: Whether to tell only that there is a value.

    Returns:
        Text for the user, empty if the field says nothing.
    """
    value, label = obj[name], name.replace("_", " ")
    if kind.kind in ("objects", "handles") and isinstance(value, list):
        entries = [entry for entry in value if entry]
        word = _FIELD_NAMES.get(name, name)
        if hidden or not entries:
            return f"{len(entries)} x {word}" if entries else ""
        if kind.kind == "handles":
            return f"{word} {_gramps_ids(conn, HANDLE_LISTS[name], entries)}"
        texts = [describe_dropped(conn, kind.cls, entry, False) for entry in entries]
        return ", ".join(f"{word} ({'; '.join(text)})" for text in texts)
    if kind.kind == "flag":
        return label
    if kind.kind == "type":
        text, default = (
            type_name(complete_type(stored, kind.cls, name, False, kind.default))
            for stored in (value, None)
        )
        if text == default:
            return ""
    elif name == "date" and isinstance(value, dict):
        text = date_text(obj)
        if text == date_text({}):
            return ""
    else:
        text = str(value)
    return label if hidden else f"{label}: {text}"


def describe_dropped(conn: Any, cls: str, obj: Any, hidden: bool) -> List[str]:
    """
    List what a reference object holds besides the reference itself.

    Args:
        conn: Open sqlite3.Connection.
        cls: Class of the object, a key of SCHEMAS.
        obj: The object that is lost.
        hidden: Whether the content must not be shown, only its kind.

    Returns:
        One text per field that says anything.
    """
    if not isinstance(obj, dict):
        return [str(obj)]
    texts = [
        _describe_value(conn, name, SCHEMAS[cls].get(name, ANY), obj, hidden)
        for name, value in obj.items()
        if value and name != "_class" and name not in REF_KEYS
    ]
    return [text for text in texts if text]


def _is_private(privacy: LocalPrivacy, obj_type: str, handle: str) -> bool:
    """Return whether a person, family or event belongs to a living person."""
    if obj_type == "event":
        return privacy.event_private(handle)
    if obj_type not in ("person", "family"):
        return False
    obj = privacy.get(obj_type, handle) or {}
    check = privacy.person_living if obj_type == "person" else privacy.family_living
    return check(obj)


def hides_details(
    conn: Any, referrer: Tuple[str, str], target: Tuple[str, str]
) -> bool:
    """
    Return whether privacy mode hides what a removed reference object held.

    Args:
        conn: Open sqlite3.Connection.
        referrer: Type and handle of the object that had the reference.
        target: Type and handle of the deleted object.

    Returns:
        True if the details may be about a living person.
    """
    if not is_privacy_mode():
        return False
    # Reason: a citation, source or place can be used by a living person through
    # several other objects, and its attributes are free text about them.
    if referrer[0] not in ("person", "family", "event"):
        return True
    # Reason: roles, relationships and attributes describe both objects.
    privacy = LocalPrivacy(conn)
    return _is_private(privacy, *referrer) or _is_private(privacy, *target)

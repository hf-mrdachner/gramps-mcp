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
Outgoing rows of persons and events in the Gramps reference table.

Gramps finds backlinks through this table and rewrites the rows of an object
from its content whenever it saves the object. This module does the same for
persons and events stored as JSON.
"""

import sqlite3
from typing import Dict, List, Set, Tuple

# Reason: these tables mirror get_referenced_handles() and get_handle_referents()
# of the classes in gramps.gen.lib, so that Gramps would write the same rows.
_HANDLE_LISTS: Dict[str, str] = {
    "citation_list": "Citation",
    "note_list": "Note",
}
_PERSON_HANDLE_LISTS: Dict[str, str] = {
    **_HANDLE_LISTS,
    "tag_list": "Tag",
    "family_list": "Family",
    "parent_family_list": "Family",
}
# List field of a person -> single handles stored on each of its entries
_CHILD_LISTS: Dict[str, Dict[str, str]] = {
    "alternate_names": {},
    "address_list": {},
    "attribute_list": {},
    "event_ref_list": {"ref": "Event"},
    "media_list": {"ref": "Media"},
    "person_ref_list": {"ref": "Person"},
    "lds_ord_list": {"place": "Place", "famc": "Family"},
}
_EVENT_HANDLE_LISTS: Dict[str, str] = {**_HANDLE_LISTS, "tag_list": "Tag"}
_EVENT_CHILD_LISTS: Dict[str, Dict[str, str]] = {
    "attribute_list": {},
    "media_list": {"ref": "Media"},
}
# Lists whose entries have attributes of their own
_LISTS_WITH_ATTRIBUTES = ("event_ref_list", "media_list")


def _listed_handles(obj: dict, fields: Dict[str, str]) -> Set[Tuple[str, str]]:
    """
    Return the handles stored in plain handle lists of an object.

    Args:
        obj: Gramps JSON dict.
        fields: Name of each list field and the class its handles refer to.

    Returns:
        Set of (class name, handle) tuples.
    """
    return {
        (ref_class, handle)
        for field, ref_class in fields.items()
        # Reason: list fields may be stored as null.
        for handle in obj.get(field) or []
        if handle
    }


def _child_references(
    obj: dict, child_lists: Dict[str, Dict[str, str]]
) -> Set[Tuple[str, str]]:
    """
    Return everything the embedded objects of an object refer to.

    Args:
        obj: Gramps JSON dict.
        child_lists: Name of each list of embedded objects, and the single
            handles stored on each of its entries.

    Returns:
        Set of (class name, handle) tuples.
    """
    references: Set[Tuple[str, str]] = set()
    children: List[dict] = []
    for field, single_handles in child_lists.items():
        for entry in obj.get(field) or []:
            if not entry:
                # Reason: a null entry refers to nothing.
                continue
            children.append(entry)
            references.update(
                (ref_class, entry[key])
                for key, ref_class in single_handles.items()
                if entry.get(key)
            )
            if field in _LISTS_WITH_ATTRIBUTES:
                children.extend(filter(None, entry.get("attribute_list") or []))
    for child in children:
        references |= _listed_handles(child, _HANDLE_LISTS)
    return references


def person_references(person: dict) -> Set[Tuple[str, str]]:
    """
    Return everything a person refers to, directly or in embedded objects.

    Args:
        person: Gramps person JSON dict.

    Returns:
        Set of (class name, handle) tuples, like the result of
        Person.get_referenced_handles_recursively() in Gramps.
    """
    return (
        _listed_handles(person, _PERSON_HANDLE_LISTS)
        | _listed_handles(person.get("primary_name") or {}, _HANDLE_LISTS)
        | _child_references(person, _CHILD_LISTS)
    )


def event_references(event: dict) -> Set[Tuple[str, str]]:
    """
    Return everything an event refers to, directly or in embedded objects.

    Args:
        event: Gramps event JSON dict.

    Returns:
        Set of (class name, handle) tuples, like the result of
        Event.get_referenced_handles_recursively() in Gramps.
    """
    place = {("Place", event["place"])} if event.get("place") else set()
    return (
        place
        | _listed_handles(event, _EVENT_HANDLE_LISTS)
        | _child_references(event, _EVENT_CHILD_LISTS)
    )


def rebuild_references(
    conn: sqlite3.Connection,
    obj_class: str,
    handle: str,
    references: Set[Tuple[str, str]],
) -> None:
    """
    Replace the outgoing reference rows of an object.

    Rows of other objects that point to this one are not touched.

    Args:
        conn: SQLite connection (transaction managed by caller).
        obj_class: Gramps class of the object, e.g. "Person".
        handle: DB handle of the object.
        references: Everything the object refers to, from person_references()
            or event_references().
    """
    conn.execute("DELETE FROM reference WHERE obj_handle=?", (handle,))
    conn.executemany(
        "INSERT INTO reference (obj_handle, obj_class, ref_handle, ref_class) "
        "VALUES (?, ?, ?, ?)",
        [
            (handle, obj_class, ref_handle, ref_class)
            for ref_class, ref_handle in sorted(references)
        ],
    )


def rebuild_person_references(
    conn: sqlite3.Connection, handle: str, person: dict
) -> None:
    """
    Replace the outgoing reference rows of a person by those its JSON justifies.

    Args:
        conn: SQLite connection (transaction managed by caller).
        handle: DB handle of the person.
        person: Gramps person JSON dict.
    """
    rebuild_references(conn, "Person", handle, person_references(person))

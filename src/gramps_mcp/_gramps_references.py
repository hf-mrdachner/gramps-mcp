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
Outgoing rows of objects in the Gramps reference table.

Gramps finds backlinks through this table and rewrites the rows of an object
from its content whenever it saves the object. This module does the same for
all objects stored as JSON except tags, which refer to nothing.

Every write to an object table has to be followed by write_references(), and
every deletion by delete_references(), in the same transaction. A row whose
object no longer exists makes the References tab of Gramps fail.
"""

import json
import sqlite3
from typing import Any, Callable, Dict, List, Set, Tuple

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
_FAMILY_CHILD_LISTS: Dict[str, Dict[str, str]] = {
    "attribute_list": {},
    "child_ref_list": {"ref": "Person"},
    "event_ref_list": {"ref": "Event"},
    "media_list": {"ref": "Media"},
    "lds_ord_list": {"place": "Place", "famc": "Family"},
}
# Reason: sources, citations and repositories cite nothing themselves, and the
# attributes of sources and citations have neither notes nor citations.
_NOTES_AND_TAGS: Dict[str, str] = {"note_list": "Note", "tag_list": "Tag"}
_SOURCE_CHILD_LISTS: Dict[str, Dict[str, str]] = {
    "media_list": {"ref": "Media"},
    "reporef_list": {"ref": "Repository"},
}
_PLACE_CHILD_LISTS: Dict[str, Dict[str, str]] = {
    "media_list": {"ref": "Media"},
    "placeref_list": {"ref": "Place"},
}
# Lists whose entries have attributes of their own
_LISTS_WITH_ATTRIBUTES = ("event_ref_list", "media_list")


def _entries(obj: dict, field: str) -> list:
    """
    Return the entries of a list field that may be missing, null or damaged.

    Args:
        obj: Gramps JSON dict.
        field: Name of the list field.

    Returns:
        The stored list, or an empty one.
    """
    entries = obj.get(field)
    return entries if isinstance(entries, list) else []


def _is_handle(value: Any) -> bool:
    """Return whether a JSON value can be the handle of an object."""
    return isinstance(value, str) and bool(value)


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
        for handle in _entries(obj, field)
        if _is_handle(handle)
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
        for entry in _entries(obj, field):
            if not isinstance(entry, dict):
                # Reason: a null entry refers to nothing.
                continue
            children.append(entry)
            references.update(
                (ref_class, entry[key])
                for key, ref_class in single_handles.items()
                if _is_handle(entry.get(key))
            )
            if field in _LISTS_WITH_ATTRIBUTES:
                attributes = _entries(entry, "attribute_list")
                children.extend(a for a in attributes if isinstance(a, dict))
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
    name = person.get("primary_name")
    return (
        _listed_handles(person, _PERSON_HANDLE_LISTS)
        | _listed_handles(name if isinstance(name, dict) else {}, _HANDLE_LISTS)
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
    place = {("Place", event["place"])} if _is_handle(event.get("place")) else set()
    return (
        place
        | _listed_handles(event, _EVENT_HANDLE_LISTS)
        | _child_references(event, _EVENT_CHILD_LISTS)
    )


def family_references(family: dict) -> Set[Tuple[str, str]]:
    """
    Return everything a family refers to, directly or in embedded objects.

    Args:
        family: Gramps family JSON dict.

    Returns:
        Set of (class name, handle) tuples, like the result of
        Family.get_referenced_handles_recursively() in Gramps.
    """
    parents = {
        ("Person", family[name])
        for name in ("father_handle", "mother_handle")
        if _is_handle(family.get(name))
    }
    return (
        parents
        | _listed_handles(family, {**_HANDLE_LISTS, "tag_list": "Tag"})
        | _child_references(family, _FAMILY_CHILD_LISTS)
    )


def note_references(note: dict) -> Set[Tuple[str, str]]:
    """
    Return the tags of a note and the objects its text links to.

    Args:
        note: Gramps note JSON dict.

    Returns:
        Set of (class name, handle) tuples, like the result of
        Note.get_referenced_handles_recursively() in Gramps.
    """
    references = _listed_handles(note, {"tag_list": "Tag"})
    text = note.get("text")
    for tag in _entries(text, "tags") if isinstance(text, dict) else []:
        value = tag.get("value") if isinstance(tag, dict) else None
        if isinstance(value, str) and value.startswith("gramps://"):
            parts = value[len("gramps://") :].split("/", 2)
            if len(parts) == 3 and parts[1] == "handle" and parts[2]:
                references.add((parts[0], parts[2]))
    return references


def citation_references(citation: dict) -> Set[Tuple[str, str]]:
    """
    Return everything a citation refers to, directly or in embedded objects.

    Args:
        citation: Gramps citation JSON dict.

    Returns:
        Set of (class name, handle) tuples, like the result of
        Citation.get_referenced_handles_recursively() in Gramps.
    """
    source = citation.get("source_handle")
    return (
        ({("Source", source)} if _is_handle(source) else set())
        | _listed_handles(citation, _NOTES_AND_TAGS)
        | _child_references(citation, {"media_list": {"ref": "Media"}})
    )


def source_references(source: dict) -> Set[Tuple[str, str]]:
    """
    Return everything a source refers to, directly or in embedded objects.

    Args:
        source: Gramps source JSON dict.

    Returns:
        Set of (class name, handle) tuples, like the result of
        Source.get_referenced_handles_recursively() in Gramps.
    """
    return _listed_handles(source, _NOTES_AND_TAGS) | _child_references(
        source, _SOURCE_CHILD_LISTS
    )


def place_references(place: dict) -> Set[Tuple[str, str]]:
    """
    Return everything a place refers to, directly or in embedded objects.

    Args:
        place: Gramps place JSON dict.

    Returns:
        Set of (class name, handle) tuples, like the result of
        Place.get_referenced_handles_recursively() in Gramps.
    """
    return _listed_handles(
        place, {**_HANDLE_LISTS, "tag_list": "Tag"}
    ) | _child_references(place, _PLACE_CHILD_LISTS)


def media_references(media: dict) -> Set[Tuple[str, str]]:
    """
    Return everything a media object refers to, directly or in its attributes.

    Args:
        media: Gramps media JSON dict.

    Returns:
        Set of (class name, handle) tuples, like the result of
        Media.get_referenced_handles_recursively() in Gramps.
    """
    return _listed_handles(
        media, {**_HANDLE_LISTS, "tag_list": "Tag"}
    ) | _child_references(media, {"attribute_list": {}})


def repository_references(repository: dict) -> Set[Tuple[str, str]]:
    """
    Return everything a repository refers to, directly or in its addresses.

    Args:
        repository: Gramps repository JSON dict.

    Returns:
        Set of (class name, handle) tuples, like the result of
        Repository.get_referenced_handles_recursively() in Gramps.
    """
    return _listed_handles(repository, _NOTES_AND_TAGS) | _child_references(
        repository, {"address_list": {}}
    )


# Table -> Gramps class of its objects and the function that lists their references
REFERENCES_BY_TABLE: Dict[str, Tuple[str, Callable[[dict], Set[Tuple[str, str]]]]] = {
    "person": ("Person", person_references),
    "family": ("Family", family_references),
    "event": ("Event", event_references),
    "note": ("Note", note_references),
    "citation": ("Citation", citation_references),
    "source": ("Source", source_references),
    "place": ("Place", place_references),
    "media": ("Media", media_references),
    "repository": ("Repository", repository_references),
}


def write_references(
    conn: sqlite3.Connection, table: str, handle: str, obj: dict
) -> None:
    """
    Replace the outgoing reference rows of an object by those its JSON justifies.

    Rows of other objects that point to this one are not touched.

    Args:
        conn: SQLite connection (transaction managed by caller).
        table: Table of the object, e.g. "person".
        handle: DB handle of the object.
        obj: Complete Gramps JSON of the object.
    """
    delete_references(conn, handle)
    if table not in REFERENCES_BY_TABLE:
        return
    obj_class, references = REFERENCES_BY_TABLE[table]
    conn.executemany(
        "INSERT INTO reference (obj_handle, obj_class, ref_handle, ref_class) "
        "VALUES (?, ?, ?, ?)",
        [
            (handle, obj_class, ref_handle, ref_class)
            for ref_class, ref_handle in sorted(references(obj))
        ],
    )


def delete_references(conn: sqlite3.Connection, handle: str) -> None:
    """
    Delete the outgoing reference rows of an object.

    Rows that point to the object stay, as in Gramps: they belong to other
    objects, and are right as long as the JSON of these still names the handle.

    Args:
        conn: SQLite connection (transaction managed by caller).
        handle: DB handle of the object.
    """
    conn.execute("DELETE FROM reference WHERE obj_handle=?", (handle,))


def repair_references(conn: sqlite3.Connection, dry_run: bool) -> Tuple[int, int]:
    """
    Correct the reference rows of a whole tree, like Rebuild Reference Maps.

    Rows of objects with damaged JSON, with a handle SQLite cannot store, and of
    classes this module does not know, are not touched.

    Args:
        conn: SQLite connection (transaction managed by caller).
        dry_run: If True, only count.

    Returns:
        Number of objects read, and number of objects with wrong rows, including
        objects that no longer exist.
    """
    scanned = fixed = 0
    for table, (obj_class, references) in REFERENCES_BY_TABLE.items():
        orphans = (
            f"FROM reference WHERE obj_class=? AND obj_handle NOT IN "
            f"(SELECT handle FROM {table})"
        )
        fixed += conn.execute(
            f"SELECT COUNT(DISTINCT obj_handle) {orphans}", (obj_class,)
        ).fetchone()[0]
        if not dry_run:
            conn.execute(f"DELETE {orphans}", (obj_class,))
        for handle, data in conn.execute(f"SELECT handle, json_data FROM {table}"):
            scanned += 1
            try:
                obj = json.loads(data)
            except (TypeError, ValueError):
                continue
            if not isinstance(obj, dict):
                continue
            rows = conn.execute(
                "SELECT obj_class, ref_class, ref_handle FROM reference "
                "WHERE obj_handle=?",
                (handle,),
            )
            expected = [(obj_class, *target) for target in references(obj)]
            try:
                "".join(str(row[2]) for row in expected).encode()
            except UnicodeEncodeError:
                continue
            if sorted(map(tuple, rows), key=repr) == sorted(expected, key=repr):
                continue
            fixed += 1
            if not dry_run:
                write_references(conn, table, handle, obj)
    return scanned, fixed

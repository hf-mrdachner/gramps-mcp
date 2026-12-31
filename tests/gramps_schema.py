"""
The SQLite schema that Gramps 6.0 creates, for test databases.

Taken from ``_create_schema`` and ``_create_secondary_columns`` in
gramps/plugins/db/dbapi/dbapi.py and the ``get_schema`` methods in
gramps/gen/lib (branch maintenance/gramps60).
"""

import json
import sqlite3
from typing import Any, Iterator, List, Tuple

# Reason: no column has a default. Code that leaves one out stores NULL, which a
# default in the tests would hide.
SCHEMA = """
CREATE TABLE person (
    handle VARCHAR(50) PRIMARY KEY NOT NULL,
    given_name TEXT, surname TEXT, json_data TEXT,
    gramps_id TEXT, gender INTEGER,
    death_ref_index INTEGER, birth_ref_index INTEGER,
    change INTEGER, private INTEGER
);
CREATE TABLE family (
    handle VARCHAR(50) PRIMARY KEY NOT NULL,
    json_data TEXT, gramps_id TEXT,
    father_handle VARCHAR(50), mother_handle VARCHAR(50),
    change INTEGER, private INTEGER
);
CREATE TABLE source (
    handle VARCHAR(50) PRIMARY KEY NOT NULL,
    json_data TEXT, gramps_id TEXT,
    title TEXT, author TEXT, pubinfo TEXT, abbrev TEXT,
    change INTEGER, private INTEGER
);
CREATE TABLE citation (
    handle VARCHAR(50) PRIMARY KEY NOT NULL,
    json_data TEXT, gramps_id TEXT,
    page TEXT, confidence INTEGER, source_handle VARCHAR(50),
    change INTEGER, private INTEGER
);
CREATE TABLE event (
    handle VARCHAR(50) PRIMARY KEY NOT NULL,
    json_data TEXT, gramps_id TEXT,
    description TEXT, place VARCHAR(50),
    change INTEGER, private INTEGER
);
CREATE TABLE media (
    handle VARCHAR(50) PRIMARY KEY NOT NULL,
    json_data TEXT, gramps_id TEXT,
    path TEXT, mime TEXT, desc TEXT, checksum TEXT,
    change INTEGER, private INTEGER
);
CREATE TABLE place (
    handle VARCHAR(50) PRIMARY KEY NOT NULL,
    enclosed_by VARCHAR(50), json_data TEXT, gramps_id TEXT,
    title TEXT, long TEXT, lat TEXT, code TEXT,
    change INTEGER, private INTEGER
);
CREATE TABLE repository (
    handle VARCHAR(50) PRIMARY KEY NOT NULL,
    json_data TEXT, gramps_id TEXT, name TEXT,
    change INTEGER, private INTEGER
);
CREATE TABLE note (
    handle VARCHAR(50) PRIMARY KEY NOT NULL,
    json_data TEXT, gramps_id TEXT, format INTEGER,
    change INTEGER, private INTEGER
);
CREATE TABLE tag (
    handle VARCHAR(50) PRIMARY KEY NOT NULL,
    json_data TEXT, name TEXT, color VARCHAR(13), priority INTEGER,
    change INTEGER
);
CREATE TABLE reference (
    obj_handle VARCHAR(50), obj_class TEXT,
    ref_handle VARCHAR(50), ref_class TEXT
);
CREATE TABLE name_group (
    name VARCHAR(50) PRIMARY KEY NOT NULL, grouping TEXT
);
CREATE TABLE metadata (
    setting VARCHAR(50) PRIMARY KEY NOT NULL, json_data TEXT, value BLOB
);
CREATE TABLE gender_stats (
    given_name TEXT, female INTEGER, male INTEGER, unknown INTEGER
);
CREATE INDEX person_gramps_id ON person(gramps_id);
CREATE INDEX person_surname ON person(surname);
CREATE INDEX person_given_name ON person(given_name);
CREATE INDEX source_title ON source(title);
CREATE INDEX source_gramps_id ON source(gramps_id);
CREATE INDEX citation_page ON citation(page);
CREATE INDEX citation_gramps_id ON citation(gramps_id);
CREATE INDEX media_desc ON media(desc);
CREATE INDEX media_gramps_id ON media(gramps_id);
CREATE INDEX place_title ON place(title);
CREATE INDEX place_enclosed_by ON place(enclosed_by);
CREATE INDEX place_gramps_id ON place(gramps_id);
CREATE INDEX tag_name ON tag(name);
CREATE INDEX reference_ref_handle ON reference(ref_handle);
CREATE INDEX family_gramps_id ON family(gramps_id);
CREATE INDEX event_gramps_id ON event(gramps_id);
CREATE INDEX repository_gramps_id ON repository(gramps_id);
CREATE INDEX note_gramps_id ON note(gramps_id);
CREATE INDEX reference_obj_handle ON reference(obj_handle);
"""


def _expected_value(column: str, obj: dict) -> Any:
    """
    Return the value Gramps stores in a column for an object.

    Args:
        column: Column name.
        obj: JSON of the object.

    Returns:
        The column value.
    """
    if column in ("given_name", "surname"):
        name = obj["primary_name"]
        if column == "given_name":
            return name["first_name"]
        surnames = name["surname_list"]
        return surnames[0]["surname"] if surnames else ""
    if column == "enclosed_by":
        # Reason: Gramps finds the top-level places by the empty string.
        return obj["placeref_list"][0]["ref"] if obj["placeref_list"] else ""
    value = obj[column]
    return int(value) if isinstance(value, bool) else value


def column_mismatches(conn: sqlite3.Connection, table: str) -> List[str]:
    """
    Compare the columns of all rows with the JSON, as Gramps would fill them.

    Args:
        conn: SQLite connection with the row factory sqlite3.Row.
        table: Name of an object table.

    Returns:
        Description of each column that differs.
    """
    mismatches: List[str] = []
    for row in conn.execute(f"SELECT * FROM {table}"):
        obj = json.loads(row["json_data"])
        for column in row.keys():
            if column == "json_data":
                continue
            expected = _expected_value(column, obj)
            if row[column] != expected:
                mismatches.append(
                    f"{row['handle']}.{column}: {row[column]!r}, not {expected!r}"
                )
    return mismatches


# Key of a handle or a list of handles -> class of the objects it refers to
_HANDLE_KEYS = {
    "citation_list": "Citation",
    "note_list": "Note",
    "tag_list": "Tag",
    "family_list": "Family",
    "parent_family_list": "Family",
    "father_handle": "Person",
    "mother_handle": "Person",
    "source_handle": "Source",
    "place": "Place",
    "famc": "Family",
}
# Class of an embedded reference -> class of the object in its "ref"
_REF_CLASSES = {
    "ChildRef": "Person",
    "EventRef": "Event",
    "MediaRef": "Media",
    "PersonRef": "Person",
    "PlaceRef": "Place",
    "RepoRef": "Repository",
}


def _handles(value: Any) -> Iterator[Tuple[str, str]]:
    """
    Find all references in the JSON of an object, whatever its type.

    Deliberately not based on the code under test.

    Args:
        value: Any part of the JSON.

    Yields:
        Class and handle of each object referred to.
    """
    if isinstance(value, list):
        for item in value:
            yield from _handles(item)
    if not isinstance(value, dict):
        return
    if value.get("_class") in _REF_CLASSES and value["ref"]:
        yield _REF_CLASSES[value["_class"]], value["ref"]
    for key, item in value.items():
        if key in _HANDLE_KEYS:
            handles = item if isinstance(item, list) else [item]
            yield from ((_HANDLE_KEYS[key], handle) for handle in handles if handle)
        elif key == "value" and str(item).startswith("gramps://"):
            cls, _, handle = item[len("gramps://") :].split("/")
            yield cls, handle
        else:
            yield from _handles(item)


def reference_mismatches(conn: sqlite3.Connection) -> List[str]:
    """
    Compare the whole reference table with the JSON of all objects.

    Args:
        conn: SQLite connection.

    Returns:
        Description of each row that is missing, duplicated or outdated.
    """
    expected = []
    for cls in (*set(_HANDLE_KEYS.values()), "Event", "Media", "Repository"):
        for handle, data in conn.execute(f"SELECT handle, json_data FROM {cls}"):
            targets = set(_handles(json.loads(data)))
            expected += [(handle, cls, ref, ref_cls) for ref_cls, ref in targets]
    rows = [tuple(row) for row in conn.execute("SELECT * FROM reference")]
    mismatches = [f"missing: {row}" for row in expected if row not in rows]
    mismatches += [f"outdated: {row}" for row in rows if row not in expected]
    mismatches += [f"duplicate: {row}" for row in set(rows) if rows.count(row) > 1]
    return sorted(mismatches)

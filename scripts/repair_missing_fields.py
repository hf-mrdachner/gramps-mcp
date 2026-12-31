"""
Repair script: complete Gramps SQLite objects that Gramps cannot load.

Gramps rebuilds an object from exactly the keys that are stored. One object with
a missing field or class makes it fail for the whole table, e.g. in "Rebuild
Reference Maps" or the Citations view.

Strategy
--------
* **Objects** - every object is completed at every nesting level with the same
  code that writes new objects: missing fields, classes and types get the
  defaults of Gramps, a plain string becomes the object it stands for, and
  attributes of sources and citations get their own class.  Values that are
  stored are kept or converted.  An object that is already complete is not
  touched.  What cannot be converted is reported with its place and stays.

* **Doubtful types** - notes and repositories that may have got a wrong type from
  an earlier version of the tools are listed, but not changed.

* **Reference table** — the rows Gramps reads backlinks from are compared with
  the JSON of each object, and rows of deleted objects are removed, because they
  crash the References tab.  Same result as "Rebuild Reference Maps" in Gramps.

* **Shared handles** - objects of different types with the same handle are
  listed, but not changed.

Run while Gramps Desktop is **closed**.

Usage:
    uv run python scripts/repair_missing_fields.py <path/to/sqlite.db>
    uv run python scripts/repair_missing_fields.py <path/to/sqlite.db> --dry-run
"""

import argparse
import json
import re
import sqlite3
import sys
from typing import Any, Dict, List, Optional, Tuple

from gramps_mcp._gramps_check import find_problems
from gramps_mcp._gramps_objects import complete_object
from gramps_mcp._gramps_reference_repair import repair_references, shared_handles
from gramps_mcp._gramps_schema import OBJECT_CLASS
from gramps_mcp._gramps_sqlite import _secondaries
from gramps_mcp._gramps_types import type_name

# ---------------------------------------------------------------------------
# Per-table repair
# ---------------------------------------------------------------------------


def repair_object(obj_type: str, data: Dict) -> bool:
    """
    Complete a single raw Gramps JSON dict in place, at every nesting level.

    Args:
        obj_type: Table of the object, e.g. "person".
        data: Gramps JSON of the object.

    Returns:
        True if anything was missing or had the wrong form.
    """
    completed = complete_object(OBJECT_CLASS[obj_type], data, strict=False)
    if completed == data:
        return False
    data.clear()
    data.update(completed)
    return True


_TABLES = [
    "person",
    "family",
    "event",
    "citation",
    "source",
    "media",
    "place",
    "note",
    "repository",
]


def _load_object(table: str, handle: str, json_data: Any) -> Optional[Dict]:
    """
    Parse the JSON of a row, with a warning if it holds no object.

    Args:
        table: Table name, for the warning.
        handle: Handle of the row, for the warning.
        json_data: Content of the json_data column.

    Returns:
        The object, or None if the row has to be skipped.
    """
    try:
        data = json.loads(json_data)
    except Exception as exc:
        print(f"  WARN: {table}/{handle}: JSON parse error: {exc}")
        return None
    if not isinstance(data, dict):
        print(f"  WARN: {table}/{handle}: JSON is not an object")
        return None
    return data


def repair_table(
    conn: sqlite3.Connection,
    table: str,
    dry_run: bool,
) -> Tuple[int, int]:
    """Scan all rows in *table*, repair, write back if changed."""
    rows = conn.execute(
        f"SELECT handle, json_data, gramps_id FROM {table}"  # noqa: S608
    ).fetchall()
    fixed = 0
    for handle, json_data, gramps_id in rows:
        data = _load_object(table, handle, json_data)
        if data is None:
            continue
        label = f"{table}/{handle} ({gramps_id})"
        # Reason: one damaged row must not undo the repair of all others.
        try:
            changed = repair_object(table, data)
            repaired = json.dumps(data, ensure_ascii=False)
            # Reason: fails for text SQLite cannot store, also in a dry run.
            repaired.encode()
            if changed and not dry_run:
                conn.execute(
                    f"UPDATE {table} SET json_data=? WHERE handle=?",  # noqa: S608
                    (repaired, handle),
                )
            problems = find_problems(OBJECT_CLASS[table], data)
        except Exception as exc:
            print(f"  WARN: {label}: skipped, {type(exc).__name__}")
            continue
        fixed += changed
        for path, problem in problems:
            print(f"  WARN: {label}: cannot repair: {path} {problem}")
    return len(rows), fixed


def _expected_columns(table: str, handle: str, data: Dict) -> Optional[Dict[str, Any]]:
    """
    Return the values the indexed columns of a row should have.

    Args:
        table: Table name.
        handle: Handle of the row, for the warning.
        data: Gramps JSON of the row.

    Returns:
        Column values, or None if the JSON is too damaged to tell them.
    """
    try:
        columns = _secondaries(table, data)
        for value in columns.values():
            str(value).encode()
    except (AttributeError, TypeError, ValueError):
        columns = {"json_data": None, "": []}
    if any(isinstance(value, (dict, list)) for value in columns.values()):
        print(f"  WARN: {table}/{handle}: columns not checked, the JSON is damaged")
        return None
    return columns


# Table -> type number an earlier version wrote -> type it stood for
_FORMER_TYPES: Dict[str, Dict[int, str]] = {
    "note": {
        9: "Source Note",
        10: "Source Reference Note",
        11: "Citation Note",
        12: "Event Note",
        13: "Event Reference Note",
        20: "Family Note",
        21: "HTML code",
    },
    "repository": {
        4: "National Archive",
        5: "Regional Archive",
        6: "Institutional Archive",
        7: "Specialty Archive",
        8: "Published Work",
        9: "Personal Collection",
    },
}
# Reason: the tools create handles like this, Gramps shorter ones.
_TOOL_HANDLE = re.compile(r"[0-9a-f]{32}")


def list_doubtful_types(conn: sqlite3.Connection) -> List[str]:
    """
    List notes and repositories whose type an earlier version may have got wrong.

    Earlier versions used other numbers than Gramps for some types. The number
    alone does not tell whether it is right, so nothing is changed.

    Args:
        conn: SQLite connection.

    Returns:
        One line per object with its ID, the type Gramps shows and the type that
        may have been meant.
    """
    lines = []
    for table, meant in _FORMER_TYPES.items():
        rows = conn.execute(
            f"SELECT handle, gramps_id, json_data FROM {table} "  # noqa: S608
            "ORDER BY gramps_id"
        )
        for handle, gramps_id, json_data in rows:
            if not _TOOL_HANDLE.fullmatch(str(handle)):
                continue
            try:
                stored = json.loads(json_data)["type"]
                number, text = stored["value"], stored.get("string")
            except (AttributeError, KeyError, TypeError, ValueError):
                continue
            if not text and isinstance(number, int) and number in meant:
                lines.append(
                    f"{table} {gramps_id}: Gramps shows '{type_name(stored)}', "
                    f"may have been meant as '{meant[number]}'"
                )
    return lines


def repair_person_secondary_columns(
    conn: sqlite3.Connection,
    dry_run: bool,
) -> Tuple[int, int]:
    """
    Fix person.surname and person.given_name secondary columns that are NULL.

    Gramps' get_surname_list() reads the surname column directly; NULL causes
    changenames.py to crash on name.strip().
    """
    rows = conn.execute(
        "SELECT handle, json_data FROM person WHERE surname IS NULL OR given_name IS NULL"  # noqa: S608
    ).fetchall()
    fixed = 0
    for handle, jdata in rows:
        data = _load_object("person", handle, jdata)
        if data is None:
            continue
        columns = _expected_columns("person", handle, data)
        if columns is None:
            continue
        fixed += 1
        if not dry_run:
            conn.execute(
                "UPDATE person SET surname=?, given_name=? WHERE handle=?",  # noqa: S608
                (columns["surname"], columns["given_name"], handle),
            )
    return len(rows), fixed


def repair_family_secondary_columns(
    conn: sqlite3.Connection,
    dry_run: bool,
) -> Tuple[int, int]:
    """
    Fix family.father_handle / family.mother_handle columns that drifted from json_data.

    A partial put("family", ...) that omitted father_handle/mother_handle used
    to blank or stale these secondary columns while json_data (the merged,
    authoritative record) kept the correct value — see _secondaries() in
    _gramps_sqlite.py, now fixed to read from the merged JSON on write. This
    repairs rows written before that fix.
    """
    rows = conn.execute(
        "SELECT handle, json_data, father_handle, mother_handle FROM family"  # noqa: S608
    ).fetchall()
    fixed = 0
    for handle, jdata, col_father, col_mother in rows:
        data = _load_object("family", handle, jdata)
        if data is None:
            continue
        columns = _expected_columns("family", handle, data)
        if columns is None:
            continue
        json_father, json_mother = columns["father_handle"], columns["mother_handle"]
        col_father = col_father or None
        col_mother = col_mother or None
        if col_father == json_father and col_mother == json_mother:
            continue
        fixed += 1
        if not dry_run:
            conn.execute(
                "UPDATE family SET father_handle=?, mother_handle=? WHERE handle=?",  # noqa: S608
                (json_father, json_mother, handle),
            )
    return len(rows), fixed


def _repair_single_ref_column(
    conn: sqlite3.Connection,
    table: str,
    column: str,
    dry_run: bool,
) -> Tuple[int, int]:
    """
    Fix a single reference-type secondary column that drifted from json_data.

    Normalizes both sides with ``or None`` before comparing — this treats
    Gramps Desktop's native "" placeholder and a genuinely missing value as
    equivalent, so rows never touched by our tool are never flagged.
    """
    rows = conn.execute(
        f"SELECT handle, json_data, {column} FROM {table}"  # noqa: S608
    ).fetchall()
    fixed = 0
    for handle, jdata, col_val in rows:
        data = _load_object(table, handle, jdata)
        if data is None:
            continue
        columns = _expected_columns(table, handle, data)
        if columns is None:
            continue
        json_val = columns[column]
        if (col_val or None) == (json_val or None):
            continue
        fixed += 1
        if not dry_run:
            conn.execute(
                f"UPDATE {table} SET {column}=? WHERE handle=?",  # noqa: S608
                (json_val, handle),
            )
    return len(rows), fixed


def repair_event_secondary_columns(
    conn: sqlite3.Connection,
    dry_run: bool,
) -> Tuple[int, int]:
    """
    Fix event.place columns that drifted from json_data.

    Same root cause as repair_family_secondary_columns, but triggered far
    more often in practice: merge/citation-linking tools frequently patch a
    single unrelated field on an event, which used to blank/stale `place`.
    """
    return _repair_single_ref_column(conn, "event", "place", dry_run)


def repair_citation_secondary_columns(
    conn: sqlite3.Connection,
    dry_run: bool,
) -> Tuple[int, int]:
    """Fix citation.source_handle columns that drifted from json_data."""
    return _repair_single_ref_column(conn, "citation", "source_handle", dry_run)


def repair_place_secondary_columns(
    conn: sqlite3.Connection,
    dry_run: bool,
) -> Tuple[int, int]:
    """
    Fix place.enclosed_by columns that are NULL or drifted from json_data.

    Unlike the other reference columns, NULL is wrong here: Gramps' place tree
    starts at the places whose enclosed_by is the empty string, so a place with
    NULL or a deleted parent vanishes together with everything below it.
    """
    rows = conn.execute(
        "SELECT handle, json_data, enclosed_by FROM place"  # noqa: S608
    ).fetchall()
    fixed = 0
    for handle, jdata, col_val in rows:
        data = _load_object("place", handle, jdata)
        if data is None:
            continue
        columns = _expected_columns("place", handle, data)
        if columns is None:
            continue
        json_val = columns["enclosed_by"]
        if col_val == json_val:
            continue
        fixed += 1
        if not dry_run:
            conn.execute(
                "UPDATE place SET enclosed_by=? WHERE handle=?",  # noqa: S608
                (json_val, handle),
            )
    return len(rows), fixed


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def main() -> None:
    """Run the repair against the given Gramps SQLite database."""
    parser = argparse.ArgumentParser(
        description="Repair missing fields, columns and backlinks in a Gramps "
        "SQLite database."
    )
    parser.add_argument("db_path", help="Path to the Gramps sqlite.db file")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Scan and report without writing anything",
    )
    args = parser.parse_args()
    # Reason: a character the output cannot show must not undo the repair.
    sys.stdout.reconfigure(errors="backslashreplace")

    print(f"{'[DRY RUN] ' if args.dry_run else ''}Repairing: {args.db_path}")

    conn = sqlite3.connect(args.db_path)
    conn.row_factory = sqlite3.Row

    total_fixed = 0
    try:
        with conn:
            for table in _TABLES:
                scanned, fixed = repair_table(conn, table, args.dry_run)
                status = "would fix" if args.dry_run else "fixed"
                print(f"  {table:12s}: scanned {scanned:5d}  {status} {fixed}")
                total_fixed += fixed
            scanned, fixed = repair_person_secondary_columns(conn, args.dry_run)
            status = "would fix" if args.dry_run else "fixed"
            print(f"  {'person.cols':12s}: scanned {scanned:5d}  {status} {fixed}")
            total_fixed += fixed
            scanned, fixed = repair_family_secondary_columns(conn, args.dry_run)
            status = "would fix" if args.dry_run else "fixed"
            print(f"  {'family.cols':12s}: scanned {scanned:5d}  {status} {fixed}")
            total_fixed += fixed
            scanned, fixed = repair_event_secondary_columns(conn, args.dry_run)
            status = "would fix" if args.dry_run else "fixed"
            print(f"  {'event.cols':12s}: scanned {scanned:5d}  {status} {fixed}")
            total_fixed += fixed
            scanned, fixed = repair_citation_secondary_columns(conn, args.dry_run)
            status = "would fix" if args.dry_run else "fixed"
            print(f"  {'citation.cols':12s}: scanned {scanned:5d}  {status} {fixed}")
            total_fixed += fixed
            scanned, fixed = repair_place_secondary_columns(conn, args.dry_run)
            status = "would fix" if args.dry_run else "fixed"
            print(f"  {'place.cols':12s}: scanned {scanned:5d}  {status} {fixed}")
            total_fixed += fixed
            scanned, fixed = repair_references(conn, args.dry_run)
            status = "would fix" if args.dry_run else "fixed"
            print(f"  {'references':12s}: scanned {scanned:5d}  {status} {fixed}")
            total_fixed += fixed
            doubtful = list_doubtful_types(conn)
            shared = shared_handles(conn)
    finally:
        conn.close()

    if doubtful:
        print(
            f"\nType possibly wrong, please check ({len(doubtful)}, nothing changed).\n"
            "Earlier versions of the tools stored some types under a wrong number.\n"
            "Records written since the correction are right, but are listed too."
        )
        for line in doubtful:
            print(f"  {line}")
    if shared:
        print(
            f"\nWARNING: handles used in more than one table ({len(shared)}, nothing "
            "changed).\nSaving one of these objects in Gramps Desktop can remove the "
            "backlinks of the other\nagain. Then run this script once more."
        )
        for line in shared:
            print(f"  {line}")

    verb = "Would fix" if args.dry_run else "Fixed"
    print(f"\n{verb} {total_fixed} object(s) total.")
    if args.dry_run and total_fixed > 0:
        print("Re-run without --dry-run to apply changes.")


if __name__ == "__main__":
    main()

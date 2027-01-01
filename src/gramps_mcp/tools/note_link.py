"""
Note-link MCP tools — SQLite-only tools for linking, creating, and updating
notes on persons, families and places without replacing note_list wholesale.

add_note_to_person / add_note_to_family / add_note_to_place behave as an upsert:
  - note_handle/note_gramps_id only          -> link an existing note
  - text/type only                           -> create a new note and link it
  - note_handle/note_gramps_id + text/type   -> update the existing note's
                                                 content and ensure it's linked

All tools require the SQLite backend (GrampsSqliteClient) and use injectable
db= parameters for testability (same pattern as link_edit.py/citation_link.py).
"""

import json
import sqlite3
from typing import Any, List, Optional, Tuple

from mcp.types import TextContent

from gramps_mcp.client import GrampsAPIError
from gramps_mcp.tools._sqlite_helpers import (
    _read_object,
    _require_sqlite_db,
    _resolve_handle,
    _write_object,
    _write_person,
)


def _find_note(
    conn: Any, note_handle: Optional[str], note_gramps_id: Optional[str]
) -> Tuple[str, Optional[str]]:
    """
    Find an existing note by handle or Gramps ID.

    Args:
        conn: Open sqlite3.Connection.
        note_handle: Handle of the note, or None.
        note_gramps_id: Gramps ID of the note, or None.

    Returns:
        Tuple of (note_handle, note_gramps_id).

    Raises:
        GrampsAPIError: If the note doesn't exist.
    """
    handle = _resolve_handle(conn, "note", note_handle, note_gramps_id, "Note")
    # _resolve_handle only confirms existence when gramps_id is given; when a
    # raw handle is passed directly it returns it without a DB lookup, so we
    # must verify the note exists here in both code paths.
    row = conn.execute(
        "SELECT gramps_id FROM note WHERE handle = ?", (handle,)
    ).fetchone()
    if not row:
        raise GrampsAPIError(f"Note with handle '{handle}' not found")
    return handle, row[0]


def _add_note(
    db: Any,
    table: str,
    owner_handle: Optional[str],
    owner_gramps_id: Optional[str],
    note_handle: Optional[str],
    note_gramps_id: Optional[str],
    text: Optional[str],
    type: Optional[str],
) -> List[TextContent]:
    """
    Link a note to an object, creating or updating the note if text/type is given.

    Shared by all add_note_to_* tools. The note and the link are written in one
    transaction.

    Args:
        db: GrampsSqliteDB instance, or None for the open database.
        table: Table of the object, which also names the tool and its parameters
            (e.g. 'person').
        owner_handle: Handle of the object.
        owner_gramps_id: Gramps ID of the object (alternative to owner_handle).
        note_handle: Handle of an existing note, or None.
        note_gramps_id: Gramps ID of an existing note, or None.
        text: New note text, or None to leave it untouched.
        type: New note type, or None to leave it untouched.

    Returns:
        List[TextContent] with JSON result.

    Raises:
        GrampsAPIError: If backend is not SQLite or read-only, object/note not
                        found, neither an identifier nor text/type is given, or
                        on write errors.
    """
    db = _require_sqlite_db(db, f"add_note_to_{table}")
    conn = db._conn

    label = table.title()
    owner_handle = _resolve_handle(conn, table, owner_handle, owner_gramps_id, label)
    owner = _read_object(conn, table, owner_handle, label)

    exists = bool(note_handle or note_gramps_id)
    note = {k: v for k, v in (("text", text), ("type", type)) if v is not None}
    if not exists and not note:
        raise GrampsAPIError("note_handle/note_gramps_id or text/type is required")

    if exists:
        note_handle, note_gramps_id = _find_note(conn, note_handle, note_gramps_id)
    else:
        note_handle = db.new_handle()
    if "text" in note:
        note["text"] = {"string": text}

    note_list = owner.get("note_list") or []
    linked = note_handle in note_list
    if note:
        result = "updated" if exists else "created"
    else:
        result = "no_change" if linked else "linked"

    if note or not linked:
        db.require_writable()
    try:
        with conn:
            # Reason: put() commits, so the link has to be written before the note.
            # If put() fails, leaving this block undoes the link.
            if not linked:
                note_list = [*note_list, note_handle]
                owner["note_list"] = note_list
                if table == "person":
                    _write_person(conn, owner_handle, owner)
                else:
                    _write_object(conn, table, owner_handle, owner)
            if note:
                stored = db.put("note", {"handle": note_handle, **note})
                note_gramps_id = stored.get("gramps_id")
    except sqlite3.Error as exc:
        raise GrampsAPIError(
            f"SQLite write error for {table}/{owner_handle}: {exc}"
        ) from exc

    return [
        TextContent(
            type="text",
            text=json.dumps(
                {
                    "result": result,
                    "note_handle": note_handle,
                    "note_gramps_id": note_gramps_id,
                    f"{table}_handle": owner_handle,
                    "note_count": len(note_list),
                },
                ensure_ascii=False,
            ),
        )
    ]


async def add_note_to_person_tool(
    person_handle: Optional[str] = None,
    person_gramps_id: Optional[str] = None,
    note_handle: Optional[str] = None,
    note_gramps_id: Optional[str] = None,
    text: Optional[str] = None,
    type: Optional[str] = None,
    db: Any = None,
) -> List[TextContent]:
    """
    Link a note to a person, creating or updating the note in the same call.

    Three modes, selected by which parameters are given:
      - note_handle/note_gramps_id only: link an existing note (idempotent,
        result='no_change' if already linked).
      - text/type only: create a new note and link it (result='created').
      - note_handle/note_gramps_id + text and/or type: overwrite the
        existing note's content, then ensure it's linked (result='updated').

    Args:
        person_handle: Handle of the person.
        person_gramps_id: Gramps ID of the person (alternative to person_handle).
        note_handle: Handle of an existing note to link or update.
        note_gramps_id: Gramps ID of an existing note (alternative to note_handle).
        text: Note text. Required when note_handle/note_gramps_id are both omitted.
        type: Note type (e.g. 'Research'). Required when note_handle/note_gramps_id
            are both omitted.
        db: GrampsSqliteDB instance (injected for tests; None uses get_client()).

    Returns:
        List[TextContent] with JSON result.

    Raises:
        GrampsAPIError: If backend is not SQLite, person/note not found, or
                        neither an identifier nor text/type is given.
    """
    return _add_note(
        db,
        "person",
        person_handle,
        person_gramps_id,
        note_handle,
        note_gramps_id,
        text,
        type,
    )


async def add_note_to_family_tool(
    family_handle: Optional[str] = None,
    family_gramps_id: Optional[str] = None,
    note_handle: Optional[str] = None,
    note_gramps_id: Optional[str] = None,
    text: Optional[str] = None,
    type: Optional[str] = None,
    db: Any = None,
) -> List[TextContent]:
    """
    Link a note to a family, creating or updating the note in the same call.

    Same three modes as add_note_to_person_tool.

    Args:
        family_handle: Handle of the family.
        family_gramps_id: Gramps ID of the family (alternative to family_handle).
        note_handle: Handle of an existing note to link or update.
        note_gramps_id: Gramps ID of an existing note (alternative to note_handle).
        text: Note text. Required when note_handle/note_gramps_id are both omitted.
        type: Note type (e.g. 'Research'). Required when note_handle/note_gramps_id
            are both omitted.
        db: GrampsSqliteDB instance (injected for tests; None uses get_client()).

    Returns:
        List[TextContent] with JSON result.

    Raises:
        GrampsAPIError: If backend is not SQLite, family/note not found, or
                        neither an identifier nor text/type is given.
    """
    return _add_note(
        db,
        "family",
        family_handle,
        family_gramps_id,
        note_handle,
        note_gramps_id,
        text,
        type,
    )


async def add_note_to_place_tool(
    place_handle: Optional[str] = None,
    place_gramps_id: Optional[str] = None,
    note_handle: Optional[str] = None,
    note_gramps_id: Optional[str] = None,
    text: Optional[str] = None,
    type: Optional[str] = None,
    db: Any = None,
) -> List[TextContent]:
    """
    Link a note to a place, creating or updating the note in the same call.

    Same three modes as add_note_to_person_tool.

    Args:
        place_handle: Handle of the place.
        place_gramps_id: Gramps ID of the place (alternative to place_handle).
        note_handle: Handle of an existing note to link or update.
        note_gramps_id: Gramps ID of an existing note (alternative to note_handle).
        text: Note text. Required when note_handle/note_gramps_id are both omitted.
        type: Note type (e.g. 'Research'). Required when note_handle/note_gramps_id
            are both omitted.
        db: GrampsSqliteDB instance (injected for tests; None uses get_client()).

    Returns:
        List[TextContent] with JSON result.

    Raises:
        GrampsAPIError: If backend is not SQLite, place/note not found, or
                        neither an identifier nor text/type is given.
    """
    return _add_note(
        db,
        "place",
        place_handle,
        place_gramps_id,
        note_handle,
        note_gramps_id,
        text,
        type,
    )


async def remove_note_from_person_tool(
    person_handle: Optional[str] = None,
    person_gramps_id: Optional[str] = None,
    note_handle: Optional[str] = None,
    note_gramps_id: Optional[str] = None,
    db: Any = None,
) -> List[TextContent]:
    """
    Remove a note from a person's note_list.

    Does not delete the Note object itself. SQLite backend only.

    Args:
        person_handle: Handle of the person.
        person_gramps_id: Gramps ID of the person (alternative to person_handle).
        note_handle: Handle of the note to unlink.
        note_gramps_id: Gramps ID of the note (alternative to note_handle).
        db: GrampsSqliteDB instance (injected for tests; None uses get_client()).

    Returns:
        List[TextContent] with JSON result, person_handle, note_handle, note_count.

    Raises:
        GrampsAPIError: If backend is not SQLite, handles not found, or note
                        not linked to this person.
    """
    db = _require_sqlite_db(db, "remove_note_from_person")
    conn = db._conn

    person_handle = _resolve_handle(
        conn, "person", person_handle, person_gramps_id, "Person"
    )
    note_handle = _resolve_handle(conn, "note", note_handle, note_gramps_id, "Note")

    person_data = _read_object(conn, "person", person_handle, "Person")
    note_list = person_data.get("note_list", [])

    new_list = [h for h in note_list if h != note_handle]
    if len(new_list) == len(note_list):
        raise GrampsAPIError(
            f"Note '{note_handle}' is not linked to person '{person_handle}'"
        )

    person_data["note_list"] = new_list

    with conn:
        _write_person(conn, person_handle, person_data)

    return [
        TextContent(
            type="text",
            text=json.dumps(
                {
                    "result": "ok",
                    "note_handle": note_handle,
                    "person_handle": person_handle,
                    "note_count": len(new_list),
                },
                ensure_ascii=False,
            ),
        )
    ]


async def remove_note_from_family_tool(
    family_handle: Optional[str] = None,
    family_gramps_id: Optional[str] = None,
    note_handle: Optional[str] = None,
    note_gramps_id: Optional[str] = None,
    db: Any = None,
) -> List[TextContent]:
    """
    Remove a note from a family's note_list.

    Does not delete the Note object itself. SQLite backend only.

    Args:
        family_handle: Handle of the family.
        family_gramps_id: Gramps ID of the family (alternative to family_handle).
        note_handle: Handle of the note to unlink.
        note_gramps_id: Gramps ID of the note (alternative to note_handle).
        db: GrampsSqliteDB instance (injected for tests; None uses get_client()).

    Returns:
        List[TextContent] with JSON result, family_handle, note_handle, note_count.

    Raises:
        GrampsAPIError: If backend is not SQLite, handles not found, or note
                        not linked to this family.
    """
    db = _require_sqlite_db(db, "remove_note_from_family")
    conn = db._conn

    family_handle = _resolve_handle(
        conn, "family", family_handle, family_gramps_id, "Family"
    )
    note_handle = _resolve_handle(conn, "note", note_handle, note_gramps_id, "Note")

    family_data = _read_object(conn, "family", family_handle, "Family")
    note_list = family_data.get("note_list", [])

    new_list = [h for h in note_list if h != note_handle]
    if len(new_list) == len(note_list):
        raise GrampsAPIError(
            f"Note '{note_handle}' is not linked to family '{family_handle}'"
        )

    family_data["note_list"] = new_list

    with conn:
        _write_object(conn, "family", family_handle, family_data)

    return [
        TextContent(
            type="text",
            text=json.dumps(
                {
                    "result": "ok",
                    "note_handle": note_handle,
                    "family_handle": family_handle,
                    "note_count": len(new_list),
                },
                ensure_ascii=False,
            ),
        )
    ]

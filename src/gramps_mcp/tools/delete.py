"""
delete_object MCP tool — cascade-safe deletion for Gramps SQLite databases.

Supports dry-run mode: confirmed=False returns a human-readable summary of
what would be deleted/unlinked without touching the database.
SQLite backend only; raises GrampsAPIError for Web backend.
"""

import json
import sqlite3
from dataclasses import asdict
from typing import Any, Dict, List

from mcp.types import TextContent

from gramps_mcp._gramps_references import delete_all_references
from gramps_mcp._gramps_rows import update_row
from gramps_mcp._gramps_sqlite import _TABLE
from gramps_mcp.client import GrampsAPIError
from gramps_mcp.merge.locking import is_locked, write_lock
from gramps_mcp.merge.records import RecordMergeError

from ._delete_plan import CascadeResult, UnlinkEntry, cascade_plan
from .merge_persons import _error_response
from .search_basic import with_client

# ---------------------------------------------------------------------------
# Summary builder
# ---------------------------------------------------------------------------


def _describe_unlink(entry: UnlinkEntry) -> str:
    """Return the object that changes, with the reference and what it held."""
    lost = f"; lost with it: {'; '.join(entry.lost)}" if entry.lost else ""
    return f"{entry.label} ({entry.description}{lost})"


def _build_summary(plan: CascadeResult) -> str:
    """
    Build a one-sentence human-readable summary of a CascadeResult.

    Args:
        plan: CascadeResult from cascade_plan().

    Returns:
        str: English summary suitable for presenting to the user.
    """
    if not plan.to_delete:
        return "Nothing to delete."
    primary = plan.to_delete[0]
    parts = [f"Deletes {primary.label}"]
    cascade = plan.to_delete[1:]
    if cascade:
        labels = ", ".join(e.label for e in cascade)
        parts.append(f"including {len(cascade)} dependent object(s): {labels}")
    if plan.to_unlink:
        targets = ", ".join(_describe_unlink(e) for e in plan.to_unlink)
        parts.append(f"removes references in: {targets}")
    return ". ".join(parts) + "."


# ---------------------------------------------------------------------------
# Execute cascade (transactional)
# ---------------------------------------------------------------------------


def _execute_cascade(conn: Any, plan: CascadeResult) -> None:
    """
    Execute a CascadeResult plan in a single SQLite transaction.

    Applies JSON unlinks first, then deletes all objects in plan.to_delete,
    with the reference rows of everything it writes. Rolls back on any error.

    Args:
        conn: Open sqlite3.Connection (write mode).
        plan: CascadeResult from cascade_plan().

    Raises:
        GrampsAPIError: On SQLite write errors.
    """
    try:
        with conn:
            for (obj_type, obj_handle), new_json in plan.updated.items():
                update_row(conn, obj_type, obj_handle, new_json)
            for entry in plan.to_delete:
                table = _TABLE[entry.obj_type]
                conn.execute(
                    f"DELETE FROM {table} WHERE handle = ?",  # noqa: S608
                    (entry.handle,),
                )
                # Reason: rows of others that still point to it are outdated,
                # because everything that refers to it has been rewritten.
                delete_all_references(conn, table, entry.handle)
    except sqlite3.Error as exc:
        raise GrampsAPIError(
            f"SQLite error during delete of {plan.to_delete[0].handle}: {exc}"
        ) from exc


# ---------------------------------------------------------------------------
# MCP Tool entry point
# ---------------------------------------------------------------------------


def _plan_deletion(conn: Any, obj_type: str, handle: str) -> CascadeResult:
    """
    Build the plan for an object that has to exist.

    Args:
        conn: Open sqlite3.Connection.
        obj_type: One of the keys in _TABLE.
        handle: Handle of the object to delete.

    Returns:
        Result of cascade_plan().

    Raises:
        GrampsAPIError: If there is no such object.
        RecordMergeError: If a damaged record mentions a deleted object.
    """
    row = conn.execute(
        f"SELECT handle FROM {_TABLE[obj_type]} WHERE handle = ?",  # noqa: S608
        (handle,),
    ).fetchone()
    if not row:
        raise GrampsAPIError(f"{obj_type} with handle '{handle}' not found")
    return cascade_plan(conn, obj_type, handle)


async def _delete_object_core(
    obj_type: str,
    handle: str,
    confirmed: bool,
    db: Any = None,
) -> str:
    """
    Core implementation of delete_object — operates directly on a GrampsSqliteDB.

    When confirmed=False returns a dry-run summary without touching the DB.
    When confirmed=True executes the deletion in a single transaction.
    SQLite backend only.

    Args:
        obj_type: One of person/family/event/place/citation/source/
                  note/media/repository/tag.
        handle:   Gramps handle of the object to delete.
        confirmed: False for dry-run, True to execute.
        db:       GrampsSqliteDB instance (injected; uses get_client() if None).

    Returns:
        JSON string with summary, would_delete/deleted, would_unlink/unlinked.

    Raises:
        GrampsAPIError: On unknown type, missing handle, read-only database, or
            write error.
        RecordMergeError: If a damaged record mentions a deleted object.
        sqlite3.OperationalError: If another program has locked the database.
    """
    if db is None:
        from gramps_mcp.client import get_client
        from gramps_mcp.sqlite_client import GrampsSqliteClient

        client = get_client()
        if not isinstance(client, GrampsSqliteClient):
            raise GrampsAPIError(
                "delete_object is SQLite-only; Web backend not yet supported"
            )
        db = client._db

    from gramps_mcp._gramps_sqlite import GrampsSqliteDB

    if not isinstance(db, GrampsSqliteDB):
        raise GrampsAPIError(
            "delete_object is SQLite-only; Web backend not yet supported"
        )

    if obj_type not in _TABLE:
        raise GrampsAPIError(
            f"Unknown object type: '{obj_type}'. " f"Valid types: {', '.join(_TABLE)}"
        )

    if not confirmed:
        plan = _plan_deletion(db._conn, obj_type, handle)
        return json.dumps(
            {
                "summary": _build_summary(plan),
                "would_delete": [asdict(e) for e in plan.to_delete],
                "would_unlink": [asdict(e) for e in plan.to_unlink],
            },
            ensure_ascii=False,
        )

    if db._read_only:
        raise GrampsAPIError(
            "Nothing was changed: the database is open in read-only mode because "
            "another program, e.g. Gramps Desktop, holds its lock file. Close that "
            f"program, call open_database with the path {db._db_path} and try again."
        )
    with write_lock(db._conn):
        plan = _plan_deletion(db._conn, obj_type, handle)
        _execute_cascade(db._conn, plan)

    return json.dumps(
        {
            "summary": _build_summary(plan),
            "deleted": [asdict(e) for e in plan.to_delete],
            "unlinked": [asdict(e) for e in plan.to_unlink],
        },
        ensure_ascii=False,
    )


@with_client
async def delete_object_tool(
    client,
    arguments: Dict,
) -> List[TextContent]:
    """
    Delete a Gramps object with cascade cleanup.

    Accepts gramps_id (e.g. 'I0001') in addition to handle — gramps_id is
    resolved to a handle automatically via resolve_handles.

    When confirmed=False returns a dry-run summary without touching the DB.
    When confirmed=True executes the deletion in a single transaction.
    SQLite backend only.

    Args:
        client: GrampsWebAPIClient instance (injected by @with_client).
        arguments: Dict with obj_type, handle or gramps_id, and confirmed.

    Returns:
        List[TextContent] with JSON summary of the operation.

    Raises:
        GrampsAPIError: On unknown type, missing handle/gramps_id, or write error.
    """
    try:
        from ..gramps_id import resolve_handles

        obj_type = arguments.get("obj_type", "person")
        arguments = await resolve_handles(arguments, {"handle": obj_type}, client)

        obj_type = arguments.get("obj_type")
        handle = arguments.get("handle")
        confirmed = arguments.get("confirmed", False)

        if not obj_type:
            raise GrampsAPIError("obj_type is required")
        if not handle:
            raise GrampsAPIError("handle or gramps_id is required")

        from gramps_mcp.sqlite_client import GrampsSqliteClient

        if not isinstance(client, GrampsSqliteClient):
            raise GrampsAPIError(
                "delete_object is SQLite-only; Web backend not yet supported"
            )

        result_json = await _delete_object_core(
            obj_type=obj_type,
            handle=handle,
            confirmed=confirmed,
            db=client._db,
        )
        return [TextContent(type="text", text=result_json)]
    except (GrampsAPIError, RecordMergeError, UnicodeEncodeError) as exc:
        return _error_response(exc)
    except Exception as exc:
        if is_locked(exc):
            return _error_response(exc)
        return [TextContent(type="text", text=f"Unexpected error: {exc}")]

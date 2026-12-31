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
Common part of the MCP tools that merge two records other than persons.
"""

import functools
import logging
import sqlite3
from typing import Callable, Dict, List

from mcp.types import TextContent

from ..client import GrampsAPIError, get_client
from ..merge.locking import is_locked
from ..merge.records import Planner, RecordMergeError, merge_records
from .merge_persons import _error_response, _get_sqlite_conn, _require_writable

logger = logging.getLogger(__name__)


def with_merge_client(func: Callable) -> Callable:
    """
    Pass the active client to a merge tool and explain all failures.

    Like with_client, but a database that is locked when it is opened or merged
    gets the same message as in merge_persons.

    Args:
        func: Async function that receives the client and the arguments.

    Returns:
        Async function that receives only the arguments.
    """

    @functools.wraps(func)
    async def wrapper(*args, **kwargs) -> List[TextContent]:
        try:
            client = get_client()
        except GrampsAPIError as error:
            return _error_response(error)
        try:
            return await func(client, *args, **kwargs)
        finally:
            await client.close()

    return wrapper


def run_record_merge(
    client, arguments: Dict, table: str, title: str, plan: Planner
) -> List[TextContent]:
    """
    Merge two records given by Gramps ID and describe the result.

    Args:
        client: Active Gramps client; only the SQLite backend is supported.
        arguments: Tool arguments winner_id, loser_id and dry_run.
        table: Table of both records.
        title: Name of the tool, shown in the result.
        plan: Function that computes the merge for this type.

    Returns:
        Description of all changes, or an error message.
    """
    winner_id, loser_id = arguments.get("winner_id"), arguments.get("loser_id")
    dry_run = arguments.get("dry_run")
    # Reason: null must not start a merge that cannot be undone.
    dry_run = dry_run is None or bool(dry_run)
    try:
        if not winner_id or not loser_id:
            raise RecordMergeError("winner_id and loser_id are required")
        conn = _get_sqlite_conn(client)
        if not dry_run:
            _require_writable(client)
        merge = merge_records(conn, table, winner_id, loser_id, plan, dry_run)
    except Exception as error:
        logger.error("%s failed: %s", title, error)
        if isinstance(
            error, (GrampsAPIError, RecordMergeError, UnicodeEncodeError)
        ) or is_locked(error):
            return _error_response(error)
        reason = "Nothing was changed: " if isinstance(error, sqlite3.Error) else ""
        text = f"Error: {reason}Unexpected error during {title}: {error}"
        return [TextContent(type="text", text=text)]

    prefix = "[DRY RUN] " if dry_run else ""
    end = (
        "Re-run mit dry_run=False um anzuwenden."
        if dry_run
        else f"Fertig. {loser_id} gelöscht."
    )
    lines = [f"{prefix}{title}: {merge.summary}", *merge.details, "", end]
    return [TextContent(type="text", text="\n".join(lines))]

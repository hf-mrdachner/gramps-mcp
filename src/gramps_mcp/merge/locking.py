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

"""Recognising and explaining a database that another program has locked."""

import sqlite3
from typing import Optional

CLOSE_OTHER_PROGRAM = (
    "Close the program that uses the database, e.g. Gramps Desktop, then try again."
)


def is_locked(error: Optional[BaseException]) -> bool:
    """
    Check whether an error means that another program has locked the database.

    Args:
        error: Error raised by sqlite3.

    Returns:
        False for every other error.
    """
    # Reason: the error code needs Python 3.11 and is the same for a commit that
    # an unfinished statement of our own connection blocks.
    return (
        isinstance(error, sqlite3.OperationalError)
        and str(error) == "database is locked"
    )

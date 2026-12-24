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
Comparison of Gramps names when merging persons.
"""

from typing import Any


def _drop_empty(value: Any) -> Any:
    """
    Remove properties that hold no information from a Gramps JSON value.

    Args:
        value: Any value from a Gramps JSON object.

    Returns:
        The value without empty properties, or None if nothing is left. List
        entries keep their position.
    """
    if isinstance(value, dict):
        kept = {k: v for k, v in ((k, _drop_empty(v)) for k, v in value.items()) if v}
        return kept if kept.keys() - {"_class"} else None
    if isinstance(value, list):
        items = [_drop_empty(item) for item in value]
        return items if any(items) else None
    return value or None


def name_is_covered(name: dict, existing: dict) -> bool:
    """
    Return True if an existing name already holds everything another name does.

    All parts of the name must be equal, not only first name and surname. The
    type is ignored. The existing name may have more citations, more notes or
    a date that the other name lacks, but not the other way round.

    Args:
        name: Gramps Name dict that would be added.
        existing: Gramps Name dict that is already stored.

    Returns:
        True if leaving out the name loses nothing but its type.
    """
    # Reason: a property may be missing, null or an explicit default, depending
    # on what wrote the name.
    new = _drop_empty(name) or {}
    old = _drop_empty(existing) or {}
    for field in ("citation_list", "note_list"):
        if not set(new.pop(field, [])) <= set(old.pop(field, [])):
            return False
    if "date" not in new:
        old.pop("date", None)
    new.pop("type", None)
    old.pop("type", None)
    return new == old

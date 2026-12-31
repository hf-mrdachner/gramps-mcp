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
Merging two citations that the user considers to be the same.

Citations can be attached to almost everything, for example to a name or to an
attribute of a media reference, so whole records are searched for the loser.
Like in Gramps, both must belong to the same source. The winner keeps its own
page, date and confidence, and different ones of the loser are reported as
dropped.
"""

import json
import sqlite3
from copy import deepcopy
from typing import Dict, List, Tuple

from .._gramps_types import type_name
from ..handlers.citation_handler import CONFIDENCE_LABELS
from ..privacy import LocalPrivacy
from .backlinks import move_note_links
from .details import replace_nested_handle
from .event_details import combine_events, compare_records, date_text
from .records import RecordMerge, RecordMergeError, records_mentioning

# Table -> plural and singular shown to the user. Notes cannot be cited.
_CITING: Dict[str, Tuple[str, str]] = {
    "event": ("Events", "Event"),
    "person": ("Personen", "Person"),
    "family": ("Familien", "Familie"),
    "place": ("Orte", "Ort"),
    "media": ("Medien", "Medium"),
    "source": ("Quellen", "Quelle"),
    "citation": ("Zitate", "Zitat"),
    "repository": ("Archive", "Archiv"),
}


def _source_text(privacy: LocalPrivacy, citation: dict) -> str:
    """
    Say to which source a citation belongs.

    Args:
        privacy: Access to the stored sources.
        citation: Citation JSON.

    Returns:
        Part of a sentence with the title and Gramps ID of the source.
    """
    handle = citation.get("source_handle")
    if not handle:
        return f"{citation['gramps_id']} has no source"
    source = privacy.get("source", handle) or {}
    label = f"{source.get('title') or '?'} ({source.get('gramps_id') or handle})"
    return f"{citation['gramps_id']} belongs to {label}"


def _refuse_different_sources(privacy: LocalPrivacy, winner: dict, loser: dict) -> None:
    """
    Refuse to merge citations that do not belong to the same source.

    Args:
        privacy: Access to the stored sources.
        winner: Citation JSON to keep.
        loser: Citation JSON to absorb.

    Raises:
        RecordMergeError: If the sources differ, or if only one has a source.
    """
    # Reason: page, date and confidence only mean something together with their
    # source. Filling an empty page from the other citation would create a
    # reference that never existed.
    missing = [c["gramps_id"] for c in (winner, loser) if not c.get("source_handle")]
    if len(missing) == 2 or winner.get("source_handle") == loser.get("source_handle"):
        return
    if missing:
        advice = (
            "If they belong to the same source, add the missing source to "
            f"{missing[0]} first."
        )
    else:
        advice = (
            "If both are the same source, merge the sources in Gramps Desktop "
            "first. Otherwise, the citations are not duplicates."
        )
    raise RecordMergeError(
        "Nothing was changed: only citations of the same source can be merged, "
        f"but {_source_text(privacy, winner)}, {_source_text(privacy, loser)}. "
        f"{advice}"
    )


def _value_text(name: str, citation: dict) -> str:
    """
    Return a field of a citation for display.

    Args:
        name: Name of the field.
        citation: Citation JSON.

    Returns:
        Text for the user.
    """
    value = citation.get(name)
    if name == "date":
        return date_text(citation)
    if name == "confidence":
        return CONFIDENCE_LABELS.get(value, repr(value))
    return repr(value)


def _describe_conflicts(names: List[str], winner: dict, loser: dict) -> List[str]:
    """
    Name the values of the loser that are dropped.

    Args:
        names: Fields that contradict each other.
        winner: Citation JSON to keep.
        loser: Citation JSON to absorb.

    Returns:
        One line per field.
    """
    lines: List[str] = []
    for name in names:
        kept, dropped = (_value_text(name, c) for c in (winner, loser))
        if kept == dropped:
            # Reason: for example, the calendar of a date is not displayed.
            kept, dropped = (
                json.dumps(c.get(name), ensure_ascii=False) for c in (winner, loser)
            )
        lines.append(f"Different {name}: kept {kept}, dropped {dropped}")
    return lines


def _describe_record(privacy: LocalPrivacy, table: str, obj: dict) -> str:
    """
    Name a record that cites the loser.

    Args:
        privacy: Hides the names of living persons.
        table: Table of the record, one of _CITING.
        obj: Gramps JSON dict.

    Returns:
        One line for the user.
    """
    names = {
        "event": lambda: type_name(obj.get("type")) or "?",
        "person": lambda: privacy.name(obj),
        "place": lambda: (obj.get("name") or {}).get("value") or "?",
        "source": lambda: obj.get("title") or "?",
        "repository": lambda: obj.get("name") or "?",
    }
    label = f"({obj['gramps_id'] or obj['handle']})"
    if table in names:
        return f"* {_CITING[table][1]}: {names[table]()} {label}"
    return f"* {_CITING[table][1]} {label}"


def plan_citation_records(
    conn: sqlite3.Connection, winner: dict, loser: dict
) -> RecordMerge:
    """
    Compute the merge of two citations; to be used with merge_records().

    Args:
        conn: SQLite connection.
        winner: Citation JSON to keep; not modified.
        loser: Citation JSON to absorb; not modified.

    Returns:
        The changed citation and all records that refer to the loser, with a
        description.

    Raises:
        RecordMergeError: If the citations belong to different sources, or if a
            record that refers to the loser is damaged.
    """
    old, new = loser["handle"], winner["handle"]
    privacy = LocalPrivacy(conn)
    _refuse_different_sources(privacy, winner, loser)
    merge = RecordMerge(f"{loser['gramps_id']} → {winner['gramps_id']}")

    citation, absorbed = deepcopy(winner), deepcopy(loser)
    changes: List[str] = []
    # Reason: the media references of a citation can be cited, too. Both must
    # refer to the winner before equal references are combined.
    if replace_nested_handle(citation, "citation_list", old, new):
        changes.append("own reference to the loser now points to the winner")
    replace_nested_handle(absorbed, "citation_list", old, new)
    conflicts, missing = compare_records(citation, absorbed)
    changes += combine_events(citation, absorbed, missing)
    if citation != winner:
        merge.update("citation", new, citation)

    lines: List[str] = []
    for table in _CITING:
        for handle, obj in records_mentioning(conn, table, old):
            if table == "citation" and handle in (old, new):
                continue
            if replace_nested_handle(obj, "citation_list", old, new):
                merge.update(table, handle, obj)
                lines.append(_describe_record(privacy, table, obj))
    notes = move_note_links(conn, "Citation", old, new)
    for handle, note in notes.items():
        merge.update("note", handle, note)
        lines.append(f"* Link in note {note['gramps_id'] or handle}")

    counts = {table: len(merge.updated.get(table, {})) for table in _CITING}
    # Reason: the winner is described separately.
    counts["citation"] -= citation != winner
    numbers = [f"{counts[table]} {names[0]}" for table, names in _CITING.items()]
    merge.details.append(
        f"{len(lines)} Objekte betroffen ({', '.join(numbers)}, {len(notes)} Notizen)"
    )
    if changes:
        merge.details.append(f"{winner['gramps_id']}: {'; '.join(changes)}")
    merge.details += _describe_conflicts(conflicts, winner, loser)
    merge.details += ["", *lines]
    return merge

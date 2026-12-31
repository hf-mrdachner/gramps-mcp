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
References between persons and links in notes when a person is merged away.

Like MergePersonQuery in Gramps, the references of other persons and the
gramps:// links in notes follow to the winner. References between the two
merged persons are removed, because the winner would refer to themselves.
"""

import json
import sqlite3
import time
from dataclasses import dataclass, field
from typing import Dict, List, Tuple

from ..privacy import LocalPrivacy, is_privacy_mode
from .details import get_entries, get_list, ref_target, replace_reference
from .records import parse_record
from .references import rebuild_person_references


@dataclass
class BacklinkMerge:
    """
    Records that refer to the loser, already pointing to the winner.

    Attributes:
        persons: Handle -> new JSON of the other persons that change.
        notes: Handle -> new JSON of the notes that change.
        changes: Descriptions of all changes.
    """

    persons: Dict[str, dict] = field(default_factory=dict)
    notes: Dict[str, dict] = field(default_factory=dict)
    changes: List[str] = field(default_factory=list)


def _label(obj: dict) -> str:
    """Return the Gramps ID of an object, or its handle if it has none."""
    return obj.get("gramps_id") or obj["handle"]


def _describe(ref: dict, with_relation: bool) -> str:
    """
    Return what a removed person reference held, for the list of changes.

    Args:
        ref: Gramps PersonRef dict.
        with_relation: Whether the relationship may be shown.

    Returns:
        Text in parentheses with a leading space, or an empty string.
    """
    parts = [f"rel: {ref['rel']}"] if with_relation and ref.get("rel") else []
    for name in ("citation_list", "note_list"):
        if get_entries(ref, name):
            parts.append(f"{name}: {', '.join(get_entries(ref, name))}")
    return f" ({'; '.join(parts)})" if parts else ""


def without_mutual_references(
    conn: sqlite3.Connection, winner: dict, loser: dict
) -> Tuple[dict, dict, List[str]]:
    """
    Leave out the references that would become one of the winner to themselves.

    Args:
        conn: SQLite connection.
        winner: Person JSON to keep; not modified.
        loser: Person JSON to absorb; not modified.

    Returns:
        Copies of winner and loser without references between them, and
        descriptions of the removed references.
    """
    targets = {winner["handle"]: winner, loser["handle"]: loser}
    removed: List[Tuple[dict, dict]] = []
    results: List[dict] = []
    # Reason: a reference of the winner to themselves is no result of this merge.
    for person, handles in ((winner, {loser["handle"]}), (loser, set(targets))):
        refs = get_list(person, "person_ref_list")
        kept = [ref for ref in refs if ref_target(ref) not in handles]
        removed += [(person, ref) for ref in refs if ref_target(ref) in handles]
        changed = len(kept) != len(refs)
        results.append({**person, "person_ref_list": kept} if changed else person)

    # Reason: the relationship is free text about both persons.
    hidden = bool(removed) and is_privacy_mode()
    if hidden:
        privacy = LocalPrivacy(conn)
        hidden = any(privacy.person_living(person) for person in targets.values())
    changes = [
        f"person_ref_list: removed reference from {_label(person)} "
        f"to {_label(targets[ref['ref']])}{_describe(ref, not hidden)}"
        for person, ref in removed
    ]
    return results[0], results[1], changes


def move_note_links(
    conn: sqlite3.Connection, obj_class: str, old: str, new: str
) -> Dict[str, dict]:
    """
    Find the notes with links to a merged-away record and correct the links.

    Nothing is written.

    Args:
        conn: SQLite connection.
        obj_class: Gramps class of the record, e.g. "Person".
        old: Handle of the record to delete.
        new: Handle of the record that replaces it.

    Returns:
        Handle -> new JSON of the notes that change.

    Raises:
        RecordMergeError: If a note with such a link is damaged.
    """
    notes: Dict[str, dict] = {}
    link = f"gramps://{obj_class}/handle/{old}"
    for row in conn.execute(
        "SELECT handle, gramps_id, json_data FROM note WHERE instr(json_data, ?)",
        (f'{link}"',),
    ):
        note = parse_record(row, "note")
        text = note.get("text")
        # Reason: a text that just ends with the same characters is no link.
        tags = get_list(text, "tags") if isinstance(text, dict) else []
        tags = [tag for tag in tags if tag and tag.get("value") == link]
        for tag in tags:
            tag["value"] = f"gramps://{obj_class}/handle/{new}"
        if tags:
            notes[row["handle"]] = note
    return notes


def plan_backlink_merge(
    conn: sqlite3.Connection, winner: dict, loser: dict
) -> BacklinkMerge:
    """
    Find the other persons and the notes that refer to the loser.

    Nothing is written, and neither person is modified.

    Args:
        conn: SQLite connection.
        winner: Person JSON to keep.
        loser: Person JSON to absorb.

    Returns:
        The records to update, with descriptions of all changes.
    """
    merge = BacklinkMerge()
    old, new = loser["handle"], winner["handle"]
    move = f"to {_label(loser)} now points to {_label(winner)}"

    # Reason: the MCP tools write no reference rows for persons and notes, so
    # the JSON is searched, once per table.
    for row in conn.execute(
        "SELECT json_data FROM person WHERE handle NOT IN (?, ?) "
        "AND instr(json_data, ?)",
        (old, new, f'"{old}"'),
    ):
        person = json.loads(row["json_data"])
        details = replace_reference(person, "person_ref_list", old, new)
        if details is not None:
            merge.persons[person["handle"]] = person
            text = f"person {_label(person)}: reference {move}"
            merge.changes.append("; ".join([text, *details]))

    merge.notes = move_note_links(conn, "Person", old, new)
    for note in merge.notes.values():
        merge.changes.append(f"note {_label(note)}: link {move}")
    return merge


def apply_backlink_merge(
    conn: sqlite3.Connection, merge: BacklinkMerge, winner_handle: str
) -> None:
    """
    Write the persons and notes that referred to the loser, and their rows.

    Args:
        conn: SQLite connection (transaction managed by caller).
        merge: Result of plan_backlink_merge().
        winner_handle: Handle of the person they refer to now.
    """
    now = int(time.time())
    for table, objects in (("person", merge.persons), ("note", merge.notes)):
        for handle, obj in objects.items():
            data = json.dumps({**obj, "change": now}, ensure_ascii=False)
            conn.execute(
                f"UPDATE {table} SET json_data=?, change=? WHERE handle=?",
                (data, now, handle),
            )
    for handle, person in merge.persons.items():
        rebuild_person_references(conn, handle, person)
    # Reason: the row may be missing; one that exists already points to the
    # loser, and the caller removes the duplicate after moving it.
    conn.executemany(
        "INSERT INTO reference (obj_handle, obj_class, ref_handle, ref_class) "
        "VALUES (?, 'Note', ?, 'Person')",
        [(handle, winner_handle) for handle in merge.notes],
    )

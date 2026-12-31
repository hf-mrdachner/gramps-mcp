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

"""Writer for DNA match data into Gramps SQLite databases.

Provides _build_note_text and update_note_text (serialisation), write_dna_match
(new match) and save_dna_note (existing match).
"""

import json
import sqlite3
import time
import uuid
from typing import List, Optional

from .models import DnaMatch
from .parser import _parse_header, find_dna_header, is_column_header, parse_segment


def _build_header(match: DnaMatch) -> str:
    """Serialise the summary fields of a DnaMatch to the header line.

    Args:
        match (DnaMatch): The match to serialise.

    Returns:
        str: The header line, or an empty string without any summary field.
    """
    parts = []
    if match.source:
        parts.append(f"Src: {match.source}")
    if match.shared_cm != 0.0:
        parts.append(f"{match.shared_cm} cM")
    if match.largest_segment is not None:
        parts.append(f"Largest: {match.largest_segment} cM")
    if match.relationship:
        parts.append(f"Rel: {match.relationship}")
    if match.side:
        parts.append(f"Side: {match.side}")

    return "# " + " | ".join(parts) if parts else ""


def _build_segment_lines(match: DnaMatch) -> List[str]:
    """Serialise the segments of a DnaMatch to table lines.

    Args:
        match (DnaMatch): The match to serialise.

    Returns:
        list[str]: Column header and one line per segment; empty without segments.
    """
    if not match.segments:
        return []
    lines = ["Chromosome\tStart\tEnd\tcM\tSNPs"]
    for s in match.segments:
        lines.append(f"{s.chromosome}\t{s.start}\t{s.end}\t{s.cm}\t{s.snps or ''}")
    return lines


def _build_note_text(match: DnaMatch) -> str:
    """Serialise a DnaMatch to the plain-text note format.

    Args:
        match (DnaMatch): The match to serialise.

    Returns:
        str: Note text suitable for storing in a Gramps note.  Empty string
            when the match has no meaningful content.
    """
    header = _build_header(match)
    return "\n".join(([header] if header else []) + _build_segment_lines(match))


def update_note_text(text: str, match: DnaMatch, replace_segments: bool) -> str:
    """Write the data of a match into an existing DNA note text.

    Only the DNA header line and, if requested, the segment table are replaced.
    Every other line, such as a remark, is kept.

    Args:
        text (str): Current note text.
        match (DnaMatch): The match data the note shall hold.
        replace_segments (bool): Whether to replace the segment table too.

    Returns:
        str: The new note text.
    """
    lines = text.split("\n")
    header = _build_header(match)
    new_header = [header] if header else []
    index = find_dna_header(lines)
    if index is None:
        before, after = [], lines
    else:
        before, after = lines[:index], lines[index + 1 :]
        # Reason: fields the parser cannot read are not in match and would be lost.
        unknown = _parse_header(lines[index].strip()).get("unknown")
        if unknown:
            new_header.append(" | ".join(unknown))

    if replace_segments:

        def is_table(line: str) -> bool:
            return is_column_header(line) or parse_segment(line) is not None

        before = [line for line in before if not is_table(line)]
        position = next((i for i, x in enumerate(after) if is_table(x)), 0)
        rest = [line for line in after[position:] if not is_table(line)]
        after = after[:position] + _build_segment_lines(match) + rest
    return "\n".join(before + new_header + after)


def _insert_note(conn: sqlite3.Connection, text: str, private: bool = False) -> str:
    """Insert a new note row. The caller commits.

    Args:
        conn (sqlite3.Connection): Open connection to a Gramps SQLite database.
        text (str): Note text.
        private (bool): Whether the note is marked private.

    Returns:
        str: The handle of the new note.
    """
    # Reason: UUID without dashes gives a compact 32-char string; slice to 20
    # keeps it within the VARCHAR(50) handle column while remaining unique.
    note_handle = str(uuid.uuid4()).replace("-", "")[:20]

    row = conn.execute(
        "SELECT MAX(CAST(SUBSTR(gramps_id,2) AS INTEGER)) FROM note"
    ).fetchone()
    gramps_id = f"N{(row[0] or 0) + 1:04d}"
    change = int(time.time())

    note_json = {
        "_class": "Note",
        "handle": note_handle,
        "gramps_id": gramps_id,
        "format": 0,
        "text": {"_class": "StyledText", "string": text, "tags": []},
        "type": {"_class": "NoteType", "value": 1, "string": "General"},
        "tag_list": [],
        "change": change,
        "private": private,
    }
    conn.execute(
        "INSERT INTO note (handle, gramps_id, json_data, format, change, private) "
        "VALUES (?,?,?,?,?,?)",
        (
            note_handle,
            gramps_id,
            json.dumps(note_json),
            note_json["format"],
            change,
            int(private),
        ),
    )
    return note_handle


def _insert_note_reference(
    conn: sqlite3.Connection, person_handle: str, note_handle: str
) -> None:
    """Insert the reference row from a person to a note. The caller commits.

    Args:
        conn (sqlite3.Connection): Open connection to a Gramps SQLite database.
        person_handle (str): Handle of the person.
        note_handle (str): Handle of the note.
    """
    conn.execute(
        "INSERT INTO reference (obj_handle, obj_class, ref_handle, ref_class) "
        "VALUES (?,?,?,?)",
        (person_handle, "Person", note_handle, "Note"),
    )


def write_dna_match(
    conn: sqlite3.Connection,
    person_handle: str,
    match_handle: str,
    match: DnaMatch,
) -> str:
    """Write a DNA match to the SQLite database and return the new note handle.

    Creates a note row containing the serialised match text, appends a
    PersonRef entry to the owner person's person_ref_list, and inserts a
    reference row linking the person to the note.

    Args:
        conn (sqlite3.Connection): Open connection to a Gramps SQLite database.
        person_handle (str): Gramps handle of the person who owns the match.
        match_handle (str): Gramps handle of the matched person.
        match (DnaMatch): The DNA match data to persist.

    Returns:
        str: The handle of the newly created note row.
    """
    person_row = conn.execute(
        "SELECT json_data FROM person WHERE handle=?", (person_handle,)
    ).fetchone()
    if person_row is None:
        raise ValueError(f"Person handle not found: {person_handle!r}")
    person = json.loads(person_row[0])
    with conn:
        note_handle = _insert_note(conn, _build_note_text(match))
        person.setdefault("person_ref_list", []).append(
            {
                "_class": "PersonRef",
                "ref": match_handle,
                "rel": "DNA",
                "note_list": [note_handle],
                "citation_list": [],
                "attribute_list": [],
                "private": False,
            }
        )
        conn.execute(
            "UPDATE person SET json_data=? WHERE handle=?",
            (json.dumps(person), person_handle),
        )
        _insert_note_reference(conn, person_handle, note_handle)

    return note_handle


def _count_note(data: object, note_handle: str) -> int:
    """Count how often a note is attached anywhere in an object's JSON.

    Args:
        data (object): JSON value to search.
        note_handle (str): Handle of the note.

    Returns:
        int: Number of note list entries with that handle.
    """
    if isinstance(data, list):
        return sum(_count_note(item, note_handle) for item in data)
    if not isinstance(data, dict):
        return 0
    return (data.get("note_list") or []).count(note_handle) + sum(
        _count_note(value, note_handle) for value in data.values()
    )


def save_dna_note(
    conn: sqlite3.Connection,
    person: dict,
    refs: List[dict],
    note: Optional[dict],
    text: str,
) -> str:
    """Store the changed DNA data of an existing match.

    The note is changed in place. If it is also used outside the given
    references, it stays as it is and the references get a new note instead.
    All other notes of the references are kept. Nothing is written if the text
    stays the same.

    Args:
        conn (sqlite3.Connection): Open connection to a Gramps SQLite database.
        person (dict): JSON of the person who owns the match.
        refs (list[dict]): The person's DNA references to the match. They must
            be part of ``person`` and are changed in place.
        note (Optional[dict]): JSON of the DNA note to change, or None to add one.
        text (str): The new note text.

    Returns:
        str: The handle of the note that now holds the data.
    """
    if note is not None and note["text"]["string"] == text:
        return note["handle"]

    owner = person["handle"]
    with conn:
        if note is None:
            new_handle = _insert_note(conn, text)
            refs[0]["note_list"] = [*(refs[0].get("note_list") or []), new_handle]
        else:
            old_handle = note["handle"]
            used_elsewhere = _count_note(person, old_handle) > _count_note(
                refs, old_handle
            )
            other_record = conn.execute(
                "SELECT 1 FROM reference WHERE ref_handle=? AND obj_handle<>?",
                (old_handle, owner),
            ).fetchone()
            if not used_elsewhere and other_record is None:
                change = int(time.time())
                # Reason: style ranges are character positions in the old text.
                styled = {**note["text"], "string": text, "tags": []}
                conn.execute(
                    "UPDATE note SET json_data=?, change=? WHERE handle=?",
                    (
                        json.dumps({**note, "text": styled, "change": change}),
                        change,
                        old_handle,
                    ),
                )
                return old_handle

            new_handle = _insert_note(conn, text, bool(note.get("private")))
            for ref in refs:
                ref["note_list"] = [
                    new_handle if h == old_handle else h
                    for h in ref.get("note_list") or []
                ]
            if not used_elsewhere:
                conn.execute(
                    "DELETE FROM reference WHERE obj_handle=? AND ref_handle=?",
                    (owner, old_handle),
                )
        conn.execute(
            "UPDATE person SET json_data=? WHERE handle=?",
            (json.dumps(person), owner),
        )
        _insert_note_reference(conn, owner, new_handle)
    return new_handle

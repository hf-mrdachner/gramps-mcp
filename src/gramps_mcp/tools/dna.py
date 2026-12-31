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
MCP tools for DNA match management.

Stores and retrieves DNA match data as structured notes attached to
PersonRef entries in a Gramps SQLite database.  All three tools require
the SQLite backend (GRAMPS_DB_PATH pointing to a live Gramps sqlite.db).
"""

import json
from typing import Dict, List, NamedTuple, Optional

from mcp.types import TextContent

from ..client import GrampsAPIError, get_client
from ..dna import (
    DnaMatch,
    DnaSegment,
    count_other_headers,
    count_unread_fields,
    is_dna_note,
    is_positional_note,
    parse_dna_note,
    save_dna_note,
    update_note_text,
    write_dna_match,
)
from ..models.parameters.dna_params import (
    AddDnaMatchParams,
    GetDnaMatchesParams,
    UpdateDnaMatchParams,
)
from ..privacy import LocalPrivacy


def _get_sqlite_conn(client):
    """
    Extract the raw SQLite connection from a GrampsSqliteClient.

    Args:
        client: Active Gramps client from get_client().

    Returns:
        sqlite3.Connection ready for DNA operations.

    Raises:
        GrampsAPIError: If the active backend is not SQLite.
    """
    from ..sqlite_client import GrampsSqliteClient

    if not isinstance(client, GrampsSqliteClient):
        raise GrampsAPIError(
            "DNA tools require the SQLite backend. "
            "Set GRAMPS_DB_PATH to a Gramps sqlite.db file or directory."
        )
    return client._db._conn


class _RefNotes(NamedTuple):
    """
    Notes of DNA person references, in the order they are attached.

    Attributes:
        dna (list[dict]): JSON of the notes recognized as DNA data.
        positional (Optional[dict]): Only without DNA note: JSON of the first
            note with an unlabeled header, which may only be read.
        unrecognized (list[str]): Gramps IDs of all other notes; the handle for
            notes that do not exist.
    """

    dna: List[Dict]
    positional: Optional[Dict]
    unrecognized: List[str]


def _load_notes(conn, refs: List[Dict]) -> _RefNotes:
    """
    Load the notes of person references and find the DNA data among them.

    Args:
        conn: SQLite connection.
        refs (list[dict]): PersonRef dicts.

    Returns:
        _RefNotes: The notes, without duplicates.
    """
    dna, others = [], []
    for handle in dict.fromkeys(h for r in refs for h in r.get("note_list") or []):
        row = conn.execute(
            "SELECT json_data, gramps_id FROM note WHERE handle=?", (handle,)
        ).fetchone()
        note_id = row["gramps_id"] if row else handle
        note = None
        try:
            data = json.loads(row["json_data"]) if row else None
            if data and isinstance(data["text"]["string"], str):
                note = {**data, "handle": handle, "gramps_id": note_id}
        except (ValueError, TypeError, KeyError):
            # Reason: a note that cannot be read is not DNA data we may replace.
            pass
        if note and is_dna_note(note["text"]["string"]):
            dna.append(note)
        else:
            others.append((note_id, note))

    positional = None
    if not dna:
        readable = (note for _, note in others if note)
        positional = next(
            (n for n in readable if is_positional_note(n["text"]["string"])), None
        )
    return _RefNotes(
        dna,
        positional,
        [i for i, note in others if positional is None or note is not positional],
    )


async def add_dna_match_tool(arguments: Dict) -> List[TextContent]:
    """
    Add a DNA match between two persons.

    Creates a structured note with the match summary and optional segment
    data, then appends a PersonRef with rel='DNA' to the test-taker's
    person_ref_list.  Returns an error if the association already exists;
    use update_dna_match to modify an existing record.

    Only available with the SQLite backend.

    Args:
        arguments (dict): Must satisfy AddDnaMatchParams schema.

    Returns:
        list[TextContent]: Single item describing success or error.
    """
    params = AddDnaMatchParams(**arguments)
    client = get_client()
    try:
        conn = _get_sqlite_conn(client)

        taker_row = conn.execute(
            "SELECT handle FROM person WHERE gramps_id=?", (params.person_id,)
        ).fetchone()
        match_row = conn.execute(
            "SELECT handle FROM person WHERE gramps_id=?", (params.match_person_id,)
        ).fetchone()

        if taker_row is None:
            return [TextContent(
                type="text", text=f"Error: Person not found: {params.person_id}"
            )]
        if match_row is None:
            return [TextContent(
                type="text",
                text=f"Error: Match person not found: {params.match_person_id}",
            )]

        taker_handle = taker_row["handle"]
        match_handle = match_row["handle"]

        person_row = conn.execute(
            "SELECT json_data FROM person WHERE handle=?", (taker_handle,)
        ).fetchone()
        person = json.loads(person_row["json_data"])

        existing = [
            r
            for r in person.get("person_ref_list", [])
            if r.get("rel") == "DNA" and r.get("ref") == match_handle
        ]
        if existing:
            raise GrampsAPIError(
                f"DNA association already exists between {params.person_id} and "
                f"{params.match_person_id}. Use update_dna_match to modify it."
            )

        segments = []
        if params.segments:
            segments = [
                DnaSegment(
                    chromosome=s.chromosome,
                    start=s.start,
                    end=s.end,
                    cm=s.cm,
                    snps=s.snps,
                )
                for s in params.segments
            ]

        match = DnaMatch(
            match_handle=match_handle,
            shared_cm=params.shared_cm,
            largest_segment=params.largest_segment,
            relationship=params.relationship,
            side=params.side,
            source=params.source,
            segments=segments,
        )

        note_handle = write_dna_match(conn, taker_handle, match_handle, match)
        return [
            TextContent(
                type="text",
                text=(
                    f"DNA match added: {params.person_id} <-> {params.match_person_id} "
                    f"({params.shared_cm} cM). Note: {note_handle}"
                ),
            )
        ]

    except GrampsAPIError as e:
        return [TextContent(type="text", text=f"Error: {e}")]


async def get_dna_matches_tool(arguments: Dict) -> List[TextContent]:
    """
    Return all DNA matches recorded for a person.

    Reads PersonRef entries with rel='DNA', loads and parses their
    associated notes, and returns a JSON array of match summaries.  A match
    with several DNA notes has one entry per note; the values are not added up.
    Notes that were not recognized as DNA data are named by Gramps ID.

    Only available with the SQLite backend.

    Args:
        arguments (dict): Must satisfy GetDnaMatchesParams schema.

    Returns:
        list[TextContent]: Single item with JSON array of match dicts,
            or an error/informational message.
    """
    params = GetDnaMatchesParams(**arguments)
    client = get_client()
    try:
        conn = _get_sqlite_conn(client)

        person_row = conn.execute(
            "SELECT handle, json_data FROM person WHERE gramps_id=?",
            (params.person_id,),
        ).fetchone()
        if person_row is None:
            return [TextContent(
                type="text", text=f"Error: Person not found: {params.person_id}"
            )]

        person = json.loads(person_row["json_data"])
        dna_refs = [
            r for r in person.get("person_ref_list", []) if r.get("rel") == "DNA"
        ]

        if not dna_refs:
            return [TextContent(
                type="text",
                text=f"No DNA matches found for {params.person_id}.",
            )]

        results = []
        for ref in dna_refs:
            match_handle = ref["ref"]

            match_person_row = conn.execute(
                "SELECT json_data, gramps_id FROM person WHERE handle=?",
                (match_handle,),
            ).fetchone()
            if match_person_row is None:
                match_gramps_id = "unknown"
                match_name = "Unknown"
            else:
                match_gramps_id = match_person_row["gramps_id"]
                mp = json.loads(match_person_row["json_data"])
                match_name = LocalPrivacy(conn).name(mp)

            # Reason: a match without DNA note is still listed, with empty data.
            notes = _load_notes(conn, [ref])
            for note in notes.dna or [notes.positional]:
                note_text = note["text"]["string"] if note else ""
                dna_match = parse_dna_note(note_text)
                results.append(
                    {
                        "match_person_id": match_gramps_id,
                        "match_name": match_name,
                        "note_id": note.get("gramps_id") if note else None,
                        "shared_cm": dna_match.shared_cm,
                        "largest_segment": dna_match.largest_segment,
                        "relationship": dna_match.relationship,
                        "side": dna_match.side,
                        "source": dna_match.source,
                        "segments": [
                            {
                                "chromosome": s.chromosome,
                                "start": s.start,
                                "end": s.end,
                                "cm": s.cm,
                                "snps": s.snps,
                            }
                            for s in dna_match.segments
                        ],
                        "other_header_lines": count_other_headers(note_text),
                        "unrecognized_notes": notes.unrecognized,
                    }
                )

        return [TextContent(type="text", text=json.dumps(results, indent=2))]

    except GrampsAPIError as e:
        return [TextContent(type="text", text=f"Error: {e}")]


async def update_dna_match_tool(arguments: Dict) -> List[TextContent]:
    """
    Update fields on an existing DNA match.

    Applies the supplied fields to the first DNA note of the match, the one
    get_dna_matches lists first.  Supplied segment data replaces all segments
    of that note; omitting segments leaves them unchanged.  Further DNA notes
    and ordinary notes are kept, and the answer names further DNA notes.  A
    note that is also used elsewhere is not changed; the match gets a new one.
    Without a DNA note, the values of an unlabeled header are copied into a new
    note and the old note is kept.

    Only available with the SQLite backend.

    Args:
        arguments (dict): Must satisfy UpdateDnaMatchParams schema.

    Returns:
        list[TextContent]: Single item describing success or error.
    """
    params = UpdateDnaMatchParams(**arguments)
    client = get_client()
    try:
        conn = _get_sqlite_conn(client)

        taker_row = conn.execute(
            "SELECT handle, json_data FROM person WHERE gramps_id=?",
            (params.person_id,),
        ).fetchone()
        match_row = conn.execute(
            "SELECT handle FROM person WHERE gramps_id=?", (params.match_person_id,)
        ).fetchone()

        if taker_row is None:
            return [TextContent(
                type="text", text=f"Error: Person not found: {params.person_id}"
            )]
        if match_row is None:
            return [TextContent(
                type="text",
                text=f"Error: Match person not found: {params.match_person_id}",
            )]

        match_handle = match_row["handle"]

        person = json.loads(taker_row["json_data"])
        dna_refs = [
            r
            for r in person.get("person_ref_list", [])
            if r.get("rel") == "DNA" and r.get("ref") == match_handle
        ]
        if not dna_refs:
            raise GrampsAPIError(
                f"No DNA association found between {params.person_id} and "
                f"{params.match_person_id}."
            )

        notes = _load_notes(conn, dna_refs)
        note = notes.dna[0] if notes.dna else None
        source_note = note or notes.positional
        old_text = source_note["text"]["string"] if source_note else ""
        if note is None and not params.model_dump(
            exclude={"person_id", "match_person_id"}, exclude_none=True
        ):
            raise GrampsAPIError("The match has no DNA note and no data was given.")
        existing_match = parse_dna_note(old_text)

        if params.shared_cm is not None:
            existing_match.shared_cm = params.shared_cm
        if params.largest_segment is not None:
            existing_match.largest_segment = params.largest_segment
        if params.relationship is not None:
            existing_match.relationship = params.relationship
        if params.side is not None:
            existing_match.side = params.side
        if params.source is not None:
            existing_match.source = params.source
        if params.segments is not None:
            existing_match.segments = [
                DnaSegment(
                    chromosome=s.chromosome,
                    start=s.start,
                    end=s.end,
                    cm=s.cm,
                    snps=s.snps,
                )
                for s in params.segments
            ]

        if note:
            new_text = update_note_text(
                old_text, existing_match, params.segments is not None
            )
        else:
            new_text = update_note_text("", existing_match, True).strip()
            # Reason: a note that is not recognized later would be added again by
            # every further update.
            if not is_dna_note(new_text):
                raise GrampsAPIError("The match has no DNA note and no data was given.")

        note_handle = save_dna_note(conn, person, dna_refs, note, new_text)
        note_id = conn.execute(
            "SELECT gramps_id FROM note WHERE handle=?", (note_handle,)
        ).fetchone()["gramps_id"]

        text = (
            f"DNA match updated: {params.person_id} <-> "
            f"{params.match_person_id}. Note: {note_id} ({note_handle})."
        )
        if note and note_handle != note["handle"]:
            text += (
                f" The previous note {note.get('gramps_id')} is also used elsewhere, "
                "so it was left unchanged and replaced by a new note here."
            )
        if notes.positional:
            text += (
                " The other values were copied from "
                f"{notes.positional['gramps_id']}, which was left unchanged."
            )
            unread = count_unread_fields(old_text)
            if unread:
                text += (
                    f" {unread} header field(s) of {notes.positional['gramps_id']} "
                    "could not be read and are only in that note."
                )
        if len(notes.dna) > 1:
            others = ", ".join(str(n["gramps_id"]) for n in notes.dna[1:])
            text += (
                f" This match has {len(notes.dna) - 1} more DNA note(s), "
                f"left unchanged: {others}."
            )
        other_headers = count_other_headers(old_text)
        if other_headers:
            text += (
                f" {source_note['gramps_id']} has {other_headers} more '#' line(s), "
                "which were not read as DNA data."
            )
        if notes.unrecognized:
            text += (
                " Attached notes not recognized as DNA data, left unchanged: "
                f"{', '.join(str(i) for i in notes.unrecognized)}."
            )
        return [TextContent(type="text", text=text)]

    except GrampsAPIError as e:
        return [TextContent(type="text", text=f"Error: {e}")]

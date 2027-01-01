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
Note data handler for Gramps MCP operations.

Provides clean, direct formatting of note data from handles.
"""

import logging

from ..privacy import LIVING, PrivacyFilter

logger = logging.getLogger(__name__)

# Constants
MAX_NOTE_LENGTH = 500
NOTE_PREVIEW_LENGTH = 50


def note_preview(note_data: dict) -> str:
    """
    Return the beginning of a note's text for use in a list of notes.

    Does not apply privacy mode; callers have to check that themselves.

    Args:
        note_data (dict): Note data from make_api_call.

    Returns:
        str: The text, shortened to NOTE_PREVIEW_LENGTH characters plus "...".
    """
    text = note_data.get("text") or ""
    # Reason: all backends return Gramps' StyledText object, not a plain string.
    if isinstance(text, dict):
        text = text.get("string") or ""
    if len(text) > NOTE_PREVIEW_LENGTH:
        return text[:NOTE_PREVIEW_LENGTH] + "..."
    return text


async def attached_note_line(
    client, tree_id: str, handle: str, privacy: PrivacyFilter
) -> str:
    """
    Return the line of one note in the list of notes of a family or place.

    Args:
        client: Gramps API client instance.
        tree_id (str): Family tree identifier.
        handle (str): Note handle.
        privacy (PrivacyFilter): Filter that decides whether the text is shown.

    Returns:
        str: Type, beginning of the text and Gramps ID, or only the handle if the
            note cannot be read.
    """
    from ..models.api_calls import ApiCalls

    try:
        note_data = await client.make_api_call(
            ApiCalls.GET_NOTE, tree_id=tree_id, handle=handle
        )
        note_type = note_data.get("type", "")
        note_id = note_data.get("gramps_id", "")
        # Reason: unlike get_person, which drops all notes of a living person,
        # families and places themselves are not redacted.
        if await privacy.note_hidden(handle):
            note_text = LIVING
        else:
            note_text = note_preview(note_data)
        return f"- {note_type}: {note_text} ({note_id})"
    except Exception:
        return f"- Note ({handle})"


async def format_note(client, tree_id: str, handle: str) -> str:
    """
    Format note data with text content and type.

    Args:
        client: Gramps API client instance
        tree_id: Family tree identifier
        handle: Note handle

    Returns:
        Formatted note string with content
    """
    if not handle:
        return ""

    try:
        from ..models.api_calls import ApiCalls

        note_data = await client.make_api_call(
            api_call=ApiCalls.GET_NOTE, tree_id=tree_id, handle=handle
        )
        if not note_data:
            return ""

        gramps_id = note_data.get("gramps_id")
        note_type = note_data.get("type")
        text = note_data.get("text", {}).get("string")

        if not text:
            return ""

        if await PrivacyFilter(client, tree_id).note_hidden(handle):
            text = f"{LIVING} (text hidden: attached to living persons only)"

        # Clean up text - remove excessive whitespace but preserve paragraph breaks
        text = text.strip()

        # Truncate if too long
        if len(text) > MAX_NOTE_LENGTH:
            text = text[: MAX_NOTE_LENGTH - 3] + "..."

        return f"{note_type} Note - {gramps_id} - [{handle}]\n{text}\n\n"

    except Exception as e:
        logger.debug(f"Failed to format note {handle}: {e}")
        return ""

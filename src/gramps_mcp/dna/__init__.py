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

"""DNA match data models, parser, and writer for Gramps SQLite databases."""

from .models import DnaMatch, DnaSegment
from .parser import (
    count_other_headers,
    count_unread_fields,
    is_dna_note,
    is_positional_note,
    parse_dna_note,
)
from .writer import save_dna_note, update_note_text, write_dna_match

__all__ = [
    "DnaSegment",
    "DnaMatch",
    "count_other_headers",
    "count_unread_fields",
    "is_dna_note",
    "is_positional_note",
    "parse_dna_note",
    "save_dna_note",
    "update_note_text",
    "write_dna_match",
]

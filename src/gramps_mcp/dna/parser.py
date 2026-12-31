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

"""Parser for DNA match notes stored in Gramps.

Note text format (new, labeled)::

    # Src: AncestryDNA | 45.2 cM | Largest: 32.1 cM | Rel: 3rd Cousin | Side: maternal
    Chromosome\tStart\tEnd\tcM\tSNPs
    1\t1000000\t50000000\t32.1\t8234
    X\t2500000\t8000000\t12.8\t3210

Legacy format (positional, still supported for existing notes)::

    # AncestryDNA | 45.2 cM | Largest: 32.1 cM | 3rd Cousin | Side: maternal

A cM value may have a decimal comma and no space before the unit.  A header with
a cM value or a label makes a note a DNA note.  A positional header without them,
such as ``# AncestryDNA | 3rd Cousin``, looks like any other heading: it is read
only if the reference has no DNA note, and never rewritten.

The header line is optional.  Segment data is tab-separated and may appear
without a preceding header line.  Any other line is free text.
"""

import re
from typing import List, Optional

from .models import DnaMatch, DnaSegment

# Reason: rows of ordinary tables, such as years, must not pass for segments.
# Real shared segments are millions of base pairs long.
_MIN_SEGMENT_LENGTH = 100_000
_CHROMOSOMES = {str(n) for n in range(1, 24)} | {"X", "Y"}


def _parse_cm(value: str) -> float:
    """Read a cM value, with or without its unit.

    Args:
        value (str): For example "45.2 cM", "45.2cM" or "45,2 cM".

    Returns:
        float: The value in centiMorgans.

    Raises:
        ValueError: If the value is not a number, or not a clear one.
    """
    number = value.removesuffix("cM").strip()
    # Reason: "1,234" can be 1234 or 1.234, so three decimals are not guessed.
    if re.fullmatch(r"\d+,(\d{1,2}|\d{4,})", number):
        number = number.replace(",", ".")
    return float(number)


def _parse_header(line: str) -> dict:
    """Parse the pipe-separated header line into a dict of field values.

    Supports both the new labeled format (``Src: …``, ``Rel: …``) and the
    legacy positional format for backwards compatibility with existing notes.

    Args:
        line (str): The header line, starting with '#'.

    Returns:
        dict: Keys from {"source", "shared_cm", "largest_segment",
              "relationship", "side"}, present only when the field was found,
              and "unknown", the list of fields that could not be interpreted.
    """
    result: dict = {}
    # Strip leading '#' and surrounding whitespace before splitting.
    raw = line.lstrip("#").strip()
    if not raw:
        return result

    fields = [f.strip() for f in raw.split("|")]

    unmatched = []
    unknown = []
    for field in fields:
        if field.startswith("Src: "):
            result["source"] = field[len("Src: "):].strip()
        elif field.startswith("Rel: "):
            result["relationship"] = field[len("Rel: "):].strip()
        elif field.startswith("Largest: "):
            try:
                result["largest_segment"] = _parse_cm(field[len("Largest: "):])
            except ValueError:
                unknown.append(field)
        elif field.startswith("Side: "):
            result["side"] = field[len("Side: "):].strip()
        elif field.endswith("cM") and "cM" not in field[:-2]:
            # Reason: shared_cm is the only plain "X cM" field without a prefix.
            try:
                result["shared_cm"] = _parse_cm(field)
            except ValueError:
                unknown.append(field)
        else:
            unmatched.append(field)

    # Backward-compatible fallback for legacy positional format: if no labeled
    # source/relationship was found, treat the first unmatched non-cM field as
    # source and the next as relationship (old behaviour).
    if "source" not in result or "relationship" not in result:
        for item in unmatched:
            if "source" not in result and "cM" not in item:
                result["source"] = item
            elif "relationship" not in result:
                result["relationship"] = item
            else:
                unknown.append(item)
    else:
        unknown.extend(unmatched)

    if unknown:
        result["unknown"] = unknown
    return result


def find_dna_header(lines: List[str]) -> Optional[int]:
    """Find the header line that holds DNA data.

    A '#' line counts only with a cM value or a labeled field, because ordinary
    notes can start with a heading such as "# Research log".

    Args:
        lines (list[str]): Lines of a note.

    Returns:
        Optional[int]: Index of the first DNA header line, or None.
    """
    for index, line in enumerate(lines):
        stripped = line.strip()
        if not stripped.startswith("#"):
            continue
        header = _parse_header(stripped)
        if "shared_cm" in header or "largest_segment" in header:
            return index
        fields = [f.strip() for f in stripped.lstrip("#").split("|")]
        if any(f.startswith(("Src: ", "Rel: ", "Side: ")) for f in fields):
            return index
    return None


def is_positional_note(text: str) -> bool:
    """Tell whether a note starts with a header that has several fields.

    Args:
        text (str): Raw note text.

    Returns:
        bool: True if the first line is a '#' line containing '|'.
    """
    first_line = text.strip().split("\n")[0]
    return first_line.startswith("#") and "|" in first_line


def _find_header(text: str) -> Optional[int]:
    """Find the header line parse_dna_note reads.

    Args:
        text (str): Raw note text.

    Returns:
        Optional[int]: Index of the line, or None without any '#' line.
    """
    lines = text.split("\n")
    index = find_dna_header(lines)
    if index is not None:
        return index
    headings = [i for i, line in enumerate(lines) if line.strip().startswith("#")]
    if not headings:
        return None
    return headings[0] if is_positional_note(text) else headings[-1]


def count_other_headers(text: str) -> int:
    """Count the '#' lines of a note that parse_dna_note does not read.

    Args:
        text (str): Raw note text.

    Returns:
        int: Number of '#' lines besides the header.
    """
    headings = [x for x in text.split("\n") if x.strip().startswith("#")]
    return max(len(headings) - 1, 0)


def count_unread_fields(text: str) -> int:
    """Count the fields of the header that parse_dna_note cannot interpret.

    Args:
        text (str): Raw note text.

    Returns:
        int: Number of fields, such as "~45 cM", that are not in its result.
    """
    index = _find_header(text)
    if index is None:
        return 0
    header = _parse_header(text.split("\n")[index].strip())
    return len(header.get("unknown", []))


def is_column_header(line: str) -> bool:
    """Tell whether a line is the column-header row of the segment table.

    Args:
        line (str): One line of a note.

    Returns:
        bool: True for the tab-separated row starting with "Chromosome".
    """
    return line.strip().startswith("Chromosome\t")


def is_dna_note(text: str) -> bool:
    """Tell whether a note holds DNA match data.

    Args:
        text (str): Raw note text.

    Returns:
        bool: True with a DNA header line or at least one plausible segment.
    """
    lines = text.split("\n")
    if find_dna_header(lines) is not None:
        return True
    segments = _parse_segments(lines)
    if any(is_column_header(line) for line in lines):
        return bool(segments)
    return any(
        s.chromosome.lower().removeprefix("chr").upper() in _CHROMOSOMES
        and s.end - s.start >= _MIN_SEGMENT_LENGTH
        for s in segments
    )


def parse_segment(line: str) -> Optional[DnaSegment]:
    """Parse one tab-separated segment line.

    Args:
        line (str): One line of a note.

    Returns:
        Optional[DnaSegment]: The segment, or None if the line is not one.
    """
    parts = line.strip().split("\t")
    if len(parts) < 4:
        return None
    try:
        snps: Optional[int] = None
        if len(parts) >= 5 and parts[4].strip():
            snps = int(parts[4].strip())
        return DnaSegment(
            chromosome=parts[0],
            start=int(parts[1]),
            end=int(parts[2]),
            cm=float(parts[3]),
            snps=snps,
        )
    except ValueError:
        return None


def _parse_segments(lines: List[str]) -> List[DnaSegment]:
    """Parse tab-separated segment lines into DnaSegment objects.

    Args:
        lines (list[str]): Lines of a note. Lines that are not segments, such
            as the column-header row, are skipped.

    Returns:
        list[DnaSegment]: Parsed segments; empty list when no valid lines exist.
    """
    parsed = (parse_segment(line) for line in lines)
    return [segment for segment in parsed if segment is not None]


def parse_dna_note(text: str) -> DnaMatch:
    """Parse a Gramps note text containing DNA match data.

    The caller is responsible for setting match_handle on the returned object
    once the Gramps handle of the matched person is known.

    Args:
        text (str): Raw note text, possibly containing a '#' header line
            followed by tab-separated segment rows.

    Returns:
        DnaMatch: Parsed match object with match_handle set to empty string.
    """
    if not text or not text.strip():
        return DnaMatch(match_handle="", shared_cm=0.0)

    lines = text.split("\n")
    header_index = _find_header(text)
    header_fields: dict = {}
    segment_lines: List[str] = []

    for index, line in enumerate(lines):
        stripped = line.strip()
        if not stripped.startswith("#"):
            segment_lines.append(line)
        elif index == header_index:
            header_fields = _parse_header(stripped)

    shared_cm = header_fields.get("shared_cm", 0.0)
    segments = _parse_segments(segment_lines)

    return DnaMatch(
        match_handle="",
        shared_cm=shared_cm,
        largest_segment=header_fields.get("largest_segment"),
        relationship=header_fields.get("relationship"),
        side=header_fields.get("side"),
        source=header_fields.get("source"),
        segments=segments,
    )

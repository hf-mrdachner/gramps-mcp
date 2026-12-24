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
Tests for merging person fields that hold embedded objects (issue #72).

URLs, attributes, addresses and LDS ordinances are stored inside the person
and have no "ref" handle, unlike event, media or person references.
"""

import json
import sqlite3

import pytest

from gramps_mcp.merge.operations import merge_persons, split_person

from .test_merge_tools import _SCHEMA, _insert_person, _person, _winner_json


def _url(text: str) -> dict:
    """Build a Gramps Url object."""
    return {
        "_class": "Url", "private": False, "path": f"https://example.org/{text}",
        "desc": text, "type": {"_class": "UrlType", "value": 2, "string": ""},
    }


def _attribute(text: str) -> dict:
    """Build a Gramps Attribute object."""
    return {
        "_class": "Attribute", "private": False, "value": text,
        "type": {"_class": "AttributeType", "value": 0, "string": "Hof"},
        "citation_list": [], "note_list": [],
    }


def _address(text: str) -> dict:
    """Build a Gramps Address object."""
    return {
        "_class": "Address", "private": False, "city": text, "street": "",
        "date": {"_class": "Date", "dateval": [0, 0, 1850, False]},
        "citation_list": [], "note_list": [],
    }


def _lds_ord(text: str) -> dict:
    """Build a Gramps LdsOrd object."""
    return {
        "_class": "LdsOrd", "private": False, "type": 0, "status": 0,
        "temple": text, "place": "", "famc": None,
        "date": {"_class": "Date", "dateval": [0, 0, 1900, False]},
        "citation_list": [], "note_list": [],
    }


FIELDS = [
    ("urls", _url),
    ("attribute_list", _attribute),
    ("address_list", _address),
    ("lds_ord_list", _lds_ord),
]


def _make_db(field: str, winner: list, loser: list) -> sqlite3.Connection:
    """Create a DB with persons h_w and h_l holding the given entries."""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(_SCHEMA)
    for handle, gramps_id, items in (("h_w", "I_W", winner), ("h_l", "I_L", loser)):
        person = _person(handle, gramps_id, "Hans", "Mueller", 1, [])
        person[field] = items
        _insert_person(conn, "Hans", "Mueller", 1, person)
    conn.commit()
    return conn


@pytest.mark.parametrize("field,build", FIELDS, ids=[f for f, _ in FIELDS])
class TestMergeEmbeddedObjects:
    """merge_persons must carry over entries that have no "ref" handle."""

    @pytest.mark.parametrize(
        "winner,loser,expected",
        [
            (["a"], [], ["a"]),
            ([], ["b"], ["b"]),
            (["a"], ["b"], ["a", "b"]),
            (["a"], ["a", "b"], ["a", "b"]),
        ],
        ids=["winner_only", "loser_only", "both_different", "both_overlapping"],
    )
    def test_entries_combined(self, field, build, winner, loser, expected):
        """Loser entries are added, identical ones are not duplicated."""
        winner_items = [build(t) for t in winner]
        conn = _make_db(field, winner_items, [build(t) for t in loser])

        preview = merge_persons(conn, "h_w", "h_l", dry_run=True)
        assert _winner_json(conn)[field] == winner_items
        changes = merge_persons(conn, "h_w", "h_l", dry_run=False)

        assert _winner_json(conn)[field] == [build(t) for t in expected]
        assert preview == changes
        added = len(expected) - len(winner)
        assert changes == ([f"+{added} {field}"] if added else [])

    def test_key_order_does_not_matter(self, field, build):
        """The same entry with its JSON keys in another order is identical."""
        reordered = dict(reversed(list(build("a").items())))
        conn = _make_db(field, [build("a")], [reordered])

        merge_persons(conn, "h_w", "h_l", dry_run=False)

        assert _winner_json(conn)[field] == [build("a")]

    def test_near_duplicate_is_kept(self, field, build):
        """An entry differing in a single property is kept, so nothing is lost."""
        private = {**build("a"), "private": True}
        conn = _make_db(field, [build("a")], [private])

        merge_persons(conn, "h_w", "h_l", dry_run=False)

        assert _winner_json(conn)[field] == [build("a"), private]

    def test_split_restores_loser(self, field, build, tmp_path):
        """split_person brings the loser back with its original entries."""
        backup = str(tmp_path / "backups.json")
        conn = _make_db(field, [build("a")], [build("a"), build("b")])

        merge_persons(conn, "h_w", "h_l", dry_run=False, backup_file=backup)
        split_person(conn, "I_W", backup)

        row = conn.execute(
            "SELECT json_data FROM person WHERE handle='h_l'"
        ).fetchone()
        assert json.loads(row["json_data"])[field] == [build("a"), build("b")]
        # split_person leaves the merged data on the winner by design
        assert _winner_json(conn)[field] == [build("a"), build("b")]

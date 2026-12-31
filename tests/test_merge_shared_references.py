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
Tests for merging persons that reference the same object (issue #80).

The loser's reference may hold details that the winner's lacks: notes,
citations, attributes, a role, a relationship or an image region. None of them
may disappear without being reported.
"""

import json
import sqlite3
from typing import List

import pytest

from gramps_mcp._gramps_references import person_references
from gramps_mcp.merge.operations import load_backups, merge_persons, split_person

from .test_merge_tools import (
    _SCHEMA,
    _event,
    _insert_event,
    _insert_person,
    _person,
    _winner_json,
)
from .test_split_references import _rows

BIRTH = 12
UNKNOWN, PRIMARY, WITNESS = -1, 1, 7


def _role(value: int, string: str = "") -> dict:
    """Return a Gramps EventRoleType object."""
    return {"_class": "EventRoleType", "value": value, "string": string}


def _attribute(value: str, **fields) -> dict:
    """Return a Gramps Attribute object."""
    return {
        "_class": "Attribute",
        "type": {"_class": "AttributeType", "value": 0, "string": "Age"},
        "value": value,
        "private": False,
        "citation_list": [],
        "note_list": [],
        **fields,
    }


_BASE = {"private": False, "citation_list": [], "note_list": []}


def _event_ref(role=PRIMARY, **fields) -> dict:
    """Return an EventRef to the shared event; role is a number or an object."""
    role = role if isinstance(role, dict) else _role(role)
    base = {"_class": "EventRef", "ref": "shared", "role": role}
    return {**base, **_BASE, "attribute_list": [], **fields}


def _media_ref(rect=None, **fields) -> dict:
    """Return a MediaRef to the shared image."""
    base = {"_class": "MediaRef", "ref": "shared", "rect": rect}
    return {**base, **_BASE, "attribute_list": [], **fields}


def _person_ref(rel: str = "", **fields) -> dict:
    """Return a PersonRef to the shared person."""
    return {"_class": "PersonRef", "ref": "shared", "rel": rel, **_BASE, **fields}


REFS = [
    ("event_ref_list", _event_ref),
    ("media_list", _media_ref),
    ("person_ref_list", _person_ref),
]
ALL_TYPES = pytest.mark.parametrize("field,build", REFS, ids=[f for f, _ in REFS])


def _make_db(winner: dict, loser: dict) -> sqlite3.Connection:
    """Create a database with h_w, h_l and the event both may reference."""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(_SCHEMA)
    _insert_event(conn, _event("shared", "E1", BIRTH, 1850))
    for handle, gramps_id, fields in (("h_w", "I_W", winner), ("h_l", "I_L", loser)):
        person = {**_person(handle, gramps_id, "Hans", "Mueller", 1, []), **fields}
        _insert_person(conn, "Hans", "Mueller", 1, person)
        conn.executemany(
            "INSERT INTO reference VALUES (?, 'Person', ?, ?)",
            [(handle, ref, cls) for cls, ref in person_references(person)],
        )
    conn.commit()
    return conn


def _merge(conn: sqlite3.Connection, backup_file=None) -> List[str]:
    """Merge h_l into h_w and check what must hold after every merge."""
    before = list(conn.iterdump())
    preview = merge_persons(conn, "h_w", "h_l", dry_run=True)
    assert list(conn.iterdump()) == before
    changes = merge_persons(conn, "h_w", "h_l", dry_run=False, backup_file=backup_file)
    assert changes == preview
    assert _rows(conn, "h_w") == person_references(_winner_json(conn))
    return changes


def _merge_lists(field: str, winner: list, loser: list):
    """Merge two persons that differ in one list; return it and the changes."""
    conn = _make_db({field: winner}, {field: loser})
    changes = _merge(conn)
    return _winner_json(conn)[field], changes


@ALL_TYPES
class TestDetailsAreCombined:
    """Notes, citations and privacy work the same on all reference types."""

    def test_notes_and_citations(self, field, build):
        """Both references keep their handles, without duplicates."""
        merged, changes = _merge_lists(
            field,
            [build(note_list=["n1"], citation_list=["c1"])],
            [build(note_list=["n1", "n2"], citation_list=["c2", "c1"])],
        )
        assert merged == [build(note_list=["n1", "n2"], citation_list=["c1", "c2"])]
        assert changes == [f"{field} shared: +1 citation_list; +1 note_list"]

    @pytest.mark.parametrize("empty", [None, "missing"])
    def test_null_or_missing_lists(self, field, build, empty):
        """The winner's lists may be null or missing."""
        winner = build(note_list=None, citation_list=None)
        if empty == "missing":
            del winner["note_list"], winner["citation_list"]
        merged, _ = _merge_lists(
            field, [winner], [build(note_list=["n1"], citation_list=["c1"])]
        )
        assert merged == [build(note_list=["n1"], citation_list=["c1"])]

    def test_loser_with_null_lists(self, field, build):
        """Null lists of the loser add nothing."""
        winner = build(note_list=["n1"])
        merged, changes = _merge_lists(
            field, [winner], [build(note_list=None, citation_list=None)]
        )
        assert merged == [winner]
        assert changes == []

    def test_equal_references(self, field, build):
        """Equal references are one entry and no change."""
        ref = build(note_list=["n1"])
        assert _merge_lists(field, [ref], [ref]) == ([ref], [])

    def test_private_loser(self, field, build):
        """As in Gramps, the result is private if one of both is."""
        merged, changes = _merge_lists(field, [build()], [build(private=True)])
        assert merged == [build(private=True)]
        assert changes == [f"{field} shared: now private"]

    def test_private_winner(self, field, build):
        """The loser's public flag is dropped, but not silently."""
        merged, changes = _merge_lists(field, [build(private=True)], [build()])
        assert merged == [build(private=True)]
        assert changes == [f"{field} shared: stays private, the other was public"]

    def test_split_restores_loser(self, field, build, tmp_path):
        """The backup holds the loser as it was before the merge."""
        backup = str(tmp_path / "merge_backups.json")
        first, second = (
            _attribute("30", note_list=["n1"]),
            _attribute("30", note_list=["n2"]),
        )
        loser = [
            build(attribute_list=[first], note_list=["n3"]),
            build(attribute_list=[second], private=True),
        ]
        conn = _make_db({field: [build()]}, {field: loser})
        original = conn.execute(
            "SELECT json_data FROM person WHERE handle='h_l'"
        ).fetchone()[0]

        _merge(conn, backup)
        assert load_backups(backup)[0]["loser_json"] == json.loads(original)
        split_person(conn, "I_W", backup)

        restored = conn.execute(
            "SELECT json_data FROM person WHERE handle='h_l'"
        ).fetchone()[0]
        assert json.loads(restored) == json.loads(original)
        assert _rows(conn, "h_l") == person_references(json.loads(original))


VALUES = [
    ("event_ref_list", "role", _role(WITNESS), _role(PRIMARY)),
    ("event_ref_list", "role", _role(0, "Host"), _role(0, "Guest")),
    ("media_list", "rect", [1, 2, 3, 4], [5, 6, 7, 8]),
    ("person_ref_list", "rel", "Godfather", "Uncle"),
]
EMPTY = [
    ("event_ref_list", "role", _role(UNKNOWN), _role(WITNESS)),
    ("event_ref_list", "role", _role(0, ""), _role(WITNESS)),
    ("media_list", "rect", None, [1, 2, 3, 4]),
    ("media_list", "rect", [], [1, 2, 3, 4]),
    ("media_list", "rect", [0, 0, 0, 0], [1, 2, 3, 4]),
    ("media_list", "rect", [0, 0, 100, 100], [1, 2, 3, 4]),
    ("person_ref_list", "rel", "", "Godfather"),
    ("person_ref_list", "rel", None, "Godfather"),
]


class TestConflictingValues:
    """Role, region and relationship decide whether two references are one."""

    @pytest.mark.parametrize("field,key,first,second", VALUES)
    def test_both_references_kept(self, field, key, first, second):
        """Different values are two references, each with its own details."""
        build = dict(REFS)[field]
        winner = build(**{key: first}, note_list=["n1"])
        loser = build(**{key: second}, note_list=["n2"])
        merged, changes = _merge_lists(field, [winner], [loser])
        assert merged == [winner, loser]
        assert changes == [
            f"+1 {field}",
            f"{field} shared: kept both, different {key}",
        ]

    @pytest.mark.parametrize("field,key,empty,real", EMPTY)
    def test_real_value_wins(self, field, key, empty, real):
        """An empty value is no conflict, on either side."""
        build = dict(REFS)[field]
        blank, filled = build(**{key: empty}), build(**{key: real})

        merged, changes = _merge_lists(field, [blank], [filled])
        assert merged == [filled]
        assert changes == [f"{field} shared: {key} taken over"]

        assert _merge_lists(field, [filled], [blank]) == ([filled], [])

    def test_missing_role_is_primary(self):
        """Gramps creates references with the role Primary."""
        blank = _event_ref()
        del blank["role"]
        merged, _ = _merge_lists("event_ref_list", [blank], [_event_ref(WITNESS)])
        assert merged == [blank, _event_ref(WITNESS)]
        merged, changes = _merge_lists("event_ref_list", [blank], [_event_ref()])
        assert (merged, changes) == ([blank], [])

    def test_equal_value_preferred_over_empty(self):
        """Details go to the reference with the same region."""
        region = [1, 2, 3, 4]
        merged, _ = _merge_lists(
            "media_list",
            [_media_ref(), _media_ref(region)],
            [_media_ref(region, note_list=["n1"])],
        )
        assert merged == [_media_ref(), _media_ref(region, note_list=["n1"])]

    def test_two_references_of_the_loser(self):
        """Two regions of an image that only the loser has are both kept."""
        refs = [_media_ref([1, 2, 3, 4]), _media_ref([5, 6, 7, 8])]
        assert _merge_lists("media_list", [], refs) == (refs, ["+2 media_list"])


class TestAttributes:
    """Attributes of references are merged like in Gramps."""

    def test_different_values(self):
        """An attribute with another value is added."""
        merged, changes = _merge_lists(
            "event_ref_list",
            [_event_ref(attribute_list=[_attribute("30")])],
            [_event_ref(attribute_list=[_attribute("30"), _attribute("31")])],
        )
        assert merged[0]["attribute_list"] == [_attribute("30"), _attribute("31")]
        assert changes == ["event_ref_list shared: +1 attribute_list"]

    def test_same_type_and_value(self):
        """Details of equal attributes are combined and reported."""
        merged, changes = _merge_lists(
            "media_list",
            [_media_ref(attribute_list=[_attribute("30", note_list=["n1"])])],
            [
                _media_ref(
                    attribute_list=[
                        _attribute("30", note_list=["n2"], citation_list=["c1"])
                    ]
                )
            ],
        )
        assert merged[0]["attribute_list"] == [
            _attribute("30", note_list=["n1", "n2"], citation_list=["c1"])
        ]
        assert changes == [
            "media_list shared: attribute_list: +1 citation_list; "
            "attribute_list: +1 note_list"
        ]

    def test_null_list(self):
        """The winner's attribute list may be null."""
        merged, _ = _merge_lists(
            "event_ref_list",
            [_event_ref(attribute_list=None)],
            [_event_ref(attribute_list=[_attribute("30")])],
        )
        assert merged == [_event_ref(attribute_list=[_attribute("30")])]


@pytest.mark.parametrize("index", ["birth_ref_index", "death_ref_index"])
class TestEventIndex:
    """birth_ref_index and death_ref_index point at the primary reference."""

    def _merged(self, index, winner, winner_idx, loser, loser_idx):
        """Return the merged event_ref_list, the index and the changes."""
        conn = _make_db(
            {"event_ref_list": winner, index: winner_idx},
            {"event_ref_list": loser, index: loser_idx},
        )
        changes = _merge(conn)
        merged = _winner_json(conn)
        return merged["event_ref_list"], merged[index], changes

    def test_winner_is_witness(self, index):
        """The adopted index is the loser's reference, not the first one."""
        refs, idx, changes = self._merged(
            index, [_event_ref(WITNESS)], -1, [_event_ref()], 0
        )
        assert refs == [_event_ref(WITNESS), _event_ref()]
        assert idx == 1
        assert f"adopted {index}" in changes

    def test_loser_is_witness(self, index):
        """The winner's index stays."""
        refs, idx, _ = self._merged(index, [_event_ref()], 0, [_event_ref(WITNESS)], -1)
        assert refs == [_event_ref(), _event_ref(WITNESS)]
        assert idx == 0

    def test_combined_reference(self, index):
        """The index follows the loser's reference into the winner's."""
        other = _event_ref(ref="other")
        refs, idx, _ = self._merged(
            index, [other, _event_ref()], -1, [_event_ref(note_list=["n1"])], 0
        )
        assert refs == [other, _event_ref(note_list=["n1"])]
        assert idx == 1

    def test_index_on_a_witness_reference(self, index):
        """If a primary reference to the event is added, the index moves there."""
        _, idx, changes = self._merged(
            index, [_event_ref(WITNESS)], 0, [_event_ref()], 0
        )
        assert idx == 1
        assert f"{index} moved to the primary reference" in changes

        _, idx, _ = self._merged(index, [_event_ref()], -1, [_event_ref(WITNESS)], 0)
        assert idx == 0

    def test_own_event_with_unknown_role(self, index):
        """The person's own birth must not become one they witnessed."""
        unknown, witness = _event_ref(UNKNOWN), _event_ref(WITNESS)
        refs, idx, _ = self._merged(index, [unknown], 0, [witness], -1)
        assert (refs, idx) == ([unknown, witness], 0)

        refs, idx, _ = self._merged(index, [witness], -1, [unknown], 0)
        assert (refs, idx) == ([witness, unknown], 1)

        refs, idx, _ = self._merged(index, [unknown], 0, [_event_ref()], 0)
        assert (refs, idx) == ([_event_ref()], 0)


@pytest.mark.parametrize(
    "loser",
    [[UNKNOWN, WITNESS], [WITNESS, UNKNOWN], [UNKNOWN, PRIMARY, WITNESS]],
)
@pytest.mark.parametrize("birth", [True, False])
def test_unknown_role_is_filled_once(loser, birth):
    """A second role of the loser is not merged into the same reference."""
    index = loser.index(UNKNOWN) if birth else -1
    conn = _make_db(
        {"event_ref_list": [_event_ref(UNKNOWN)]},
        {"event_ref_list": list(map(_event_ref, loser)), "birth_ref_index": index},
    )
    _merge(conn)
    merged = _winner_json(conn)
    roles = [ref["role"]["value"] for ref in merged["event_ref_list"]]
    assert roles.count(WITNESS) == 1 and len(roles) == 2 + (
        PRIMARY in loser and not birth
    )
    if birth:
        assert roles[merged["birth_ref_index"]] in (UNKNOWN, PRIMARY)


def test_plain_handles_and_nested_rows():
    """Handle lists stay as before; the rows are those of the merged data."""
    loser_name = _person("h_l", "I_L", "Hans", "Mueller", 1, [])["primary_name"]
    conn = _make_db(
        {"note_list": ["n1"], "tag_list": ["t1"]},
        {
            "note_list": ["n1", "n2"],
            "citation_list": ["c1"],
            "tag_list": ["t1", "t2"],
            "family_list": ["f1"],
            "parent_family_list": ["f2"],
            "primary_name": {**loser_name, "note_list": ["n_name"]},
        },
    )
    assert _merge(conn) == [
        "+1 citation_list",
        "+1 note_list",
        "+1 tag_list",
        "+1 family_list",
        "+1 parent_family_list",
        "primary_name: +1 note_list",
    ]
    merged = _winner_json(conn)
    assert merged["note_list"] == ["n1", "n2"]
    assert merged["tag_list"] == ["t1", "t2"]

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
Every value of a small tree is set to null once, and all merge tools must work.

The tree has two duplicate persons with everything the tools read: events,
families, alternate names, references between persons and a linked note.
"""

import copy
import json
import sqlite3
from typing import Any, Dict, Iterator, Tuple

import pytest

from gramps_mcp._living import _is_living_local
from gramps_mcp.merge.detect import find_duplicate_persons
from gramps_mcp.merge.operations import merge_persons, split_person
from gramps_mcp.privacy import LocalPrivacy

from .conftest_sqlite import _SCHEMA
from .test_merge_shared_references import _attribute, _media_ref
from .test_merge_tools import _cref, _eref, _event, _name, _person

Store = Dict[Tuple[str, str], dict]
# Reason: copying an empty database is much faster than creating its tables.
_EMPTY_DB = sqlite3.connect(":memory:")
_EMPTY_DB.executescript(_SCHEMA)
# Reason: without them a record cannot be identified at all.
_IDENTITY = ("handle", "gramps_id", "_class")


def _duplicate(handle: str, other: str, event: str) -> dict:
    """Return one of the two duplicate persons."""
    name = _name("Hans", "Mueller")
    birth = {**_eref(event), "citation_list": [f"c_{handle}"]}
    birth["attribute_list"] = [_attribute("1", note_list=[f"n_{handle}"])]
    alternates = [_name("Johann", "Mueller"), _name("Hans", f"Bauer {handle}")]
    person = _person(handle, handle.upper(), "Hans", "Mueller", 1, [birth], 0)
    person.update(
        primary_name={**name, "date": {"_class": "Date", "dateval": [1, 2, 1850]}},
        alternate_names=alternates,
        family_list=[f"f_{handle}"],
        parent_family_list=["f_par"],
        citation_list=[f"c_{handle}"],
        note_list=["n0"],
        attribute_list=[_attribute("2")],
        media_list=[_media_ref([1, 2, 3, 4])],
        person_ref_list=[
            {"_class": "PersonRef", "ref": ref, "rel": "x", "note_list": ["n1"]}
            for ref in (other, "h_x")
        ],
    )
    return person


def _tree(siblings: bool) -> Store:
    """
    Return all objects of the tree by table and handle.

    Args:
        siblings: Whether both duplicates are children of the same family. The
            merge has to combine their entries, but the search ignores siblings.
    """
    objects: Store = {
        ("person", "h_w"): _duplicate("h_w", "h_l", "e_w"),
        ("person", "h_l"): _duplicate("h_l", "h_w", "e_l"),
    }
    other = _person("h_x", "H_X", "Eva", "Bauer", 0, [_eref("e_x", 7)])
    # Reason: with both families listed, the search would see close relatives.
    other["family_list"] = ["f_h_w"]
    other["person_ref_list"] = [
        {"_class": "PersonRef", "ref": ref, "rel": "x", "note_list": ["n1"]}
        for ref in ("h_w", "h_l")
    ]
    objects["person", "h_x"] = other
    for handle, kind in (("e_w", 12), ("e_l", 12), ("e_x", 13)):
        event = _event(handle, handle.upper(), kind, 1850, "p1", [f"c_{handle}"])
        event["date"]["text"] = ""
        event["attribute_list"] = [_attribute("1")]
        event["media_list"] = [_media_ref(None)]
        objects["event", handle] = event
    parents = {"father_handle": None, "mother_handle": "h_x"}
    children = [_cref("h_w"), _cref("h_l" if siblings else "h_s")]
    own = {"mother_handle": "h_x", "child_ref_list": [_cref("h_c")]}
    for handle, fields in (
        ("f_par", {**parents, "child_ref_list": children}),
        ("f_h_w", {**own, "father_handle": "h_w"}),
        ("f_h_l", {**own, "father_handle": "h_l"}),
    ):
        family = {"_class": "Family", "handle": handle, "gramps_id": handle.upper()}
        family["event_ref_list"] = [_eref("e_l", 8), _eref("e_w", 8)]
        objects["family", handle] = {**family, **fields}
    link = {"name": {"value": 8}, "value": "gramps://Person/handle/h_l"}
    objects["note", "n0"] = {
        "_class": "Note",
        "handle": "n0",
        "gramps_id": "N0",
        "text": {"string": "x", "tags": [link]},
    }
    return objects


def _write(conn: sqlite3.Connection, objects: Store) -> None:
    """Write all objects, with the columns that detection reads."""
    _EMPTY_DB.backup(conn)
    for (table, handle), obj in objects.items():
        conn.execute(
            f"INSERT INTO {table} (handle, gramps_id, json_data) VALUES (?, ?, ?)",
            (handle, handle.upper(), json.dumps(obj)),
        )
    conn.execute(
        "UPDATE person SET given_name='Hans', surname='Mueller', gender=1 "
        "WHERE handle != 'h_x'"
    )
    conn.commit()


def _connect(objects: Store) -> sqlite3.Connection:
    """Return an in-memory database with the objects."""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    _write(conn, objects)
    return conn


def _paths(value: Any, path: tuple = ()) -> Iterator[tuple]:
    """Yield the path of every value nested in a JSON value."""
    if isinstance(value, dict):
        items: Any = value.items()
    elif isinstance(value, list):
        items = enumerate(value)
    else:
        return
    for key, item in items:
        if key not in _IDENTITY:
            yield (*path, key)
            yield from _paths(item, (*path, key))


def _replace(objects: Store, key: Tuple[str, str], path: tuple, value: Any) -> Store:
    """Return a copy of the objects in which one value is replaced."""
    changed = {**objects, key: copy.deepcopy(objects[key])}
    parent = changed[key]
    for step in path[:-1]:
        parent = parent[step]
    parent[path[-1]] = value
    return changed


def _without_entry(objects: Store, key: Tuple[str, str], path: tuple) -> Store:
    """Return a copy of the objects in which one list entry is missing."""
    changed = {**objects, key: copy.deepcopy(objects[key])}
    parent: Any = changed[key]
    for step in path[:-1]:
        parent = parent[step]
    del parent[path[-1]]
    return changed


def _lookup(obj: Any, path: tuple) -> Any:
    """Return the value at a path."""
    for step in path:
        obj = obj[step]
    return obj


def _without_events(objects: Store) -> Store:
    """Return a copy of the objects in which no person has an event."""
    none = {"event_ref_list": [], "birth_ref_index": -1}
    return {k: {**o, **none} if k[0] == "person" else o for k, o in objects.items()}


TREE = _tree(siblings=True)
SEARCH_TREE = _tree(siblings=False)
PERSONS = [key for key in TREE if key[0] == "person"]
EVENT_FIELDS = ("event_ref_list", "birth_ref_index", "death_ref_index")


@pytest.mark.parametrize("key", SEARCH_TREE, ids="-".join)
def test_null_is_found_like_an_empty_value(key, monkeypatch):
    """The duplicate search gives the same result for null and for empty."""
    monkeypatch.setenv("GRAMPS_PRIVACY_MODE", "true")
    tree = SEARCH_TREE
    assert len(find_duplicate_persons(_connect(tree))) == 1
    for path in _paths(tree[key]):
        value = _lookup(tree[key], path)
        if path[-2:-1] == ("dateval",):
            expected = _replace(tree, key, path, 0)
        elif isinstance(path[-1], int):
            expected = _without_entry(tree, key, path)
        elif isinstance(value, (list, dict, str)):
            expected = _replace(tree, key, path, type(value)())
        else:
            continue
        found = find_duplicate_persons(_connect(_replace(tree, key, path, None)))
        assert found == find_duplicate_persons(_connect(expected)), path


@pytest.mark.parametrize(
    "key,privacy",
    [(key, "true") for key in TREE]
    + [(key, "false") for key in TREE if key[0] == "person"],
    ids=lambda value: value if isinstance(value, str) else "-".join(value),
)
def test_merge_and_split_with_one_null(key, privacy, tmp_path, monkeypatch):
    """A null value anywhere stops neither the merge nor the split."""
    monkeypatch.setenv("GRAMPS_PRIVACY_MODE", privacy)
    for number, path in enumerate(_paths(TREE[key])):
        if privacy == "false" and path[0] not in ("primary_name", "person_ref_list"):
            # Reason: only these are read differently without privacy mode.
            continue
        objects = _replace(TREE, key, path, None)
        conn = _connect(objects)
        backup = str(tmp_path / f"{number}.json")

        split_person(conn, "H_W", backup)
        preview = merge_persons(conn, "h_w", "h_l", dry_run=True)
        changes = merge_persons(conn, "h_w", "h_l", dry_run=False, backup_file=backup)
        assert changes == preview, path
        messages = split_person(conn, "H_W", backup)

        assert "Restored: 1/1 person(s)" in messages, path
        assert "None" not in "".join([*changes, *messages]), path
        row = conn.execute("SELECT json_data FROM person WHERE handle='h_l'").fetchone()
        assert json.loads(row["json_data"]) == objects["person", "h_l"], path


@pytest.mark.parametrize("privacy", ["false", "true"])
@pytest.mark.parametrize("field", EVENT_FIELDS)
@pytest.mark.parametrize("key", PERSONS, ids="-".join)
def test_null_in_person_without_events(key, field, privacy, tmp_path, monkeypatch):
    """Null event fields of persons without events change no result."""
    monkeypatch.setenv("GRAMPS_PRIVACY_MODE", privacy)
    tree = _without_events(SEARCH_TREE)
    expected = find_duplicate_persons(_connect(tree))
    # Reason: the living check of h_x only runs if they are named as a relative.
    assert "gemeinsame Verwandte" in expected[0].reasons[-1]
    assert find_duplicate_persons(_connect(_replace(tree, key, (field,), None))) == (
        expected
    )

    results = []
    for number, objects in enumerate((tree, _replace(tree, key, (field,), None))):
        conn = _connect(objects)
        backup = str(tmp_path / f"{number}.json")
        changes = merge_persons(conn, "h_w", "h_l", dry_run=False, backup_file=backup)
        results.append((changes, split_person(conn, "H_W", backup)))
    assert results[0] == results[1]


@pytest.mark.parametrize(
    "index,refs", [(None, []), (None, None), (None, [None]), (0, [None])]
)
def test_null_is_no_proof_of_death(index, refs):
    """Without events to look up, a null index or reference proves no death."""
    person = {"birth_ref_index": None, "death_ref_index": index, "event_ref_list": refs}
    assert _is_living_local(person) is True


class TestOwnerOfEvent:
    """Null event references do not change whose event it is."""

    @pytest.mark.parametrize("year,private", [(1850, False), (2020, True)])
    @pytest.mark.parametrize("role", [1, 14, 0])
    @pytest.mark.parametrize("position", [0, 1])
    def test_event_private(self, year, private, role, position):
        """The birth of a possibly living person stays private."""
        person = _person("h_p", "H_P", "Eva", "Bauer", 0, [_eref("e_p", role)])
        birth = _event("e_p", "E_P", 12, year)
        objects = {("person", "h_p"): person, ("event", "e_p"): birth}
        before = LocalPrivacy(_connect(objects)).event_private("e_p")
        person["event_ref_list"].insert(position, None)

        # Reason: a custom role tells no birth year, so the person may be living.
        assert before is (private or role == 0)
        assert LocalPrivacy(_connect(objects)).event_private("e_p") is before


class TestResults:
    """What null values lead to in detail."""

    def _merge(self, *changes: tuple) -> Tuple[list, dict]:
        """Merge after replacing (key, path, value), return changes and winner."""
        objects = TREE
        for change in changes:
            objects = _replace(objects, *change)
        conn = _connect(objects)
        result = merge_persons(conn, "h_w", "h_l", dry_run=False)
        row = conn.execute("SELECT json_data FROM person WHERE handle='h_w'").fetchone()
        return result, json.loads(row["json_data"])

    @pytest.mark.parametrize("value", [None, {"_class": "Date", "dateval": None}])
    def test_event_without_date(self, value):
        """An undated event is no duplicate of a dated one, but of an undated one."""
        winner, loser = [(("event", e), ("date",), value) for e in ("e_w", "e_l")]
        assert "event E_L merged into E_W" not in "".join(self._merge(loser)[0])
        assert "event E_L merged into E_W" in "".join(self._merge(winner, loser)[0])

    def test_winner_without_primary_name(self):
        """The complete name of the loser is kept as an alternate name."""
        changes, winner = self._merge((PERSONS[0], ("primary_name",), None))
        assert "added alternate name" in changes
        added = [n for n in winner["alternate_names"] if n.get("date")]
        assert [n["first_name"] for n in added] == ["Hans"]

    def test_loser_without_primary_name(self):
        """No empty name is added."""
        changes, winner = self._merge((PERSONS[1], ("primary_name",), None))
        assert "added alternate name" not in changes
        assert None not in winner["alternate_names"]

    def test_birth_index_of_null_reference(self):
        """A birth index that points to a null entry is not adopted."""
        _, winner = self._merge(
            (PERSONS[0], ("event_ref_list",), []),
            (PERSONS[0], ("birth_ref_index",), -1),
            (PERSONS[1], ("event_ref_list", 0), None),
        )
        assert winner["birth_ref_index"] == -1

    @pytest.mark.parametrize("field,kind", [("birth", 12), ("death", 13)])
    def test_index_of_winner_is_null(self, field, kind):
        """A null index is adopted from the loser like one that is not set."""
        name = f"{field}_ref_index"
        results = [
            self._merge(
                (("event", "e_l"), ("type", "value"), kind),
                (PERSONS[0], ("event_ref_list",), []),
                (PERSONS[0], ("birth_ref_index",), -1),
                (PERSONS[1], ("birth_ref_index",), -1),
                (PERSONS[1], (name,), 0),
                (PERSONS[0], (name,), value),
            )
            for value in (None, -1)
        ]
        assert f"adopted {name}" in results[0][0]
        assert results[0][1][name] == 0
        assert results[0][0] == results[1][0]

    @pytest.mark.parametrize("names", [None, [None]])
    def test_split_without_backup(self, names, tmp_path):
        """Without a backup, null alternate names count as none."""
        conn = _connect(_replace(TREE, PERSONS[0], ("alternate_names",), names))
        messages = split_person(conn, "H_W", str(tmp_path / "none.json"))
        assert messages[-1] == "No alternate names found — nothing to split."

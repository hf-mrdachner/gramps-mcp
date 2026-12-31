"""
Invariants of merge_persons and split_person on random synthetic trees.

Nothing here knows how events are deduplicated; the tests only check that no
information disappears, that nothing refers to a deleted event and that the
reference table matches the stored objects (issue #85).
"""

import json
import random
import sqlite3
from typing import Dict, Iterator, List, Set, Tuple

import pytest
from gramps_schema import column_mismatches

from gramps_mcp.merge.operations import merge_persons, split_person

from .conftest_sqlite import _SCHEMA
from .test_merge_shared_references import _attribute, _media_ref
from .test_merge_tools import _eref, _event, _insert_event, _insert_person, _person

TABLES = ("person", "family", "event", "note")
PLAIN_LISTS = {"citation_list": "Citation", "note_list": "Note", "tag_list": "Tag"}
REF_CLASSES = {"EventRef": "Event", "MediaRef": "Media"}
Store = Dict[str, Dict[str, dict]]


def _some(rng: random.Random, prefix: str) -> list:
    """Return a random, possibly null list of handles."""
    if rng.random() < 0.1:
        return None
    return rng.sample([f"{prefix}{i}" for i in range(4)], rng.choice([0, 0, 1, 2]))


def _details(rng: random.Random, nested: bool = True) -> dict:
    """Return random notes, citations, privacy and attributes."""
    details = {
        "note_list": _some(rng, "n"),
        "citation_list": _some(rng, "c"),
        "private": rng.random() < 0.2,
    }
    if nested:
        details["attribute_list"] = [
            _attribute(rng.choice("12"), **_details(rng, False))
            for _ in range(rng.choice([0, 0, 1, 2]))
        ]
    return details


def _random_event(rng: random.Random, handle: str) -> dict:
    """Return an event that often equals another one in type, date and place."""
    event = _event(handle, handle.upper(), rng.choice([12, 13]), 1850, "p1")
    event["date"]["modifier"] = rng.choice([0, 0, 0, 0, 0, 1])
    event["description"] = rng.choice(["", "", "", "Home", "Clinic"])
    event["tag_list"] = _some(rng, "t")
    event["media_list"] = [
        _media_ref(rng.choice([None, [1, 2, 3, 4], [5, 6, 7, 8]]), **_details(rng))
        for _ in range(rng.choice([0, 0, 1, 2]))
    ]
    return {**event, **_details(rng)}


def _random_refs(rng: random.Random, handles: list, most: int) -> list:
    """Return random references, sometimes several to one event."""
    return [
        {**_eref(rng.choice(handles), rng.choice([1, 1, 1, 7, -1])), **_details(rng)}
        for _ in range(rng.randint(0, most))
    ]


def _walk(value: object) -> Iterator[dict]:
    """Yield every object nested in a JSON value, including itself."""
    if isinstance(value, dict):
        yield value
        value = list(value.values())
    if isinstance(value, list):
        for item in value:
            yield from _walk(item)


def _expected_rows(store: Store) -> Set[Tuple[str, str, str, str]]:
    """Return the reference rows Gramps would write for all objects."""
    rows = set()
    for table, objects in store.items():
        for handle, obj in objects.items():
            found = set()
            for part in _walk(obj):
                for field, cls in PLAIN_LISTS.items():
                    found |= {(h, cls) for h in part.get(field) or []}
                if part.get("_class") in REF_CLASSES:
                    found.add((part["ref"], REF_CLASSES[part["_class"]]))
            for field, cls in (
                ("place", "Place"),
                ("father_handle", "Person"),
                ("mother_handle", "Person"),
            ):
                if obj.get(field):
                    found.add((obj[field], cls))
            found |= {(h, "Family") for h in obj.get("family_list") or []}
            for tag in (obj.get("text") or {}).get("tags", []):
                found.add((tag["value"].rsplit("/", 1)[1], "Event"))
            rows |= {(handle, table.capitalize(), *target) for target in found}
    return rows


def _read(conn: sqlite3.Connection) -> Store:
    """Return all objects, checking the reference table on the way."""
    store = {
        table: {
            row["handle"]: json.loads(row["json_data"])
            for row in conn.execute(f"SELECT handle, json_data FROM {table}")
        }
        for table in TABLES
    }
    rows = [tuple(row) for row in conn.execute("SELECT * FROM reference")]
    assert len(rows) == len(set(rows))
    assert set(rows) == _expected_rows(store)
    for source, _, target, ref_class in rows:
        assert ref_class != "Event" or target in store["event"], (source, target)
    return store


def _event_rows(conn: sqlite3.Connection) -> Dict[str, tuple]:
    """Return the complete rows of the event table."""
    return {row["handle"]: tuple(row) for row in conn.execute("SELECT * FROM event")}


def _random_tree(rng: random.Random) -> sqlite3.Connection:
    """Create a small tree in which h_w and h_l share much."""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(_SCHEMA)
    store: Store = {table: {} for table in TABLES}
    handles = [f"e{i}" for i in range(rng.randint(1, 7))]
    for handle in handles:
        event = _random_event(rng, handle)
        store["event"][handle] = event
        _insert_event(conn, event)
        conn.execute(
            "UPDATE event SET private=? WHERE handle=?", (event["private"], handle)
        )
    families: Dict[str, list] = {"h_w": [], "h_l": [], "h_x": []}
    for i in range(rng.randint(0, 3)):
        father, mother = rng.sample(list(families), 2)
        family = {
            "_class": "Family",
            "handle": f"f{i}",
            "gramps_id": f"F{i}",
            "father_handle": father,
            "mother_handle": mother,
            "event_ref_list": _random_refs(rng, handles, 3),
            "change": 0,
            "private": False,
        }
        store["family"][f"f{i}"] = family
        families[father].append(f"f{i}")
        families[mother].append(f"f{i}")
        conn.execute(
            "INSERT INTO family (handle, gramps_id, json_data, father_handle, "
            "mother_handle, change, private) VALUES (?, ?, ?, ?, ?, 0, 0)",
            (f"f{i}", f"F{i}", json.dumps(family), father, mother),
        )
    for handle, own in families.items():
        refs = _random_refs(rng, handles, 2 if handle == "h_x" else 4)
        person = _person(handle, handle.upper(), "Hans", "Mueller", 1, refs)
        person["family_list"] = own
        for index in ("birth_ref_index", "death_ref_index"):
            person[index] = rng.randint(-1, len(refs) - 1)
        store["person"][handle] = person
        _insert_person(conn, "Hans", "Mueller", 1, person)
    if rng.random() < 0.3:
        link = f"gramps://Event/handle/{rng.choice(handles)}"
        note = {"handle": "n0", "text": {"string": "x", "tags": [{"value": link}]}}
        store["note"]["n0"] = note
        conn.execute(
            "INSERT INTO note (handle, gramps_id, json_data) VALUES ('n0', 'N0', ?)",
            (json.dumps(note),),
        )
    conn.executemany(
        "INSERT INTO reference VALUES (?, ?, ?, ?)", sorted(_expected_rows(store))
    )
    conn.commit()
    return conn


def _facts(obj: dict) -> Set[tuple]:
    """Return everything an event or reference says, as comparable facts."""
    facts = {
        (field, handle) for field in PLAIN_LISTS for handle in obj.get(field) or []
    }
    if obj.get("private"):
        facts.add(("private",))
    if obj.get("description"):
        facts.add(("description", obj["description"]))
    if obj["_class"] == "Event":
        date = json.dumps(obj["date"], sort_keys=True)
        facts.add(("identity", obj["type"]["value"], date, obj["place"]))
    for entry in obj.get("attribute_list") or []:
        key = ("attribute", entry["value"])
        facts |= {key} | {key + fact for fact in _facts(entry)}
    for entry in obj.get("media_list") or []:
        key = ("media", entry["ref"])
        facts |= {key} | {key + fact for fact in _facts(entry)}
        if entry["rect"]:
            facts.add(key + ("rect", *entry["rect"]))
    return facts


def _check_nothing_lost(before: Store, after: Store, changes: List[str]) -> None:
    """Check the events, all event references and the reported changes."""
    merged = after["person"]["h_w"]["event_ref_list"]
    text = "\n".join(changes)
    for handle, event in before["event"].items():
        if handle in after["event"]:
            if after["event"][handle] != event:
                assert _facts(event) <= _facts(after["event"][handle])
                assert f"into {event['gramps_id']}: " in text
            continue
        assert f"event {event['gramps_id']} merged into " in text
        assert any(
            _facts(event) <= _facts(after["event"][ref["ref"]]) for ref in merged
        )
    for owner in ("h_w", "h_l"):
        for ref in before["person"][owner]["event_ref_list"]:
            event = _facts(before["event"][ref["ref"]])
            assert any(
                event <= _facts(after["event"][new["ref"]])
                and _facts(ref) <= _facts(new)
                and ref["role"]["value"] in (-1, new["role"]["value"])
                for new in merged
            )
    for handle, family in before["family"].items():
        new_refs = after["family"][handle]["event_ref_list"]
        if new_refs != family["event_ref_list"]:
            assert f"family {family['gramps_id']}: " in text
        for ref in family["event_ref_list"]:
            assert any(
                _facts(ref) <= _facts(new)
                and _facts(before["event"][ref["ref"]])
                <= _facts(after["event"][new["ref"]])
                for new in new_refs
            )


@pytest.mark.parametrize("seed", range(300))
def test_merge_and_split(seed, tmp_path):
    """Merge loses nothing silently, and split restores loser and events."""
    conn = _random_tree(random.Random(seed))
    backup = str(tmp_path / "merge_backups.json")
    before, event_rows = _read(conn), _event_rows(conn)
    dump = list(conn.iterdump())

    preview = merge_persons(conn, "h_w", "h_l", dry_run=True)
    assert list(conn.iterdump()) == dump
    changes = merge_persons(conn, "h_w", "h_l", dry_run=False, backup_file=backup)
    assert changes == preview
    after = _read(conn)
    for table in ("person", "family", "event"):
        assert column_mismatches(conn, table) == []

    assert after["person"]["h_x"] == before["person"]["h_x"]
    assert after["note"] == before["note"]
    _check_nothing_lost(before, after, changes)
    old, new = before["person"]["h_w"], after["person"]["h_w"]
    for index in ("birth_ref_index", "death_ref_index"):
        assert -1 <= new[index] < max(len(new["event_ref_list"]), 1)
        if old[index] != -1:
            handles = [p["event_ref_list"][p[index]]["ref"] for p in (old, new)]
            assert handles[0] == handles[1]

    merged_rows = _event_rows(conn)
    split_person(conn, "H_W", backup)

    restored = _read(conn)
    assert column_mismatches(conn, "person") == []
    assert restored["person"]["h_l"] == before["person"]["h_l"]
    assert restored["person"]["h_w"] == after["person"]["h_w"]
    deleted = {h: row for h, row in event_rows.items() if h not in merged_rows}
    assert _event_rows(conn) == {**merged_rows, **deleted}


@pytest.mark.parametrize("seed", range(100))
def test_repeated_merge_and_split(seed, tmp_path):
    """Each split restores the state before the last merge, with all edits."""
    rng = random.Random(seed)
    conn = _random_tree(rng)
    backup = str(tmp_path / "merge_backups.json")
    for number in range(3):
        for table, objects in _read(conn).items():
            for handle, obj in objects.items():
                if table in ("person", "event") and rng.random() < 0.5:
                    note = f"edit{number}"
                    obj["note_list"] = [*(obj.get("note_list") or []), note]
                    conn.execute(
                        f"UPDATE {table} SET json_data=? WHERE handle=?",
                        (json.dumps(obj), handle),
                    )
                    conn.execute(
                        "INSERT INTO reference VALUES (?, ?, ?, 'Note')",
                        (handle, table.capitalize(), note),
                    )
        conn.commit()
        before, event_rows = _read(conn), _event_rows(conn)
        merge_persons(conn, "h_w", "h_l", dry_run=False, backup_file=backup)
        merged_rows = _event_rows(conn)

        split_person(conn, "H_W", backup)

        assert _read(conn)["person"]["h_l"] == before["person"]["h_l"]
        deleted = {h: row for h, row in event_rows.items() if h not in merged_rows}
        assert _event_rows(conn) == {**merged_rows, **deleted}


def test_the_trees_cover_both_outcomes(tmp_path):
    """Make sure the seeds above delete events as well as keep them."""
    texts = [
        "\n".join(
            merge_persons(_random_tree(random.Random(seed)), "h_w", "h_l", dry_run=True)
        )
        for seed in range(300)
    ]
    for part in ("merged into", "different", "still used by", "family F"):
        assert sum(part in text for text in texts) >= 10, part

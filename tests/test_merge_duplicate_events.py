"""
Tests for merging persons that have the same event as two records (issue #85).

The winner's event takes over everything the loser's event holds. If that is
not possible, both events are kept. No reference to a deleted event may remain.
"""

import json
import sqlite3
from typing import Dict, List, Optional

import pytest

from gramps_mcp.merge.operations import merge_persons

from .conftest_sqlite import _SCHEMA
from .test_merge_shared_references import _attribute, _media_ref, _role
from .test_merge_tools import _eref, _event, _insert_event, _insert_person, _person

BIRTH = 12
UNKNOWN, PRIMARY, WITNESS, FAMILY = -1, 1, 7, 8


def _load(conn: sqlite3.Connection, table: str, handle: str) -> Optional[dict]:
    """Return the JSON of an object, or None if it does not exist."""
    row = conn.execute(
        f"SELECT json_data FROM {table} WHERE handle=?", (handle,)
    ).fetchone()
    return None if row is None else json.loads(row["json_data"])


def _rows(conn: sqlite3.Connection, handle: str) -> list:
    """Return the outgoing reference rows of an object, sorted."""
    rows = conn.execute(
        "SELECT obj_class, ref_class, ref_handle FROM reference WHERE obj_handle=?",
        (handle,),
    )
    return sorted(tuple(row) for row in rows)


def _add_person(conn: sqlite3.Connection, handle: str, refs: list, **fields) -> None:
    """Store a person with event references."""
    person = _person(handle, f"I_{handle[2:].upper()}", "Hans", "Mueller", 1, refs)
    _insert_person(conn, "Hans", "Mueller", 1, {**person, **fields})
    conn.executemany(
        "INSERT INTO reference VALUES (?, 'Person', ?, 'Event')",
        [(handle, ref["ref"]) for ref in refs],
    )


def _add_family(conn: sqlite3.Connection, refs: list, **fields) -> None:
    """Store a family with event references."""
    family = {"_class": "Family", "handle": "h_f", "gramps_id": "F1"}
    family = {**family, "event_ref_list": refs, **fields}
    conn.execute(
        "INSERT INTO family (handle, gramps_id, json_data) VALUES ('h_f', 'F1', ?)",
        (json.dumps(family),),
    )
    conn.executemany(
        "INSERT INTO reference VALUES ('h_f', 'Family', ?, 'Event')",
        [(ref["ref"],) for ref in refs],
    )


def _make_db(
    events: Dict[str, dict],
    winner: Optional[list] = None,
    loser: Optional[list] = None,
    winner_fields: Optional[dict] = None,
    loser_fields: Optional[dict] = None,
) -> sqlite3.Connection:
    """
    Create a database with h_w, h_l and births in 1850.

    Args:
        events: Handle of each event and the fields that differ from the default.
        winner: Event references of h_w, by default one to e1.
        loser: Event references of h_l, by default one to e2.
        winner_fields: Further fields of h_w.
        loser_fields: Further fields of h_l.

    Returns:
        Open in-memory connection.
    """
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(_SCHEMA)
    for handle, fields in events.items():
        event = {**_event(handle, handle.upper(), BIRTH, 1850, "p1"), **fields}
        _insert_event(conn, event)
        conn.execute(
            "INSERT INTO reference VALUES (?, 'Event', 'p1', 'Place')", (handle,)
        )
    winner = [_eref("e1")] if winner is None else winner
    loser = [_eref("e2")] if loser is None else loser
    _add_person(conn, "h_w", winner, **(winner_fields or {}))
    _add_person(conn, "h_l", loser, **(loser_fields or {}))
    conn.commit()
    return conn


def _merge(conn: sqlite3.Connection, backup: Optional[str] = None) -> List[str]:
    """Merge h_l into h_w; the dry run must report the same and write nothing."""
    before = list(conn.iterdump())
    preview = merge_persons(conn, "h_w", "h_l", dry_run=True)
    assert list(conn.iterdump()) == before
    changes = merge_persons(conn, "h_w", "h_l", dry_run=False, backup_file=backup)
    assert changes == preview
    return changes


def _refs(conn: sqlite3.Connection, table: str = "person", handle: str = "h_w") -> list:
    """Return the event_ref_list of an object."""
    return _load(conn, table, handle)["event_ref_list"]


class TestEventDetails:
    """The winner's event takes over the details of the deleted one."""

    def test_everything_is_combined(self):
        """Lists are combined without duplicates; every change is reported."""
        region = _media_ref([1, 2, 3, 4], ref="m1", note_list=["n4"])
        conn = _make_db(
            {
                "e1": {
                    "citation_list": ["c1"],
                    "note_list": ["n1"],
                    "tag_list": ["t1"],
                    "media_list": [_media_ref(ref="m1", note_list=["n1"])],
                    "attribute_list": [_attribute("30", note_list=["n1"])],
                },
                "e2": {
                    "description": "Home birth",
                    "citation_list": ["c1", "c2"],
                    "note_list": ["n1", "n2"],
                    "tag_list": ["t1", "t2"],
                    "media_list": [region, _media_ref(ref="m2")],
                    "attribute_list": [
                        _attribute("30", note_list=["n3"]),
                        _attribute("31"),
                    ],
                    "private": True,
                },
            }
        )
        changes = _merge(conn)

        event = _load(conn, "event", "e1")
        assert event["description"] == "Home birth"
        assert event["citation_list"] == ["c1", "c2"]
        assert event["note_list"] == ["n1", "n2"]
        assert event["tag_list"] == ["t1", "t2"]
        # The whole image and a region of it are one reference, see details.py
        assert event["media_list"] == [
            _media_ref([1, 2, 3, 4], ref="m1", note_list=["n1", "n4"]),
            _media_ref(ref="m2"),
        ]
        assert event["attribute_list"] == [
            _attribute("30", note_list=["n1", "n3"]),
            _attribute("31"),
        ]
        assert event["private"] is True
        assert event["change"] > 0
        assert _load(conn, "event", "e2") is None
        assert _refs(conn) == [_eref("e1")]
        assert changes == [
            "dedupliziert 1 Event(s): ?",
            "event E2 merged into E1: description taken over; +1 citation_list; "
            "+1 note_list; +1 attribute_list; attribute_list: +1 note_list; "
            "now private; +1 tag_list; +1 media_list; "
            "media_list m1: +1 note_list; rect taken over",
        ]

    def test_columns_and_reference_rows(self):
        """The event's columns and outgoing rows match its new JSON."""
        nested = _attribute("1", citation_list=["c3"])
        media = _media_ref(ref="m1", note_list=["n2"], attribute_list=[nested])
        conn = _make_db(
            {
                "e1": {},
                "e2": {
                    "description": "x",
                    "private": True,
                    "tag_list": ["t1"],
                    "media_list": [media],
                    "attribute_list": [_attribute("2", note_list=["n3"])],
                },
            }
        )
        _merge(conn)

        row = conn.execute("SELECT * FROM event").fetchone()
        assert (row["description"], row["private"], row["place"]) == ("x", 1, "p1")
        assert row["change"] == json.loads(row["json_data"])["change"] > 0
        assert _rows(conn, "e1") == [
            ("Event", "Citation", "c3"),
            ("Event", "Media", "m1"),
            ("Event", "Note", "n2"),
            ("Event", "Note", "n3"),
            ("Event", "Place", "p1"),
            ("Event", "Tag", "t1"),
        ]
        assert _rows(conn, "e2") == []

    def test_equal_event_is_not_rewritten(self):
        """The winner's event stays as it is if there is nothing to add."""
        conn = _make_db({"e1": {"description": "x"}, "e2": {}})
        before = _load(conn, "event", "e1")
        assert _merge(conn)[1:] == ["event E2 merged into E1"]
        assert _load(conn, "event", "e1") == before

    def test_null_and_missing_fields(self):
        """Null or missing fields count as empty on both sides."""
        nulls = dict.fromkeys(
            "citation_list note_list media_list attribute_list tag_list "
            "description private".split()
        )
        filled = {
            "note_list": ["n1"],
            "media_list": [_media_ref()],
            "tag_list": ["t1"],
            "description": "x",
        }
        conn = _make_db({"e1": nulls, "e2": filled})
        _merge(conn)
        event = _load(conn, "event", "e1")
        assert {key: event[key] for key in filled} == filled

        conn = _make_db({"e1": filled, "e2": nulls})
        assert _merge(conn)[1:] == ["event E2 merged into E1"]

    def test_public_loser_event_is_reported(self):
        """As for references, private wins, but not silently."""
        conn = _make_db({"e1": {"private": True}, "e2": {}})
        assert "stays private, the other was public" in _merge(conn)[1]

    def test_unknown_field_is_taken_over(self):
        """A field this version does not know is not lost."""
        conn = _make_db({"e1": {}, "e2": {"future": "x"}})
        _merge(conn)
        assert _load(conn, "event", "e1")["future"] == "x"


def _date(**fields) -> dict:
    """Return a date in 1850 with the given fields replaced."""
    return {"date": {"_class": "Date", "dateval": [0, 0, 1850, False], **fields}}


CONFLICTS = {
    "description": ({"description": "Home"}, {"description": "Clinic"}),
    "modifier": (_date(), _date(modifier=2)),
    "quality": (_date(quality=1), _date()),
    "calendar": (_date(), _date(calendar=1)),
    "range": (
        _date(modifier=4, dateval=[0, 0, 1850, False, 0, 0, 1851, False]),
        _date(modifier=4, dateval=[0, 0, 1850, False, 0, 0, 1860, False]),
    ),
    "date_text": (_date(text="about 1850"), _date(text="1850?")),
    "custom_type": (
        {"type": {"_class": "EventType", "value": 0, "string": "Duel"}},
        {"type": {"_class": "EventType", "value": 0, "string": "Voyage"}},
    ),
    "unknown_field": ({"future": "x"}, {"future": "y"}),
}


class TestConflicts:
    """Events that contradict each other are both kept."""

    @pytest.mark.parametrize("fields", CONFLICTS.values(), ids=CONFLICTS)
    def test_both_events_kept(self, fields):
        """Neither event changes, and the dry run names the difference."""
        conn = _make_db({"e1": fields[0], "e2": {**fields[1], "note_list": ["n1"]}})
        before = [_load(conn, "event", h) for h in ("e1", "e2")]
        changes = _merge(conn)

        assert [_load(conn, "event", h) for h in ("e1", "e2")] == before
        assert _refs(conn) == [_eref("e1"), _eref("e2")]
        assert changes[0].startswith("event E2 kept next to E1: different ")
        assert changes[1:] == ["+1 event_ref_list"]

    def test_date_text_is_taken_over(self):
        """A date text is no conflict if the other date has none."""
        conn = _make_db({"e1": _date(), "e2": _date(text="1850")})
        _merge(conn)
        assert _load(conn, "event", "e1")["date"]["text"] == "1850"

    def test_different_role(self):
        """A birth someone witnessed is not the birth of that person."""
        conn = _make_db({"e1": {}, "e2": {}}, winner=[_eref("e1", WITNESS)])
        changes = _merge(conn)
        assert changes[0] == "event E2 kept next to E1: different role"
        assert _refs(conn) == [_eref("e1", WITNESS), _eref("e2")]

    def test_second_event_without_conflict(self):
        """The event with the same description is preferred to an empty one."""
        conn = _make_db(
            {
                "e1": {"description": "Smith"},
                "e2": {"description": "Baker", "note_list": ["n1"]},
                "e3": {},
                "e4": {"description": "Baker"},
            },
            winner=[_eref("e1"), _eref("e3"), _eref("e4")],
        )
        _merge(conn)
        assert _load(conn, "event", "e2") is None
        assert _load(conn, "event", "e3")["description"] == ""
        assert _load(conn, "event", "e4")["note_list"] == ["n1"]

    def test_two_events_of_the_loser(self):
        """The second one is compared with the result of the first."""
        conn = _make_db(
            {"e1": {}, "e2": {"description": "a"}, "e3": {"description": "b"}},
            loser=[_eref("e2"), _eref("e3")],
        )
        _merge(conn)
        assert _load(conn, "event", "e1")["description"] == "a"
        assert _refs(conn) == [_eref("e1"), _eref("e3")]


class TestReferenceDetails:
    """The loser's reference to the deleted event is merged, too."""

    def test_details_are_combined(self):
        """Notes, citations, attributes and privacy follow details.py."""
        ref = {
            **_eref("e2"),
            "note_list": ["n1"],
            "citation_list": ["c1"],
            "attribute_list": [_attribute("30")],
            "private": True,
        }
        conn = _make_db({"e1": {}, "e2": {}}, loser=[ref])
        changes = _merge(conn)
        assert _refs(conn) == [{**ref, "ref": "e1"}]
        assert changes[-1] == (
            "event_ref_list e1: +1 citation_list; +1 note_list; "
            "+1 attribute_list; now private"
        )

    def test_unknown_role_is_filled(self):
        """A known role replaces an unknown one."""
        conn = _make_db({"e1": {}, "e2": {}}, winner=[_eref("e1", UNKNOWN)])
        _merge(conn)
        assert _refs(conn)[0]["role"] == _role(PRIMARY)

    def test_further_role_of_the_loser(self):
        """A second reference with another role is kept on the merged event."""
        conn = _make_db({"e1": {}, "e2": {}}, loser=[_eref("e2"), _eref("e2", WITNESS)])
        _merge(conn)
        assert _refs(conn) == [_eref("e1"), _eref("e1", WITNESS)]

    @pytest.mark.parametrize("index", ["birth_ref_index", "death_ref_index"])
    def test_index_is_adopted(self, index):
        """The loser's index follows its reference to the winner's event."""
        conn = _make_db(
            {"e0": _date(dateval=[0, 0, 1900, False]), "e1": {}, "e2": {}},
            winner=[_eref("e0"), _eref("e1")],
            loser_fields={index: 0},
        )
        _merge(conn)
        assert _load(conn, "person", "h_w")[index] == 1


class TestOtherReferences:
    """An event something else refers to does not disappear."""

    @pytest.mark.parametrize("order", [["e1", "e2"], ["e2", "e1"]])
    def test_winner_has_two_equal_events(self, order):
        """An event both persons reference is kept, and so is the index."""
        conn = _make_db(
            {"e1": {}, "e2": {}},
            winner=[_eref(h) for h in order],
            winner_fields={"birth_ref_index": 1, "death_ref_index": 1},
        )
        assert _merge(conn) == []
        assert _load(conn, "event", "e2") is not None
        assert [r["ref"] for r in _refs(conn)] == order
        assert _load(conn, "person", "h_w")["birth_ref_index"] == 1

    def test_other_person(self):
        """An event of a third person is kept; that person does not change."""
        conn = _make_db({"e1": {}, "e2": {"note_list": ["n1"]}})
        _add_person(conn, "h_x", [_eref("e2", WITNESS)])
        conn.commit()
        before = _load(conn, "person", "h_x")
        changes = _merge(conn)

        assert changes[0] == "event E2 kept next to E1: still used by Person I_X"
        assert _load(conn, "event", "e2")["note_list"] == ["n1"]
        assert _load(conn, "event", "e1")["note_list"] == []
        assert _load(conn, "person", "h_x") == before
        assert ("Person", "Event", "e2") in _rows(conn, "h_x")
        assert [r["ref"] for r in _refs(conn)] == ["e1", "e2"]

    def test_link_in_a_note(self):
        """A note may link to an event."""
        conn = _make_db({"e1": {}, "e2": {}})
        tag = {"name": {"value": 8}, "value": "gramps://Event/handle/e2"}
        note = {"handle": "n1", "text": {"string": "x", "tags": [tag]}}
        conn.execute(
            "INSERT INTO note (handle, gramps_id, json_data) VALUES ('n1', 'N1', ?)",
            (json.dumps(note),),
        )
        conn.commit()
        assert _merge(conn)[0] == "event E2 kept next to E1: still used by Note N1"
        assert _load(conn, "event", "e2") is not None

    def test_row_of_another_class(self):
        """Classes this version does not know are found by their rows."""
        conn = _make_db({"e1": {}, "e2": {}})
        conn.execute("INSERT INTO reference VALUES ('d1', 'DNATest', 'e2', 'Event')")
        conn.commit()
        assert _merge(conn)[0] == "event E2 kept next to E1: still used by DNATest d1"
        assert _load(conn, "event", "e2") is not None

    def test_family_follows_to_the_winner_event(self):
        """The family's reference keeps its details and gets correct rows."""
        ref = {**_eref("e2", FAMILY), "note_list": ["n1"]}
        conn = _make_db({"e1": {}, "e2": {}})
        _add_family(conn, [ref])
        conn.commit()
        changes = _merge(conn)
        assert _refs(conn, "family", "h_f") == [{**ref, "ref": "e1"}]
        assert _rows(conn, "h_f") == [
            ("Family", "Event", "e1"),
            ("Family", "Note", "n1"),
        ]
        assert "family F1: event E2 replaced by E1" in changes

    def test_family_with_both_events(self):
        """The details of both references are combined; other roles stay."""
        conn = _make_db({"e1": {}, "e2": {}})
        _add_family(
            conn,
            [
                {**_eref("e1", FAMILY), "note_list": ["n1"]},
                {**_eref("e2", FAMILY), "note_list": ["n2"]},
                _eref("e2", WITNESS),
            ],
        )
        conn.commit()
        changes = _merge(conn)
        assert _refs(conn, "family", "h_f") == [
            {**_eref("e1", FAMILY), "note_list": ["n1", "n2"]},
            _eref("e1", WITNESS),
        ]
        assert _rows(conn, "h_f") == [
            ("Family", "Event", "e1"),
            ("Family", "Note", "n1"),
            ("Family", "Note", "n2"),
        ]
        assert any(c.startswith("family F1: ") and "+1 note_list" in c for c in changes)

"""
Tests for merge_places: whatever refers to the loser must refer to the winner.

The tool used to redirect only events and enclosed places. LDS ordinances and
links in notes pointed to the deleted place, and all data of the loser was lost
without saying so.
"""

# ruff: noqa: F811 - pytest passes the imported fixtures as arguments
import json
from typing import Any

import pytest
from gramps_schema import column_mismatches

from gramps_mcp._gramps_objects import complete_object
from gramps_mcp._gramps_references import REFERENCES_BY_TABLE
from gramps_mcp.client import GrampsWebAPIClient
from gramps_mcp.tools.search_details import merge_places_tool

from .test_merge_backlinks import _link
from .test_merge_event_records import (  # noqa: F401 - fixtures
    _add_person,
    _load,
    _store,
    conn,
    db_path,
    other,
)
from .test_merge_family_records import _add_family, _lds
from .test_merge_shared_references import _attribute, _media_ref
from .test_merge_tools import _eref, _event

IDS = {"winner_id": "P1", "loser_id": "P2"}
MERGE = {**IDS, "dry_run": False}


def _name(value: str, lang: str = "", year: int = 0) -> dict:
    """Return a complete PlaceName, with a year if it is not 0."""
    date = {"dateval": [0, 0, year, False]} if year else None
    return complete_object("PlaceName", {"value": value, "lang": lang, "date": date})


def _ref(handle: str, year: int = 0) -> dict:
    """Return a complete PlaceRef, with a year if it is not 0."""
    date = {"dateval": [0, 0, year, False]} if year else None
    return complete_object("PlaceRef", {"ref": handle, "date": date})


def _add_place(conn, number: int, name: Any = "Town", **fields) -> None:
    """Store the place p<number>; "Town" stands for "Town <number>"."""
    name = f"Town {number}" if name == "Town" else name
    text = name if isinstance(name, str) else ""
    place = {"title": text, "name": name, "place_type": "Town", **fields}
    # Reason: null values and lists given by a test are stored as they are.
    raw = {k: v for k, v in place.items() if not isinstance(v, str)}
    place = {**complete_object("Place", place, strict=False), **raw}
    ids = {"handle": f"p{number}", "gramps_id": f"P{number}", "change": 0}
    _store(conn, "place", {**place, **ids})


def _add_note(conn, tags: list) -> None:
    """Store the note n1 with the given text tags."""
    note = {"_class": "Note", "handle": "n1", "gramps_id": "N1", "format": 0}
    note.update(change=0, private=False, tag_list=[])
    _store(conn, "note", {**note, "text": {"string": "see", "tags": tags}})


async def _refused(conn, message: str, dry_runs=(True, False), **ids) -> str:
    """Check that a merge is refused with a message and changes nothing."""
    before = list(conn.iterdump())
    text = ""
    for dry_run in dry_runs:
        text = (await merge_places_tool({**IDS, **ids, "dry_run": dry_run}))[0].text
        assert text.startswith("Error: ") and message in text, text
        assert list(conn.iterdump()) == before
        assert not conn.in_transaction
    return text


async def _merge(conn) -> str:
    """Merge p2 into p1, check what must hold after every merge."""
    before = list(conn.iterdump())
    preview = (await merge_places_tool(IDS))[0].text
    assert list(conn.iterdump()) == before
    text = (await merge_places_tool(MERGE))[0].text
    assert preview.startswith("[DRY RUN] merge_places: "), preview
    # Only the last line differs
    assert preview.splitlines()[:-1] == ("[DRY RUN] " + text).splitlines()[:-1]
    assert text.endswith("Fertig. P2 gelöscht.")
    assert not conn.in_transaction

    assert conn.execute("SELECT 1 FROM place WHERE handle='p2'").fetchone() is None
    rows = [tuple(row) for row in conn.execute("SELECT * FROM reference")]
    assert len(rows) == len(set(rows))
    assert not any("p2" in row for row in rows)
    for table, (obj_class, references) in REFERENCES_BY_TABLE.items():
        assert column_mismatches(conn, table) == []
        for row in conn.execute(f"SELECT handle, json_data, change FROM {table}"):
            assert '"p2"' not in row["json_data"]
            assert 'Place/handle/p2"' not in row["json_data"]
            if row["change"] > 0:
                own = [r for r in rows if r[0] == row["handle"]]
                expected = references(json.loads(row["json_data"]))
                assert {(r[3], r[2]) for r in own} == expected
                assert {r[1] for r in own} <= {obj_class}
    return text


class TestReferences:
    """Whatever refers to the loser refers to the winner afterwards."""

    async def test_everything_follows(self, conn):
        """Events, enclosed places, LDS ordinances and links are corrected."""
        _add_place(conn, 1)
        _add_place(conn, 2)
        _add_place(conn, 3, placeref_list=[_ref("p9"), _ref("p2", 1900)])
        _store(conn, "event", _event("e1", "E1", 12, 1850, "p2"))
        ordinance = _lds("f9", place="p2", note_list=["n9"])
        _add_person(conn, [_eref("e1")], lds_ord_list=[_lds(place="p9"), ordinance])
        _add_family(conn, 1, lds_ord_list=[None, _lds(place="p2")])
        tags = [_link("p2", "Place"), _link("p2x", "Place"), None]
        _add_note(conn, tags)
        text = await _merge(conn)

        refs = _load(conn, "place", "p3")["placeref_list"]
        assert refs == [_ref("p9"), _ref("p1", 1900)]
        assert _load(conn, "event", "e1")["place"] == "p1"
        person = _load(conn, "person", "h_x")
        assert person["lds_ord_list"] == [
            _lds(place="p9"),
            {**ordinance, "place": "p1"},
        ]
        assert _load(conn, "family", "f1")["lds_ord_list"] == [None, _lds(place="p1")]
        tags = _load(conn, "note", "n1")["text"]["tags"]
        assert tags == [_link("p1", "Place"), _link("p2x", "Place"), None]
        assert (
            "1 Events, 1 untergeordnete Orte, 1 Personen, 1 Familien, "
            "1 Notizen betroffen" in text
        )
        for line in (
            "* Event: Birth 1850 (E1)",
            "* Ort: Town 3 (P3)",
            "* Person: Hans Meyer (H_X): lds_ord_list",
            "* Familie (F1): lds_ord_list",
            "* Link in note N1",
        ):
            assert line in text.splitlines()

    @pytest.mark.parametrize(
        "refs,expected",
        [
            ([_ref("p2"), _ref("p3"), _ref("p1")], [_ref("p1"), _ref("p3")]),
            ([_ref("p1"), _ref("p2")], [_ref("p1")]),
            ([_ref("p1"), _ref("p2", 1900)], [_ref("p1"), _ref("p1", 1900)]),
            (["p2", None], [_ref("p1"), None]),
        ],
    )
    async def test_place_in_both(self, conn, refs, expected):
        """A place that lies in both lies in the winner once per date."""
        _add_place(conn, 1)
        _add_place(conn, 2)
        _add_place(conn, 4, placeref_list=refs)
        text = await _merge(conn)
        assert _load(conn, "place", "p4")["placeref_list"] == expected
        assert ("already lay in the winner" in text) == (len(expected) < len(refs))

    async def test_uninvolved_records_are_not_written(self, conn):
        """Only what refers to the loser changes."""
        _add_place(conn, 1, "A")
        _add_place(conn, 2, "A")
        _add_place(conn, 3, placeref_list=[_ref("p1")])
        _store(conn, "event", _event("e1", "E1", 12, 1850, "p1"))
        text = await _merge(conn)
        assert "\n0 Events, 0 untergeordnete Orte, 0 Personen" in text
        for table in ("place", "event"):
            changes = conn.execute(f"SELECT change FROM {table}").fetchall()
            assert {row[0] for row in changes} == {0}


class TestNames:
    """The names of the loser become alternate names."""

    @pytest.mark.parametrize(
        "own,own_alternates,name,alternates,added",
        [
            (
                "A",
                [],
                _name("B"),
                [_name("C", "de", 1900)],
                [_name("B"), _name("C", "de", 1900)],
            ),
            ("A", [_name("B")], _name("A"), [_name("B")], []),
            # A name without language and date is no more than the known one
            ("A", [_name("B", "de", 1900)], _name("B"), [], []),
            # The other way round, language and date would be lost
            (
                "A",
                [_name("B")],
                _name("B", "de"),
                [_name("A", year=1900)],
                [_name("B", "de"), _name("A", year=1900)],
            ),
            ("A", None, _name("B"), None, [_name("B")]),
            ("A", [None], _name("B"), [None, _name(""), _name("B")], [_name("B")]),
            # Forms stored by earlier versions
            ("A", ["B"], "A", ["B", "C"], [_name("C")]),
        ],
    )
    async def test_alternate_names(
        self, conn, own, own_alternates, name, alternates, added
    ):
        """Every name is there afterwards, once."""
        _add_place(conn, 1, own, alt_names=own_alternates)
        _add_place(conn, 2, name=name, title="", alt_names=alternates)
        text = await _merge(conn)
        place = _load(conn, "place", "p1")
        assert place["name"]["value"] == own
        assert (place["alt_names"] or []) == [*(own_alternates or []), *added]
        assert (f"+{len(added)} alt_names: '" in text) == bool(added)

    @pytest.mark.parametrize("own", [None, [], ["c1"]])
    async def test_other_data_of_a_name(self, conn, own):
        """Keys Gramps does not know there count, too, unless they are equal."""
        _add_place(conn, 1, {**_name("A"), "citation_list": own})
        cited = {**_name("A"), "citation_list": ["c1"], "note_list": []}
        _add_place(conn, 2, cited, title="")
        await _merge(conn)
        expected = [] if own else [cited]
        assert _load(conn, "place", "p1")["alt_names"] == expected

    async def test_missing_name(self, conn):
        """A place without a name gets that of the loser, not as an alternate."""
        _add_place(conn, 1, name=None, title="")
        _add_place(conn, 2, "B", title="B, Wrong County")
        text = await _merge(conn)
        place = _load(conn, "place", "p1")
        assert (place["name"], place["title"]) == (_name("B"), "B")
        assert place["alt_names"] == []
        assert "name taken over" in text
        assert "Different title: kept 'B', dropped 'B, Wrong County'" in text

    @pytest.mark.parametrize("own", ["", "A, County"])
    async def test_title(self, conn, own):
        """A title is never taken over, because it names enclosing places."""
        _add_place(conn, 1, "A", title=own)
        _add_place(conn, 2, "B", title="B, Wrong County")
        text = await _merge(conn)
        assert _load(conn, "place", "p1")["title"] == own
        assert f"Different title: kept '{own}', dropped 'B, Wrong County'" in text


class TestPlaceData:
    """Data of the loser is in the winner or reported as dropped."""

    async def test_everything_is_combined(self, conn):
        """Lists are united, and empty fields are taken over."""

        def url(path, **fields):
            return complete_object("Url", {"path": path, "type": "Web Home", **fields})

        def location(city):
            return complete_object("Location", {"city": city})

        media = _media_ref(ref="m1", note_list=["n3"], attribute_list=[_attribute("x")])
        _add_place(
            conn,
            1,
            place_type="Unknown",
            citation_list=["c1"],
            note_list=None,
            media_list=[_media_ref(ref="m1")],
            urls=[url("a"), "b"],
            alt_loc=[location("X")],
            tag_list=["t1"],
        )
        _add_place(
            conn,
            2,
            "Town 1",
            code="123",
            lat="51.3",
            long="9.5",
            private=True,
            citation_list=["c1", "c2"],
            note_list=["n1"],
            media_list=[media, _media_ref(ref="m2")],
            urls=[url("a", private=True), url("a", desc="d"), None],
            alt_loc=[{"city": "X"}, location("Y"), location("")],
            tag_list=["t2"],
        )
        text = await _merge(conn)
        place = _load(conn, "place", "p1")
        assert place["place_type"]["value"] == 15
        assert (place["code"], place["lat"], place["long"]) == ("123", "51.3", "9.5")
        assert place["private"] is True
        assert place["citation_list"] == ["c1", "c2"]
        assert place["note_list"] == ["n1"]
        assert place["media_list"] == [media, _media_ref(ref="m2")]
        assert place["urls"] == [url("a", private=True), "b", url("a", desc="d")]
        assert place["alt_loc"] == [location("X"), location("Y")]
        assert place["tag_list"] == ["t1", "t2"]
        assert place["alt_names"] == []
        assert "Different" not in text
        for part in (
            "code taken over",
            "place_type taken over",
            "coordinates taken over",
            "+1 alt_loc",
            "+1 urls",
            "urls: now private",
            "+1 citation_list",
            "+1 media_list",
        ):
            assert part in text

    async def test_conflicts_are_named(self, conn):
        """The winner keeps its own values, and those of the loser are listed."""
        _add_place(conn, 1, "A", code="1", place_type="City")
        _add_place(conn, 2, "A", code="2", place_type="Parish")
        text = await _merge(conn)
        place = _load(conn, "place", "p1")
        assert (place["code"], place["place_type"]["value"]) == ("1", 4)
        assert "Different code: kept '1', dropped '2'" in text
        assert "Different place_type: kept City, dropped Parish" in text

    @pytest.mark.parametrize(
        "own,new,expected,dropped",
        [
            (("", ""), ("1", "2"), ("1", "2"), ""),
            ((None, " "), ("1", "2"), ("1", "2"), ""),
            (("1", ""), ("1", "2"), ("1", "2"), ""),
            (("1", "2"), ("1", "2"), ("1", "2"), ""),
            (("1", "2"), ("", ""), ("1", "2"), ""),
            (("1", "2"), ("", None), ("1", "2"), ""),
            (
                ("3", ""),
                ("1", "2"),
                ("3", ""),
                "kept lat 3 long -, dropped lat 1 long 2",
            ),
            (
                ("3", ""),
                ("", "2"),
                ("3", ""),
                "kept lat 3 long -, dropped lat - long 2",
            ),
            (
                ("1", "4"),
                ("1", "2"),
                ("1", "4"),
                "kept lat 1 long 4, dropped lat 1 long 2",
            ),
        ],
    )
    async def test_coordinates(self, conn, own, new, expected, dropped):
        """Latitude and longitude always come from the same place."""
        _add_place(conn, 1, lat=own[0], long=own[1])
        _add_place(conn, 2, lat=new[0], long=new[1])
        text = await _merge(conn)
        place = _load(conn, "place", "p1")
        assert (place["lat"], place["long"]) == expected
        assert ("Different coordinates" in text) == bool(dropped)
        assert dropped in text


@pytest.mark.parametrize("year,shown", [(1850, True), (2000, False)])
async def test_living_persons_are_hidden(conn, monkeypatch, year, shown):
    """Neither name nor ID tells that a living person has to do with the place."""
    monkeypatch.setenv("GRAMPS_PRIVACY_MODE", "true")
    _add_place(conn, 1)
    _add_place(conn, 2)
    _store(conn, "event", _event("e1", "E1", 12, year, "p2"))
    fields = {"birth_ref_index": 0, "lds_ord_list": [_lds(place="p2")]}
    _add_person(conn, [_eref("e1")], **fields, family_list=["f1"])
    lds = [_lds(place="p2")]
    _add_family(conn, 1, father_handle="h_x", lds_ord_list=lds)
    text = await _merge(conn)
    for value in ("Hans", "H_X", "E1", "F1", "1850"):
        assert (value in text) == shown, text
    for line in ("Event", "Person", "Familie"):
        assert (f"* {line}: [Living]" in text) == (not shown)


async def test_null_values(conn):
    """Null lists, entries and objects of every record do not crash the merge."""
    lists = "alt_names alt_loc urls media_list citation_list note_list tag_list"
    fields = [*lists.split(), "placeref_list"]
    _add_place(conn, 1, **dict.fromkeys(fields), place_type=None, code=None)
    _add_place(conn, 2, name=None, title=None, **{name: [None] for name in fields})
    _add_place(conn, 3, placeref_list=[{"ref": "p2", "date": None}, None])
    _store(conn, "event", {**_event("e1", "E1", 12, 1850, "p2"), "date": None})
    _add_person(conn, [], lds_ord_list=[None, _lds(place="p2")])
    text = await _merge(conn)
    assert text.startswith("merge_places: ? (P2) → Town 1 (P1)")
    assert _load(conn, "place", "p3")["placeref_list"] == [_ref("p1"), None]


class TestRefused:
    """A merge that is not possible is explained and changes nothing."""

    @pytest.fixture(autouse=True)
    def places(self, conn):
        """Add both places and an event at the loser."""
        _add_place(conn, 1)
        _add_place(conn, 2)
        _store(conn, "event", _event("e1", "E1", 12, 1850, "p2"))

    @pytest.mark.parametrize(
        "ids,message",
        [
            ({"loser_id": "P1"}, "identisch"),
            ({"loser_id": "P8"}, "Loser P8 nicht gefunden"),
            ({"winner_id": "P8"}, "Winner P8 nicht gefunden"),
            ({"winner_id": None}, "required"),
        ],
    )
    async def test_wrong_ids(self, conn, ids, message):
        """Unknown, equal and missing IDs are refused."""
        await _refused(conn, message, **ids)

    async def test_null_dry_run_writes_nothing(self, conn):
        """Null must not start a merge that cannot be undone."""
        before = list(conn.iterdump())
        text = (await merge_places_tool({**IDS, "dry_run": None}))[0].text
        assert text.startswith("[DRY RUN]")
        assert list(conn.iterdump()) == before

    async def test_damaged_record(self, conn):
        """A record that cannot be read is named instead of left behind."""
        conn.execute("UPDATE event SET json_data='{\"p2\"'")
        conn.commit()
        await _refused(conn, "Nothing was changed: the data of event E1 is damaged")

    async def test_locked_database(self, conn, other):
        """Another program that writes blocks the merge."""
        other.execute("BEGIN IMMEDIATE")
        await _refused(conn, "locked by another program", dry_runs=[False])
        other.execute("ROLLBACK")
        await _merge(conn)

    async def test_failed_write_is_rolled_back(self, conn):
        """An error in the last statement undoes all others."""
        conn.executescript(
            "CREATE TRIGGER t BEFORE DELETE ON place "
            "BEGIN SELECT RAISE(ABORT, 'no'); END;"
        )
        await _refused(conn, "Nothing was changed", dry_runs=[False])


async def test_other_backends_are_refused():
    """Gramps Web gets no request, because the merge would lose data there."""
    client = GrampsWebAPIClient()
    text = (await merge_places_tool.__wrapped__(client, MERGE))[0].text
    await client.close()
    assert "require the SQLite backend" in text

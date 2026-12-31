"""
Tests for merge_events: nothing the loser holds or belongs to may get lost.

The tool used to remove the loser from persons and families without adding the
winner, so that a person who had only the loser lost the birth.
"""

import json
import sqlite3

import pytest
from gramps_schema import SCHEMA, column_mismatches

from gramps_mcp._gramps_references import REFERENCES_BY_TABLE
from gramps_mcp._gramps_rows import row_columns
from gramps_mcp.client import GrampsWebAPIClient, get_client
from gramps_mcp.tools.search_details import merge_events_tool

from .conftest import _reset_client_singletons
from .test_merge_backlinks import _link
from .test_merge_shared_references import _attribute, _media_ref
from .test_merge_tools import _cref, _eref, _event, _person

BIRTH, DEATH, BAPTISM, UNKNOWN = 12, 13, 15, -1
PRIMARY, WITNESS, FAMILY = 1, 7, 8
IDS = {"winner_id": "E1", "loser_id": "E2"}
MERGE = {**IDS, "dry_run": False}


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    """Empty Gramps database, set as active database."""
    path = tmp_path / "sqlite.db"
    connection = sqlite3.connect(path)
    connection.executescript(SCHEMA)
    connection.close()
    _reset_client_singletons()
    monkeypatch.setenv("GRAMPS_DB_PATH", str(path))
    monkeypatch.setenv("GRAMPS_PRIVACY_MODE", "false")
    yield path
    _reset_client_singletons()


@pytest.fixture
def conn(db_path):
    """Connection of the tools, which gives up on a lock quickly."""
    connection = get_client()._db._conn
    connection.execute("PRAGMA busy_timeout=20")
    return connection


@pytest.fixture
def other(db_path):
    """Second connection that stands for another program."""
    connection = sqlite3.connect(db_path, isolation_level=None, timeout=0)
    yield connection
    connection.close()


def _store(conn, table: str, obj: dict) -> None:
    """Insert an object with all columns, but without reference rows."""
    columns = {"handle": obj["handle"], **row_columns(table, obj)}
    marks = ", ".join("?" * len(columns))
    conn.execute(
        f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({marks})",
        tuple(columns.values()),
    )
    conn.commit()


def _load(conn, table: str, handle: str) -> dict:
    """Return the JSON of an object."""
    query = f"SELECT json_data FROM {table} WHERE handle=?"
    return json.loads(conn.execute(query, (handle,)).fetchone()[0])


def _add_events(conn, winner=None, loser=None) -> None:
    """Store the births e1 and e2 with the given fields."""
    for number, fields in ((1, winner), (2, loser)):
        event = _event(f"e{number}", f"E{number}", BIRTH, 1850, "p1")
        _store(conn, "event", {**event, "tag_list": [], **(fields or {})})


def _add_person(conn, refs: list, handle: str = "h_x", **fields) -> None:
    """Store a person with event references."""
    person = _person(handle, handle.upper(), "Hans", "Meyer", 1, refs)
    _store(conn, "person", {**person, "tag_list": [], **fields})


def _add_family(conn, refs: list, **fields) -> None:
    """Store the family f1 with event references."""
    family = {
        **{"_class": "Family", "handle": "f1", "gramps_id": "F1"},
        **{"father_handle": None, "mother_handle": None, "child_ref_list": []},
        **{"event_ref_list": refs, "change": 0, "private": False, **fields},
    }
    _store(conn, "family", family)


async def _merge(conn) -> str:
    """Merge e2 into e1, check what must hold after every merge."""
    before = list(conn.iterdump())
    preview = (await merge_events_tool(IDS))[0].text
    assert list(conn.iterdump()) == before
    text = (await merge_events_tool(MERGE))[0].text
    assert preview.startswith("[DRY RUN] merge_events: E2")
    # Only the last line differs
    assert preview.splitlines()[:-1] == ("[DRY RUN] " + text).splitlines()[:-1]
    assert not conn.in_transaction

    assert conn.execute("SELECT 1 FROM event WHERE handle='e2'").fetchone() is None
    rows = [tuple(row) for row in conn.execute("SELECT * FROM reference")]
    assert len(rows) == len(set(rows))
    assert not any("e2" in row for row in rows)
    for table, (obj_class, references) in REFERENCES_BY_TABLE.items():
        assert column_mismatches(conn, table) == []
        for row in conn.execute(f"SELECT handle, json_data, change FROM {table}"):
            assert '"e2"' not in row["json_data"]
            assert 'Event/handle/e2"' not in row["json_data"]
            if row["change"] > 0:
                expected = references(json.loads(row["json_data"]))
                found = {(r[3], r[2]) for r in rows if r[0] == row["handle"]}
                assert found == expected
                assert {r[1] for r in rows if r[0] == row["handle"]} <= {obj_class}
    return text


class TestReferences:
    """Whoever refers to the loser refers to the winner afterwards."""

    async def test_person_keeps_the_birth(self, conn):
        """The reference keeps its details, and the birth stays the birth."""
        _add_events(conn)
        ref = {**_eref("e2"), "note_list": ["n1"], "private": True}
        _add_person(conn, [_eref("e9"), ref], birth_ref_index=1)
        text = await _merge(conn)
        person = _load(conn, "person", "h_x")
        assert person["event_ref_list"] == [_eref("e9"), {**ref, "ref": "e1"}]
        assert person["birth_ref_index"] == 1
        assert "* Person: Hans Meyer (H_X)\n" in text
        assert "Personen betroffen: 1, Familien betroffen: 0" in text

    async def test_family_and_all_roles(self, conn):
        """Families and witnesses follow, too; other rows of a family stay."""
        _add_events(conn)
        _add_person(conn, [_eref("e2", WITNESS)])
        child = {**_cref("h_x"), "note_list": ["n_c"], "citation_list": ["c_c"]}
        lds = {"place": "p2", "famc": "f2", "note_list": [], "citation_list": []}
        _add_family(
            conn,
            [_eref("e2", FAMILY)],
            father_handle="h_f",
            child_ref_list=[child],
            lds_ord_list=[lds],
            media_list=[_media_ref(ref="m1", attribute_list=[_attribute("1")])],
            tag_list=["t1"],
        )
        text = await _merge(conn)
        assert _load(conn, "person", "h_x")["event_ref_list"] == [_eref("e1", WITNESS)]
        assert _load(conn, "family", "f1")["event_ref_list"] == [_eref("e1", FAMILY)]
        assert "* Familie (F1)" in text
        rows = conn.execute("SELECT ref_handle FROM reference WHERE obj_handle='f1'")
        assert sorted(row[0] for row in rows) == sorted(
            ["h_f", "h_x", "n_c", "c_c", "e1", "p2", "f2", "m1", "t1"]
        )

    async def test_same_role_is_combined(self, conn):
        """Notes, citations and attributes of both references are kept."""
        _add_events(conn)
        winner = {**_eref("e1"), "note_list": ["n1"]}
        loser = {
            **_eref("e2"),
            "note_list": ["n1", "n2"],
            "citation_list": ["c2"],
            "attribute_list": [_attribute("30")],
        }
        _add_person(conn, [loser, _eref("e9"), winner], birth_ref_index=0)
        text = await _merge(conn)
        person = _load(conn, "person", "h_x")
        assert [ref["ref"] for ref in person["event_ref_list"]] == ["e9", "e1"]
        kept = person["event_ref_list"][1]
        assert kept["note_list"] == ["n1", "n2"]
        assert kept["citation_list"] == ["c2"]
        assert kept["attribute_list"] == [_attribute("30")]
        assert person["birth_ref_index"] == 1
        assert "+1 note_list" in text

    async def test_different_roles_stay_two(self, conn):
        """The birth is the primary reference; the death moves with its event."""
        _add_events(conn)
        refs = [_eref("e2"), _eref("e1", WITNESS), _eref("e9")]
        _add_person(conn, refs, birth_ref_index=0, death_ref_index=2)
        text = await _merge(conn)
        person = _load(conn, "person", "h_x")
        assert person["event_ref_list"] == [
            _eref("e1", WITNESS),
            _eref("e9"),
            _eref("e1"),
        ]
        assert (person["birth_ref_index"], person["death_ref_index"]) == (2, 1)
        assert "different role" in text

    async def test_unknown_role_of_the_birth(self, conn):
        """A birth with an unknown role does not become somebody else's."""
        _add_events(conn)
        refs = [_eref("e1", WITNESS), _eref("e2", UNKNOWN)]
        _add_person(conn, refs, birth_ref_index=1)
        await _merge(conn)
        person = _load(conn, "person", "h_x")
        assert person["event_ref_list"] == [
            _eref("e1", WITNESS),
            _eref("e1", UNKNOWN),
        ]
        assert person["birth_ref_index"] == 1

    async def test_links_in_notes(self, conn):
        """Links to the event move; other links and texts stay."""
        _add_events(conn)
        tags = [_link("e2", "Event"), _link("h_x"), None]
        note = {"_class": "Note", "handle": "n1", "gramps_id": "N1", "format": 0}
        note.update(change=0, private=False, tag_list=["t1"])
        _store(conn, "note", {**note, "text": {"string": "about e2", "tags": tags}})
        text = await _merge(conn)
        tags = _load(conn, "note", "n1")["text"]["tags"]
        assert tags == [_link("e1", "Event"), _link("h_x"), None]
        assert "* Link in note N1" in text

    async def test_uninvolved_records_are_not_written(self, conn):
        """Neither a person with the winner nor an unchanged winner is touched."""
        _add_events(conn)
        _add_person(conn, [_eref("e1")])
        await _merge(conn)
        changes = conn.execute(
            "SELECT change FROM person UNION ALL SELECT change FROM event"
        )
        assert [row[0] for row in changes] == [0, 0]


class TestEventData:
    """Data of the loser is in the winner or reported as dropped."""

    async def test_everything_is_combined(self, conn):
        """Details of the same media reference and empty fields are taken over."""
        media = _media_ref(
            ref="m1",
            note_list=["n3"],
            citation_list=["c3"],
            attribute_list=[_attribute("x")],
        )
        _add_events(
            conn,
            {
                "citation_list": ["c1"],
                "media_list": [_media_ref(ref="m1")],
                "attribute_list": [_attribute("30")],
                "place": "",
                "type": {"_class": "EventType", "value": UNKNOWN, "string": ""},
                "date": None,
            },
            {
                "citation_list": ["c1", "c2"],
                "note_list": ["n2"],
                "media_list": [media, _media_ref(ref="m2")],
                "attribute_list": [_attribute("30", note_list=["n4"])],
                "tag_list": ["t2"],
                "description": "At home",
                "private": True,
            },
        )
        loser = _load(conn, "event", "e2")
        text = await _merge(conn)
        event = _load(conn, "event", "e1")
        for name in "type date place description note_list media_list tag_list".split():
            assert event[name] == loser[name]
        assert event["citation_list"] == ["c1", "c2"]
        assert event["attribute_list"] == [_attribute("30", note_list=["n4"])]
        assert event["private"] is True
        assert "Citations: 1 + 2 → 2" in text
        assert "now private" in text
        assert "dropped" not in text

    async def test_conflicts_are_named(self, conn):
        """The winner keeps its values, those of the loser are listed."""
        for number, name in ((1, "Kassel"), (2, "Berlin")):
            place = {"handle": f"p{number}", "gramps_id": f"P{number}"}
            place.update(name={"value": name}, change=0, private=False)
            place.update(title="", long="", lat="", code="", placeref_list=[])
            _store(conn, "place", place)
        loser = _event("e2", "E2", BAPTISM, 1851, "p2")
        _add_events(conn, {"description": "own"}, {**loser, "description": "other"})
        before = _load(conn, "event", "e1")
        text = await _merge(conn)
        assert _load(conn, "event", "e1") == before
        assert "Different type: kept Birth, dropped Baptism" in text
        assert "Different place: kept Kassel (P1), dropped Berlin (P2)" in text
        assert "Different description: kept 'own', dropped 'other'" in text
        assert "Different date: kept " in text and "1851" in text

    async def test_hidden_part_of_a_date(self, conn):
        """A difference that is not displayed is shown as stored."""
        date = {**_event("e", "E", BIRTH, 1850)["date"], "calendar": 1}
        _add_events(conn, None, {"date": date})
        text = await _merge(conn)
        assert '"calendar": 1' in text

    async def test_unset_values_of_the_loser(self, conn):
        """An unknown type or date of the loser is no conflict."""
        _add_events(conn, None, {"type": None, "date": {}, "place": None})
        assert "dropped" not in await _merge(conn)

    @pytest.mark.parametrize(
        "winner,loser,before,after",
        [(BIRTH, BAPTISM, -1, 0), (BAPTISM, BIRTH, 0, -1), (BIRTH, BIRTH, -1, -1)],
    )
    async def test_index_fits_the_type(self, conn, winner, loser, before, after):
        """No other event is taken for the birth, and a new birth is found."""
        types = [{"type": {"value": v, "string": ""}} for v in (winner, loser)]
        _add_events(conn, *types)
        _add_person(conn, [_eref("e2")], birth_ref_index=before)
        text = await _merge(conn)
        assert _load(conn, "person", "h_x")["birth_ref_index"] == after
        assert ("birth_ref_index" in text) == (before != after)

    @pytest.mark.parametrize("role,index", [(PRIMARY, 2), (WITNESS, -1)])
    async def test_other_birth_of_the_person(self, conn, role, index):
        """If the birth becomes a baptism, another own birth takes its place."""
        _add_events(conn, {"type": {"value": BAPTISM, "string": ""}})
        _store(conn, "event", _event("e3", "E3", BIRTH, 1850))
        _store(conn, "event", _event("e4", "E4", DEATH, 1900))
        refs = [_eref("e2"), _eref("e4"), _eref("e3", role)]
        _add_person(conn, refs, birth_ref_index=0)
        text = await _merge(conn)
        assert _load(conn, "person", "h_x")["birth_ref_index"] == index
        assert ("birth_ref_index moved to E3" in text) == (role == PRIMARY)

    async def test_conflicts_of_living_persons_are_hidden(self, conn, monkeypatch):
        """Values of a living person are not printed, even from the other event."""
        monkeypatch.setenv("GRAMPS_PRIVACY_MODE", "true")
        loser = _event("e2", "E2", BIRTH, 1991, "p2")
        winner = _event("e1", "E1", BIRTH, 1990, "p1")
        _add_events(conn, {**winner, "description": "a"}, {**loser, "description": "b"})
        _add_person(conn, [_eref("e2")], birth_ref_index=0)
        text = await _merge(conn)
        assert "Meyer" not in text and "199" not in text
        assert "Different description: kept [Living], dropped [Living]" in text


async def test_null_values(conn):
    """Null lists and entries of every record do not crash the merge."""
    lists = "citation_list note_list media_list attribute_list tag_list".split()
    _add_events(conn, dict.fromkeys(lists), {name: [None] for name in lists})
    refs = [None, _eref("e1"), {**_eref("e2"), "note_list": None, "role": None}]
    _add_person(conn, refs, birth_ref_index=None, death_ref_index=2)
    _add_person(conn, None, "h_y", note_list=["e2x"])
    _add_family(conn, [None, _eref("e2")], child_ref_list=None)
    await _merge(conn)
    person = _load(conn, "person", "h_x")
    assert person["event_ref_list"] == [None, _eref("e1")]
    assert (person["birth_ref_index"], person["death_ref_index"]) == (None, 1)


class TestRefused:
    """A merge that is not possible is explained and changes nothing."""

    @pytest.fixture(autouse=True)
    def events(self, conn):
        """Add both events and a person with the loser."""
        _add_events(conn)
        _add_person(conn, [_eref("e2")])

    @pytest.mark.parametrize("dry_run", [True, False])
    @pytest.mark.parametrize(
        "ids,message",
        [
            ({"loser_id": "E1"}, "identisch"),
            ({"loser_id": "E8"}, "Loser E8 nicht gefunden"),
            ({"winner_id": "E8"}, "Winner E8 nicht gefunden"),
            ({"winner_id": None}, "required"),
        ],
    )
    async def test_wrong_ids(self, conn, ids, message, dry_run):
        """Unknown, equal and missing IDs are refused."""
        before = list(conn.iterdump())
        text = (await merge_events_tool({**IDS, **ids, "dry_run": dry_run}))[0].text
        assert text.startswith("Error: ") and message in text
        assert list(conn.iterdump()) == before

    async def test_ambiguous_id(self, conn):
        """The tool does not guess which of two events is meant."""
        _store(conn, "event", _event("e3", "E2", BIRTH, 1850))
        text = (await merge_events_tool(MERGE))[0].text
        assert "2 records" in text and "Nothing was changed" in text

    async def test_damaged_record(self, conn):
        """A person that cannot be read is named instead of left behind."""
        conn.execute("UPDATE person SET json_data='{\"e2\"'")
        conn.commit()
        text = (await merge_events_tool(MERGE))[0].text
        assert "Nothing was changed: the data of person H_X is damaged" in text
        assert not conn.in_transaction

    async def test_damaged_note(self, conn):
        """A note with a link to the event is named if it cannot be read."""
        note = {"handle": "n1", "gramps_id": "N1", "format": 0, "change": 0}
        _store(conn, "note", {**note, "private": False})
        data = '{"x": "gramps://Event/handle/e2"'
        conn.execute("UPDATE note SET json_data=?", (data,))
        conn.commit()
        text = (await merge_events_tool(MERGE))[0].text
        assert "Nothing was changed: the data of note N1 is damaged" in text

    async def test_null_is_a_dry_run(self, conn):
        """Only an explicit value starts the merge."""
        text = (await merge_events_tool({**IDS, "dry_run": None}))[0].text
        assert text.startswith("[DRY RUN]")

    @pytest.mark.parametrize("journal,lock", [("wal", "IMMEDIATE"), ("delete", "")])
    async def test_locked_database(self, conn, other, journal, lock):
        """Another writer blocks the start, a reader only the commit."""
        conn.execute(f"PRAGMA journal_mode={journal}")
        before = list(conn.iterdump())
        other.execute(f"BEGIN {lock}")
        other.execute("SELECT * FROM person").fetchone()
        text = (await merge_events_tool(MERGE))[0].text
        assert text.startswith("Error: Nothing was changed")
        assert "locked by another program" in text
        assert not conn.in_transaction
        other.execute("ROLLBACK")
        assert list(conn.iterdump()) == before
        assert "Fertig" in await _merge(conn)

    async def test_locked_when_opened(self, conn, other):
        """The database may be locked when the tool opens it."""
        conn.execute("PRAGMA journal_mode=DELETE")
        _reset_client_singletons()
        other.execute("BEGIN IMMEDIATE")
        text = (await merge_events_tool(MERGE))[0].text
        assert "locked by another program" in text

    async def test_read_only_database(self, conn, db_path):
        """With the lock file of Gramps only the dry run works."""
        _reset_client_singletons()
        (db_path.parent / "lock").write_text("somebody@host", encoding="utf-8")
        text = (await merge_events_tool(MERGE))[0].text
        assert text.startswith("Error: Nothing was changed")
        assert "read-only" in text and "Gramps Desktop" in text
        assert (await merge_events_tool(IDS))[0].text.startswith("[DRY RUN]")

    async def test_failed_write_is_rolled_back(self, conn):
        """An error in the last statement undoes all others."""
        conn.executescript(
            "CREATE TRIGGER t BEFORE DELETE ON event "
            "BEGIN SELECT RAISE(ABORT, 'no'); END;"
        )
        before = list(conn.iterdump())
        text = (await merge_events_tool(MERGE))[0].text
        assert text.startswith("Error: Nothing was changed")
        assert list(conn.iterdump()) == before
        assert not conn.in_transaction

    async def test_change_before_the_lock(self, conn, other):
        """What another program commits before the lock is not overwritten."""
        done = []

        def edit(statement: str) -> None:
            if statement.startswith("BEGIN") and not done:
                done.append(statement)
                person = {**_load(other, "person", "h_x"), "note_list": ["n_new"]}
                other.execute("UPDATE person SET json_data=?", (json.dumps(person),))

        conn.set_trace_callback(edit)
        await merge_events_tool(MERGE)
        conn.set_trace_callback(None)
        person = _load(conn, "person", "h_x")
        assert done and person["note_list"] == ["n_new"]
        assert person["event_ref_list"] == [_eref("e1")]


async def test_other_backends_are_refused():
    """Gramps Web gets no request, because the merge would lose data there."""
    client = GrampsWebAPIClient()
    text = (await merge_events_tool.__wrapped__(client, MERGE))[0].text
    await client.close()
    assert "require the SQLite backend" in text

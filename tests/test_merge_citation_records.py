"""
Tests for merge_citations: whatever cites the loser must cite the winner.

The tool used to redirect only the citations of an object itself. Those of its
names, attributes, references and so on pointed to the deleted citation, and all
data of the loser was lost without saying so.
"""

# ruff: noqa: F811 - pytest passes the imported fixtures as arguments
import json

import pytest
from gramps_schema import column_mismatches

from gramps_mcp._gramps_references import REFERENCES_BY_TABLE
from gramps_mcp.client import GrampsWebAPIClient
from gramps_mcp.tools.search_details import merge_citations_tool

from .test_merge_backlinks import _link
from .test_merge_event_records import (  # noqa: F401 - fixtures
    _load,
    _store,
    conn,
    db_path,
    other,
)
from .test_merge_family_records import _lds
from .test_merge_shared_references import _attribute, _media_ref
from .test_merge_tools import _cref, _eref, _event, _person

IDS = {"winner_id": "C1", "loser_id": "C2"}
MERGE = {**IDS, "dry_run": False}
DATE = {"_class": "Date", "calendar": 0, "modifier": 0, "quality": 0}
DATE.update(dateval=[1, 2, 1850, False], text="", sortval=0, newyear=0)

# Table -> columns that the JSON must have
FIELDS = {
    "person": {},
    "event": {},
    "family": {"father_handle": None, "mother_handle": None, "child_ref_list": []},
    "place": {"title": "", "long": "", "lat": "", "code": "", "placeref_list": []},
    "media": {"path": "", "mime": "", "desc": "", "checksum": ""},
    "source": {"title": "Book", "author": "", "pubinfo": "", "abbrev": ""},
    "citation": {"page": "", "confidence": 2, "source_handle": "s1"},
    "repository": {"name": "Archive"},
}
# Table -> everything on which Gramps allows citations; {} stands for the object
# itself, and each function wraps the object that has the citations.
NAME = {"_class": "Name", "first_name": "Hans"}
NAME["surname_list"] = [{"surname": "Meyer"}]
MEDIA = {
    "media": lambda c: {"media_list": [_media_ref(ref="m9", **c)]},
    "media_attribute": lambda c: {
        "media_list": [_media_ref(ref="m9", attribute_list=[_attribute("1", **c)])]
    },
}
COMMON = {
    "own": lambda c: c,
    "attribute": lambda c: {"attribute_list": [_attribute("1", **c)]},
}
SHARED = {
    **COMMON,
    **MEDIA,
    "event_ref": lambda c: {"event_ref_list": [{**_eref("e9"), **c}]},
    "event_ref_attribute": lambda c: {
        "event_ref_list": [{**_eref("e9"), "attribute_list": [_attribute("1", **c)]}]
    },
    "lds": lambda c: {"lds_ord_list": [_lds(**c)]},
}
ADDRESS = {"address": lambda c: {"address_list": [{"_class": "Address", **c}]}}
SLOTS = {
    "person": {
        **SHARED,
        **ADDRESS,
        "name": lambda c: {"primary_name": {**NAME, **c}},
        "alternate_name": lambda c: {"alternate_names": [{**NAME, **c}]},
        "person_ref": lambda c: {
            "person_ref_list": [{"_class": "PersonRef", "ref": "h9", "rel": "", **c}]
        },
    },
    "family": {**SHARED, "child": lambda c: {"child_ref_list": [{**_cref("h9"), **c}]}},
    "event": {**COMMON, **MEDIA},
    "place": {"own": COMMON["own"], **MEDIA},
    "media": COMMON,
    "source": MEDIA,
    "citation": MEDIA,
    "repository": ADDRESS,
}
CASES = [(table, slot) for table, slots in SLOTS.items() for slot in slots]
LABELS = {
    "person": "Person: Hans Meyer (X9)",
    "family": "Familie (X9)",
    "event": "Event: Birth (X9)",
    "place": "Ort: Kassel (X9)",
    "media": "Medium (X9)",
    "source": "Quelle: Book (X9)",
    "citation": "Zitat (X9)",
    "repository": "Archiv: Archive (X9)",
}


def _object(table: str, handle: str = "x9", **fields) -> dict:
    """Return an object of any type with all columns."""
    obj = {"_class": table.title(), **FIELDS[table]}
    if table == "person":
        obj = _person(handle, "", "Hans", "Meyer", 1, [])
    elif table == "event":
        obj = _event(handle, "", 12, 1850)
    elif table == "place":
        obj["name"] = {"_class": "PlaceName", "value": "Kassel"}
    ids = {"handle": handle, "gramps_id": handle.upper()}
    return {**obj, **ids, "change": 0, "private": False, **fields}


def _add_citations(conn, winner=None, loser=None) -> None:
    """Store the citations c1 and c2 of the source s1 with the given fields."""
    for number, fields in ((1, winner), (2, loser)):
        lists = {f"{n}_list": [] for n in ("note", "media", "attribute", "tag")}
        citation = _object("citation", f"c{number}", page="p. 1", date=None, **lists)
        _store(conn, "citation", {**citation, **(fields or {})})


async def _merge(conn) -> str:
    """Merge c2 into c1, check what must hold after every merge."""
    before = list(conn.iterdump())
    preview = (await merge_citations_tool(IDS))[0].text
    assert list(conn.iterdump()) == before
    text = (await merge_citations_tool(MERGE))[0].text
    assert preview.startswith("[DRY RUN] merge_citations: C2 → C1")
    # Only the last line differs
    assert preview.splitlines()[:-1] == ("[DRY RUN] " + text).splitlines()[:-1]
    assert text.endswith("Fertig. C2 gelöscht.")
    assert not conn.in_transaction

    assert conn.execute("SELECT 1 FROM citation WHERE handle='c2'").fetchone() is None
    rows = [tuple(row) for row in conn.execute("SELECT * FROM reference")]
    assert len(rows) == len(set(rows))
    assert not any("c2" in row for row in rows)
    for table, (obj_class, references) in REFERENCES_BY_TABLE.items():
        assert column_mismatches(conn, table) == []
        for row in conn.execute(f"SELECT handle, json_data, change FROM {table}"):
            assert '"c2"' not in row["json_data"]
            assert 'Citation/handle/c2"' not in row["json_data"]
            if row["change"] > 0:
                own = [r for r in rows if r[0] == row["handle"]]
                expected = references(json.loads(row["json_data"]))
                assert {(r[3], r[2]) for r in own} == expected
                assert {r[1] for r in own} <= {obj_class}
    return text


class TestReferences:
    """Whatever refers to the loser refers to the winner afterwards."""

    @pytest.mark.parametrize("table,slot", CASES)
    async def test_every_place(self, conn, table, slot):
        """The citation is replaced where it is, once, and nothing else changes."""
        _add_citations(conn)
        build = SLOTS[table][slot]
        cited = {"note_list": ["n1"], "citation_list": ["c0", "c2", "c3", "c1"]}
        _store(conn, table, _object(table, **build(cited)))
        text = await _merge(conn)
        merged = {"note_list": ["n1"], "citation_list": ["c0", "c1", "c3"]}
        found = _load(conn, table, "x9")
        assert found.pop("change") > 0
        expected = _object(table, **build(merged))
        del expected["change"]
        assert found == expected
        assert f"* {LABELS[table]}" in text.splitlines()
        assert "\n1 Objekte betroffen (" in text
        rows = conn.execute(
            "SELECT ref_handle FROM reference "
            "WHERE obj_handle='x9' AND ref_class='Citation'"
        )
        assert sorted(row[0] for row in rows) == ["c0", "c1", "c3"]

    @pytest.mark.parametrize("table", SLOTS)
    async def test_only_the_loser(self, conn, table):
        """All lists of an object are corrected in one merge."""
        _add_citations(conn)
        fields: dict = {}
        for build in SLOTS[table].values():
            for name, value in build({"citation_list": ["c2"]}).items():
                same = isinstance(value, list) and name != "citation_list"
                fields[name] = fields.get(name, []) + value if same else value
        _store(conn, table, _object(table, **fields))
        before = json.dumps(_load(conn, table, "x9"))
        assert before.count('"c2"') == len(SLOTS[table])
        await _merge(conn)
        expected = json.loads(before.replace('"c2"', '"c1"'))
        assert {**_load(conn, table, "x9"), "change": 0} == expected

    @pytest.mark.parametrize(
        "table,fields,expected",
        [
            (
                "place",
                {"placeref_list": [{"ref": "p2", "date": None}], "tag_list": ["t1"]},
                {("Place", "p2"), ("Tag", "t1"), ("Citation", "c1")},
            ),
            (
                "source",
                {
                    "reporef_list": [{"ref": "r1", "note_list": ["n2"]}],
                    "note_list": ["n1"],
                    "tag_list": ["t1"],
                },
                {
                    *(("Repository", "r1"), ("Note", "n2"), ("Note", "n1")),
                    *(("Tag", "t1"), ("Media", "m9"), ("Citation", "c1")),
                },
            ),
            (
                "citation",
                {"note_list": ["n1"], "tag_list": ["t1"]},
                {
                    *(("Source", "s1"), ("Note", "n1"), ("Tag", "t1")),
                    *(("Media", "m9"), ("Citation", "c1")),
                },
            ),
            (
                "media",
                {"note_list": ["n1"], "tag_list": ["t1"]},
                {("Note", "n1"), ("Tag", "t1"), ("Citation", "c1")},
            ),
            (
                "repository",
                {"note_list": ["n1"], "tag_list": ["t1"]},
                {("Note", "n1"), ("Tag", "t1"), ("Citation", "c1")},
            ),
        ],
    )
    async def test_other_reference_rows(self, conn, table, fields, expected):
        """Rewriting an object keeps its rows for other objects."""
        _add_citations(conn)
        cited = next(iter(SLOTS[table].values()))({"citation_list": ["c2"]})
        _store(conn, table, _object(table, **fields, **cited))
        await _merge(conn)
        rows = conn.execute(
            "SELECT ref_class, ref_handle FROM reference WHERE obj_handle='x9'"
        )
        assert {tuple(row) for row in rows} == expected

    async def test_links_in_notes(self, conn):
        """Links to the citation move; other links stay."""
        _add_citations(conn)
        tags = [_link("c2", "Citation"), _link("c2x", "Citation"), None]
        note = {"_class": "Note", "handle": "n1", "gramps_id": "N1", "format": 0}
        note.update(change=0, private=False, tag_list=["t1"])
        _store(conn, "note", {**note, "text": {"string": "see", "tags": tags}})
        text = await _merge(conn)
        tags = _load(conn, "note", "n1")["text"]["tags"]
        assert tags == [_link("c1", "Citation"), _link("c2x", "Citation"), None]
        assert "* Link in note N1" in text and "1 Notizen" in text

    async def test_uninvolved_records_are_not_written(self, conn):
        """Neither a person with the winner nor an unchanged winner is touched."""
        _add_citations(conn)
        _store(conn, "person", _object("person", citation_list=["c1", "c2x"]))
        text = await _merge(conn)
        assert "\n0 Objekte betroffen (" in text
        for table in ("person", "citation"):
            changes = conn.execute(f"SELECT change FROM {table}").fetchall()
            assert [row[0] for row in changes] == [0]

    async def test_citations_that_cite_each_other(self, conn):
        """Media references of both citations are combined after the correction."""
        refs = [[_media_ref(ref="m1", citation_list=[c])] for c in ("c2", "c1")]
        _add_citations(conn, {"media_list": refs[0]}, {"media_list": refs[1]})
        text = await _merge(conn)
        media = _load(conn, "citation", "c1")["media_list"]
        assert media == [_media_ref(ref="m1", citation_list=["c1"])]
        assert "own reference to the loser now points to the winner" in text
        assert "\n0 Objekte betroffen (" in text


class TestCitationData:
    """Data of the loser is in the winner or reported as dropped."""

    async def test_everything_is_combined(self, conn):
        """Lists are united, and empty fields are taken over."""
        media = _media_ref(ref="m1", note_list=["n3"], attribute_list=[_attribute("x")])
        source_attribute = {"_class": "SrcAttribute", "value": "7", "private": False}
        source_attribute["type"] = {"value": 0, "string": "_APID"}
        _add_citations(
            conn,
            {
                "note_list": ["n1"],
                "media_list": [_media_ref(ref="m1")],
                "attribute_list": [source_attribute],
                "tag_list": None,
                "page": "",
                "confidence": None,
            },
            {
                "note_list": ["n1", "n2"],
                "media_list": [media, _media_ref(ref="m2")],
                "attribute_list": [source_attribute, {**source_attribute, "value": 8}],
                "tag_list": ["t1"],
                "date": DATE,
                "confidence": 0,
                "private": True,
            },
        )
        loser = _load(conn, "citation", "c2")
        text = await _merge(conn)
        ids = {"handle": "c1", "gramps_id": "C1", "change": 0}
        assert {**_load(conn, "citation", "c1"), "change": 0} == {**loser, **ids}
        for name in ("page", "date", "confidence"):
            assert f"{name} taken over" in text
        assert "now private" in text and "+1 tag_list" in text
        assert "dropped" not in text

    async def test_conflicts_are_named(self, conn):
        """The winner keeps its values, those of the loser are listed."""
        _add_citations(
            conn, {"date": DATE}, {"page": "p. 2", "confidence": 4, "date": None}
        )
        before = _load(conn, "citation", "c1")
        text = await _merge(conn)
        assert _load(conn, "citation", "c1") == before
        assert "Different page: kept 'p. 1', dropped 'p. 2'" in text
        assert "Different confidence: kept Normal, dropped Very High" in text
        assert "Different date" not in text

    async def test_different_dates(self, conn):
        """A difference that is not displayed is shown as stored."""
        _add_citations(conn, {"date": DATE}, {"date": {**DATE, "calendar": 1}})
        text = await _merge(conn)
        assert "Different date: kept {" in text and '"calendar": 1' in text

    @pytest.mark.parametrize("sources", [(None, None), (None, ""), ("s1", "s1")])
    async def test_same_or_no_source(self, conn, sources):
        """Two citations without a source are not in different sources."""
        _add_citations(conn, *({"source_handle": source} for source in sources))
        await _merge(conn)
        assert _load(conn, "citation", "c1")["source_handle"] == sources[0]


async def test_living_names_are_hidden(conn, monkeypatch):
    """The output names a living person by ID only."""
    monkeypatch.setenv("GRAMPS_PRIVACY_MODE", "true")
    _add_citations(conn)
    build = SLOTS["person"]["name"]
    name = {**build({"citation_list": ["c2"]})["primary_name"], "first_name": "Jane"}
    _store(conn, "person", _object("person", primary_name=name))
    text = await _merge(conn)
    assert "* Person: [Living] (X9)" in text and "Jane" not in text


async def test_null_values(conn):
    """Null lists, entries and objects of every record do not crash the merge."""
    lists = "note_list media_list attribute_list tag_list".split()
    _add_citations(conn, dict.fromkeys(lists), {name: [None] for name in lists})
    for table in SLOTS:
        nulls = {"alternate_names": [None], "address_list": None, "type": None}
        nulls.update(media_list=[None, _media_ref(ref=None, citation_list=["c2"])])
        nulls.update(attribute_list=[None], citation_list=[None, "c2"], note_list=None)
        _store(conn, table, _object(table, f"x_{table}", **nulls))
    text = await _merge(conn)
    assert "\n8 Objekte betroffen (" in text
    person = _load(conn, "person", "x_person")
    assert person["citation_list"] == [None, "c1"]
    assert person["media_list"] == [None, _media_ref(ref=None, citation_list=["c1"])]


class TestRefused:
    """A merge that is not possible is explained and changes nothing."""

    @pytest.fixture(autouse=True)
    def citations(self, conn):
        """Add both citations and a repository whose address cites the loser."""
        _add_citations(conn)
        address = SLOTS["repository"]["address"]({"citation_list": ["c2"]})
        _store(conn, "repository", _object("repository", **address))

    @pytest.mark.parametrize("dry_run", [True, False])
    @pytest.mark.parametrize(
        "ids,message",
        [
            ({"loser_id": "C1"}, "identisch"),
            ({"loser_id": "C8"}, "Loser C8 nicht gefunden"),
            ({"winner_id": "C8"}, "Winner C8 nicht gefunden"),
            ({"winner_id": None}, "required"),
        ],
    )
    async def test_wrong_ids(self, conn, ids, message, dry_run):
        """Unknown, equal and missing IDs are refused."""
        before = list(conn.iterdump())
        text = (await merge_citations_tool({**IDS, **ids, "dry_run": dry_run}))[0].text
        assert text.startswith("Error: ") and message in text
        assert list(conn.iterdump()) == before

    @pytest.mark.parametrize("dry_run", [False, True])
    @pytest.mark.parametrize("page", ["p. 2", "", None])
    async def test_different_sources(self, conn, page, dry_run):
        """The loser's page must not end up as a page of the winner's source."""
        _store(conn, "source", _object("source", "s1", title="Book A"))
        _store(conn, "source", _object("source", "s2", title="Book B"))
        self._change(conn, "c1", source_handle="s2", page=page)
        before = list(conn.iterdump())
        text = (await merge_citations_tool({**IDS, "dry_run": dry_run}))[0].text
        assert text.startswith("Error: Nothing was changed: ")
        assert "C1 belongs to Book B (S2), C2 belongs to Book A (S1)" in text
        assert "merge the sources in Gramps Desktop first" in text
        assert list(conn.iterdump()) == before
        assert not conn.in_transaction

    @pytest.mark.parametrize("dry_run", [False, True])
    @pytest.mark.parametrize("missing", [None, "", "no key"])
    @pytest.mark.parametrize("handle", ["c1", "c2"])
    async def test_one_source_missing(self, conn, handle, missing, dry_run):
        """No source is different from any source, whichever citation lacks it."""
        _store(conn, "source", _object("source", "s1", title="Book A"))
        self._change(conn, handle, source_handle=missing)
        before = list(conn.iterdump())
        text = (await merge_citations_tool({**IDS, "dry_run": dry_run}))[0].text
        other_id = "C2" if handle == "c1" else "C1"
        assert text.startswith("Error: Nothing was changed: ")
        assert f"{handle.upper()} has no source" in text
        assert f"{other_id} belongs to Book A (S1)" in text
        assert "add the missing source" in text
        assert list(conn.iterdump()) == before

    async def test_unknown_source(self, conn):
        """A source that does not exist is named by its handle."""
        self._change(conn, "c1", source_handle="s8")
        text = (await merge_citations_tool(MERGE))[0].text
        assert "C1 belongs to ? (s8), C2 belongs to ? (s1)" in text

    @staticmethod
    def _change(conn, handle: str, **fields) -> None:
        """Change fields of a citation; "no key" removes one."""
        citation = {**_load(conn, "citation", handle), **fields}
        citation = {k: v for k, v in citation.items() if v != "no key"}
        conn.execute("DELETE FROM citation WHERE handle=?", (handle,))
        _store(conn, "citation", citation)

    async def test_damaged_record(self, conn):
        """A record that cannot be read is named instead of left behind."""
        conn.execute("UPDATE repository SET json_data='{\"c2\"'")
        conn.commit()
        text = (await merge_citations_tool(MERGE))[0].text
        assert "Nothing was changed: the data of repository X9 is damaged" in text
        assert not conn.in_transaction

    async def test_locked_database(self, conn, other):
        """Another program that writes blocks the merge."""
        before = list(conn.iterdump())
        other.execute("BEGIN IMMEDIATE")
        text = (await merge_citations_tool(MERGE))[0].text
        assert "locked by another program" in text
        other.execute("ROLLBACK")
        assert list(conn.iterdump()) == before
        await _merge(conn)

    async def test_failed_write_is_rolled_back(self, conn):
        """An error in the last statement undoes all others."""
        conn.executescript(
            "CREATE TRIGGER t BEFORE DELETE ON citation "
            "BEGIN SELECT RAISE(ABORT, 'no'); END;"
        )
        before = list(conn.iterdump())
        text = (await merge_citations_tool(MERGE))[0].text
        assert text.startswith("Error: Nothing was changed")
        assert list(conn.iterdump()) == before


async def test_other_backends_are_refused():
    """Gramps Web gets no request, because the merge would lose data there."""
    client = GrampsWebAPIClient()
    text = (await merge_citations_tool.__wrapped__(client, MERGE))[0].text
    await client.close()
    assert "require the SQLite backend" in text

"""
Tests for merge_families: nothing the loser holds or belongs to may get lost.

The tool used to drop a parent, the relationship type, attributes, LDS
ordinances and the details of shared references without saying so, and it kept
LDS ordinances of persons pointing to the deleted family.
"""

import json
import random

import pytest
from gramps_schema import column_mismatches

from gramps_mcp.client import GrampsWebAPIClient
from gramps_mcp.merge.references import REFERENCES_BY_TABLE
from gramps_mcp.tools.search_details import merge_families_tool

from .test_merge_backlinks import _link
from .test_merge_event_records import (  # noqa: F401 - fixtures
    _load,
    _store,
    conn,
    db_path,
    other,
)
from .test_merge_shared_references import _attribute, _media_ref
from .test_merge_tools import _cref, _eref, _person

IDS = {"winner_id": "F1", "loser_id": "F2"}
MERGE = {**IDS, "dry_run": False}
ADOPTED, UNKNOWN_CHILD, CUSTOM_CHILD = 2, 6, 7
FAMILY = 8


def _child_type(value: int, string: str = "") -> dict:
    """Return a ChildRefType object."""
    return {"_class": "ChildRefType", "value": value, "string": string}


def _rel_type(value: int) -> dict:
    """Return a FamilyRelType object."""
    return {"_class": "FamilyRelType", "value": value, "string": ""}


def _lds(famc=None, **fields) -> dict:
    """Return an LDS ordinance."""
    ordinance = {"_class": "LdsOrd", "famc": famc, "place": "", "temple": ""}
    ordinance.update(type=2, status=0, date=None, private=False)
    return {**ordinance, "citation_list": [], "note_list": [], **fields}


def _add_family(conn, number: int, **fields) -> None:
    """Store the family f<number>."""
    family = {"_class": "Family", "handle": f"f{number}", "gramps_id": f"F{number}"}
    family.update(father_handle=None, mother_handle=None, type=_rel_type(0))
    lists = "child_ref event_ref media attribute lds_ord citation note tag".split()
    family.update({f"{name}_list": [] for name in lists}, change=0, private=False)
    _store(conn, "family", {**family, **fields})


def _add_person(conn, handle: str, families=(), parents=(), **fields) -> None:
    """Store a person who lists the given families."""
    person = _person(handle, handle.upper(), "Hans", handle.title(), 1, [])
    person.update(family_list=list(families), parent_family_list=list(parents))
    _store(conn, "person", {**person, **fields})


async def _merge(conn) -> str:
    """Merge f2 into f1, check what must hold after every merge."""
    before = list(conn.iterdump())
    preview = (await merge_families_tool(IDS))[0].text
    assert list(conn.iterdump()) == before
    text = (await merge_families_tool(MERGE))[0].text
    assert preview.startswith("[DRY RUN] merge_families: F2 → F1")
    assert preview.splitlines()[:-1] == ("[DRY RUN] " + text).splitlines()[:-1]
    assert text.endswith("Fertig. F2 gelöscht.")
    assert not conn.in_transaction

    assert conn.execute("SELECT 1 FROM family WHERE handle='f2'").fetchone() is None
    rows = [tuple(row) for row in conn.execute("SELECT * FROM reference")]
    assert len(rows) == len(set(rows))
    assert not any("f2" in row for row in rows)
    for table, (_, references) in REFERENCES_BY_TABLE.items():
        assert column_mismatches(conn, table) == []
        for row in conn.execute(f"SELECT handle, json_data, change FROM {table}"):
            assert '"f2"' not in row["json_data"]
            assert 'Family/handle/f2"' not in row["json_data"]
            if row["change"] > 0:
                found = {(r[3], r[2]) for r in rows if r[0] == row["handle"]}
                assert found == references(json.loads(row["json_data"]))
    return text


class TestPersons:
    """Whoever belongs to the loser belongs to the winner, on both sides."""

    async def test_links_follow(self, conn):
        """The position of the family stays, and it is listed only once."""
        _add_family(conn, 1, father_handle="a", child_ref_list=[_cref("c")])
        _add_family(conn, 2, father_handle="a", child_ref_list=[_cref("c")])
        _add_person(conn, "a", families=["f2", "f3", "f1"])
        _add_person(conn, "c", parents=["f4", "f1", "f2"])
        text = await _merge(conn)
        assert _load(conn, "person", "a")["family_list"] == ["f1", "f3"]
        assert _load(conn, "person", "c")["parent_family_list"] == ["f4", "f1"]
        assert "1 Elternteile, 1 Kinder betroffen" in text
        assert "* Hans A (A) — Elternteil" in text

    @pytest.mark.parametrize("stored", [[], None, ["f3"]])
    async def test_unlisted_members_are_added(self, conn, stored):
        """The family names persons who do not list it."""
        _add_family(conn, 1)
        _add_family(
            conn, 2, father_handle="a", mother_handle="b", child_ref_list=[_cref("c")]
        )
        for handle in "abc":
            lists = {"family_list": stored, "parent_family_list": stored}
            _add_person(conn, handle, **lists)
        text = await _merge(conn)
        for handle, name in ("a", "family"), ("b", "family"), ("c", "parent_family"):
            person = _load(conn, "person", handle)
            assert person[f"{name}_list"] == [*(stored or []), "f1"]
        assert text.count("was missing in") == 3

    async def test_link_the_family_does_not_return(self, conn):
        """A person who only claims to belong to the loser loses the link."""
        _add_family(conn, 1, father_handle="a")
        _add_family(conn, 2)
        _add_person(conn, "a", families=["f2"])
        _add_person(conn, "x", families=["f2", "f3"], parents=["f2"])
        text = await _merge(conn)
        assert _load(conn, "person", "a")["family_list"] == ["f1"]
        person = _load(conn, "person", "x")
        assert (person["family_list"], person["parent_family_list"]) == (["f3"], [])
        assert "removed from family_list" in text
        assert "removed from parent_family_list" in text

    async def test_lds_ordinances(self, conn):
        """Sealings to the parents follow, in persons and in families."""
        _add_family(conn, 1, lds_ord_list=[_lds("f2")])
        _add_family(conn, 2, lds_ord_list=[_lds("f2", temple="X")])
        _add_family(conn, 3, lds_ord_list=[None, _lds("f2"), _lds("f4")])
        _add_person(conn, "x", lds_ord_list=[None, _lds("f4"), _lds("f2")])
        text = await _merge(conn)
        found = _load(conn, "person", "x")["lds_ord_list"]
        assert found == [None, _lds("f4"), _lds("f1")]
        found = _load(conn, "family", "f3")["lds_ord_list"]
        assert found == [None, _lds("f1"), _lds("f4")]
        found = _load(conn, "family", "f1")["lds_ord_list"]
        assert found == [_lds("f1"), _lds("f1", temple="X")]
        assert "* Hans X (X): lds_ord_list" in text
        assert "* Familie (F3): lds_ord_list" in text

    async def test_note_links(self, conn):
        """Links to the family move; other links stay."""
        _add_family(conn, 1)
        _add_family(conn, 2)
        note = {"_class": "Note", "handle": "n1", "gramps_id": "N1", "format": 0}
        note.update(change=0, private=False, tag_list=[])
        tags = [_link("f2", "Family"), _link("f3", "Family")]
        _store(conn, "note", {**note, "text": {"string": "x", "tags": tags}})
        text = await _merge(conn)
        tags = _load(conn, "note", "n1")["text"]["tags"]
        assert tags == [_link("f1", "Family"), _link("f3", "Family")]
        assert "* Link in note N1" in text

    async def test_uninvolved_records_are_not_written(self, conn):
        """Neither an unchanged winner nor its members are touched."""
        _add_family(conn, 1, father_handle="a")
        _add_family(conn, 2)
        _add_person(conn, "a", families=["f1"])
        await _merge(conn)
        for table in ("person", "family"):
            assert conn.execute(f"SELECT change FROM {table}").fetchone()[0] == 0


class TestParents:
    """A parent is taken over or reported, and links agree on both sides."""

    async def test_empty_place_is_filled(self, conn):
        """The mother only the loser has is kept."""
        _add_family(conn, 1, father_handle="a", mother_handle="")
        _add_family(conn, 2, father_handle="a", mother_handle="b")
        _add_person(conn, "a", families=["f1", "f2"])
        _add_person(conn, "b", families=["f2"])
        text = await _merge(conn)
        family = _load(conn, "family", "f1")
        assert (family["father_handle"], family["mother_handle"]) == ("a", "b")
        assert _load(conn, "person", "b")["family_list"] == ["f1"]
        assert "mother taken over: Hans B (B)" in text

    async def test_different_parent_is_reported(self, conn):
        """The winner keeps its father; the other one is named and unlinked."""
        _add_family(conn, 1, father_handle="a", mother_handle="b")
        _add_family(conn, 2, father_handle="x", mother_handle="b")
        _add_person(conn, "a", families=["f1"])
        _add_person(conn, "b", families=["f1", "f2"])
        _add_person(conn, "x", families=["f2", "f1", "f3"])
        text = await _merge(conn)
        assert _load(conn, "family", "f1")["father_handle"] == "a"
        assert _load(conn, "person", "x")["family_list"] == ["f3"]
        assert "Different father: kept Hans A (A), dropped Hans X (X)" in text

    @pytest.mark.parametrize("winner_mother", ["b", None])
    async def test_swapped_parents(self, conn, winner_mother):
        """The same couple is no conflict, and frel/mrel follow their parent."""
        _add_family(conn, 1, father_handle="a", mother_handle=winner_mother)
        child = {**_cref("c"), "frel": _child_type(ADOPTED)}
        _add_family(
            conn, 2, father_handle="b", mother_handle="a", child_ref_list=[child]
        )
        text = await _merge(conn)
        family = _load(conn, "family", "f1")
        assert (family["father_handle"], family["mother_handle"]) == ("a", "b")
        kept = family["child_ref_list"][0]
        assert (kept["frel"], kept["mrel"]) == (_child_type(1), _child_type(ADOPTED))
        assert "Different" not in text

    @pytest.mark.parametrize("dry_run", [True, False])
    async def test_parent_and_child_of_one_family(self, conn, dry_run):
        """Families of two generations are refused."""
        _add_family(conn, 1, father_handle="a", child_ref_list=[_cref("c")])
        _add_family(conn, 2, mother_handle="c")
        _add_person(conn, "c", families=["f2"], parents=["f1"])
        before = list(conn.iterdump())
        text = (await merge_families_tool({**IDS, "dry_run": dry_run}))[0].text
        assert text.startswith("Error: Nothing was changed")
        assert "Hans C (C)" in text and "parent and child" in text
        assert list(conn.iterdump()) == before


class TestFamilyData:
    """Data of the loser is in the winner or reported as dropped."""

    async def test_everything_is_combined(self, conn):
        """Lists, tags, privacy and unset values are taken over."""
        details = {"note_list": ["n3"], "citation_list": ["c3"]}
        details["attribute_list"] = [_attribute("x")]
        _add_family(
            conn,
            1,
            type=_rel_type(3),
            media_list=[_media_ref(ref="m1")],
            event_ref_list=[_eref("e1", FAMILY)],
            attribute_list=[_attribute("30")],
            lds_ord_list=[_lds("f1", note_list=["n5"])],
            tag_list=None,
        )
        media = [_media_ref(ref="m1", **details), _media_ref(ref="m2")]
        _add_family(
            conn,
            2,
            type=_rel_type(1),
            media_list=media,
            event_ref_list=[{**_eref("e1", FAMILY), **details}, _eref("e2", FAMILY)],
            attribute_list=[_attribute("30", note_list=["n4"]), _attribute("31")],
            lds_ord_list=[_lds("f2", note_list=["n6"], private=True)],
            tag_list=["t1"],
            citation_list=["c1"],
            note_list=["n1"],
            private=True,
            custom_field="own",
        )
        loser = _load(conn, "family", "f2")
        text = await _merge(conn)
        family = _load(conn, "family", "f1")
        names = "type media_list event_ref_list attribute_list tag_list citation_list"
        for name in f"{names} note_list private custom_field".split():
            assert family[name] == loser[name], name
        ordinance = _lds("f1", note_list=["n5", "n6"], private=True)
        assert family["lds_ord_list"] == [ordinance]
        assert "+1 Events" in text
        assert "dropped" not in text

    async def test_same_child(self, conn):
        """Details of both references are kept, an unknown relation is filled."""
        winner = {**_cref("c", ["c1"], ["n1"]), "frel": _child_type(UNKNOWN_CHILD)}
        winner["mrel"] = None
        loser = {**_cref("c", ["c2"], ["n1", "n2"]), "private": True}
        loser.update(frel=_child_type(ADOPTED), mrel=_child_type(CUSTOM_CHILD, "Ward"))
        _add_family(conn, 1, child_ref_list=[None, winner])
        _add_family(conn, 2, child_ref_list=[None, loser, _cref("d")])
        text = await _merge(conn)
        merged = {**loser, "citation_list": ["c1", "c2"]}
        children = _load(conn, "family", "f1")["child_ref_list"]
        assert children == [None, merged, _cref("d")]
        assert "+1 Kinder" in text
        assert "dropped" not in text

    async def test_conflicts_are_named(self, conn):
        """The winner keeps its values, those of the loser are listed."""
        _add_person(conn, "c", parents=["f1", "f2"])
        child = {**_cref("c"), "frel": _child_type(ADOPTED)}
        child["mrel"] = _child_type(CUSTOM_CHILD, "Ward")
        _add_family(conn, 1, child_ref_list=[_cref("c")], custom_field="own")
        _add_family(
            conn, 2, child_ref_list=[child], custom_field="new", type=_rel_type(1)
        )
        before = _load(conn, "family", "f1")
        text = await _merge(conn)
        assert _load(conn, "family", "f1") == before
        assert "Different type: kept Married, dropped Unmarried" in text
        assert "Different custom_field: kept 'own', dropped 'new'" in text
        assert "Different frel of Hans C (C): kept Birth, dropped Adopted" in text
        assert "Different mrel of Hans C (C): kept Birth, dropped Ward" in text

    async def test_unset_values_of_the_loser(self, conn):
        """Unknown values of the loser are no conflict."""
        child = {**_cref("c"), "frel": None, "mrel": _child_type(UNKNOWN_CHILD)}
        _add_family(conn, 1, child_ref_list=[_cref("c")])
        _add_family(conn, 2, child_ref_list=[child], type=_rel_type(3))
        assert "dropped" not in await _merge(conn)

    async def test_living_persons_are_hidden(self, conn, monkeypatch):
        """Neither names nor relationships of living persons are printed."""
        monkeypatch.setenv("GRAMPS_PRIVACY_MODE", "true")
        child = {**_cref("c"), "frel": _child_type(ADOPTED)}
        _add_family(conn, 1, father_handle="a", child_ref_list=[_cref("c")])
        _add_family(
            conn, 2, father_handle="x", child_ref_list=[child], type=_rel_type(1)
        )
        for handle in "ax":
            _add_person(conn, handle, families=["f1", "f2"])
        _add_person(conn, "c", parents=["f1", "f2"])
        text = await _merge(conn)
        for secret in ("Hans", "Adopted", "Unmarried"):
            assert secret not in text
        assert "dropped [Living] (X)" in text
        assert "Different frel of [Living] (C): kept [Living]" in text


async def test_null_values(conn):
    """Null lists of every record do not crash the merge."""
    lists = "child_ref event_ref media attribute lds_ord citation note tag".split()
    _add_family(conn, 1, **{f"{name}_list": None for name in lists}, type=None)
    _add_family(conn, 2, **{f"{name}_list": None for name in lists}, type=None)
    _add_person(conn, "x", lds_ord_list=[_lds("f2")], event_ref_list=None)
    await _merge(conn)


class TestRefused:
    """A merge that is not possible is explained and changes nothing."""

    @pytest.fixture(autouse=True)
    def families(self, conn):
        """Add both families and a person of the loser."""
        _add_family(conn, 1)
        _add_family(conn, 2, father_handle="a")
        _add_person(conn, "a", families=["f2"])

    @pytest.mark.parametrize("dry_run", [True, False])
    @pytest.mark.parametrize(
        "ids,message",
        [
            ({"loser_id": "F1"}, "identisch"),
            ({"loser_id": "F8"}, "Loser F8 nicht gefunden"),
            ({"winner_id": "F8"}, "Winner F8 nicht gefunden"),
            ({"winner_id": None}, "required"),
        ],
    )
    async def test_wrong_ids(self, conn, ids, message, dry_run):
        """Unknown, equal and missing IDs are refused."""
        before = list(conn.iterdump())
        text = (await merge_families_tool({**IDS, **ids, "dry_run": dry_run}))[0].text
        assert text.startswith("Error: ") and message in text
        assert list(conn.iterdump()) == before

    @pytest.mark.parametrize("data", ['{"f2"', '{"broken'])
    async def test_damaged_member(self, conn, data):
        """A person who cannot be read is named instead of left behind."""
        conn.execute("UPDATE person SET json_data=?", (data,))
        conn.commit()
        text = (await merge_families_tool(MERGE))[0].text
        assert "Nothing was changed: the data of person A is damaged" in text

    async def test_locked_database(self, conn, other):
        """Another writer blocks the merge."""
        before = list(conn.iterdump())
        other.execute("BEGIN IMMEDIATE")
        text = (await merge_families_tool(MERGE))[0].text
        assert text.startswith("Error: Nothing was changed")
        assert "locked by another program" in text
        other.execute("ROLLBACK")
        assert list(conn.iterdump()) == before

    async def test_failed_write_is_rolled_back(self, conn):
        """An error in the last statement undoes all others."""
        conn.executescript(
            "CREATE TRIGGER t BEFORE DELETE ON family "
            "BEGIN SELECT RAISE(ABORT, 'no'); END;"
        )
        before = list(conn.iterdump())
        text = (await merge_families_tool(MERGE))[0].text
        assert text.startswith("Error: Nothing was changed")
        assert list(conn.iterdump()) == before


async def test_other_backends_are_refused():
    """Gramps Web gets no request, because the merge would lose data there."""
    client = GrampsWebAPIClient()
    text = (await merge_families_tool.__wrapped__(client, MERGE))[0].text
    await client.close()
    assert "require the SQLite backend" in text


@pytest.mark.parametrize("seed", range(25))
async def test_random_families(conn, seed):
    """Links agree on both sides, whatever the lists said before."""
    rng = random.Random(seed)
    people = "abcdef"

    def pick(names, most):
        return rng.sample(names, rng.randint(0, most))

    members = set()
    for number in (1, 2):
        parents = [rng.choice([None, *"abc"]), rng.choice([None, *"abc"])]
        children = pick("def", 3)
        refs = [
            {**_cref(c, pick(["c1", "c2"], 2)), "frel": _child_type(rng.randint(0, 6))}
            for c in children
        ]
        if number == 2:
            members = {*parents, *children}
        _add_family(
            conn,
            number,
            father_handle=parents[0],
            mother_handle=parents[1],
            child_ref_list=refs,
            event_ref_list=[_eref(e, FAMILY) for e in pick(["e1", "e2"], 2)],
        )
    for handle in people:
        lists = [pick(["f1", "f2", "f3"], 3) for _ in range(2)]
        _add_person(conn, handle, *lists, lds_ord_list=[_lds(rng.choice(["f1", "f2"]))])
    old = {n: _load(conn, "family", f"f{n}") for n in (1, 2)}
    # Reason: one-sided links between the winner and other persons are not part
    # of this merge.
    involved = [
        handle
        for handle in people
        if handle in members or '"f2"' in json.dumps(_load(conn, "person", handle))
    ]

    text = await _merge(conn)

    family = _load(conn, "family", "f1")
    parents = {family["father_handle"], family["mother_handle"]}
    children = [ref["ref"] for ref in family["child_ref_list"]]
    assert len(children) == len(set(children))
    for number in (1, 2):
        for role in ("father_handle", "mother_handle"):
            handle = old[number][role]
            assert (
                handle is None
                or handle in parents
                or (number == 2 and f"dropped Hans {handle.upper()}" in text)
            )
        assert {ref["ref"] for ref in old[number]["child_ref_list"]} <= set(children)
    for handle in involved:
        person = _load(conn, "person", handle)
        for name, group in ("family_list", parents), ("parent_family_list", children):
            assert person[name].count("f1") == (handle in group), (handle, name)


class TestSharedRules:
    """Fixes in the modules that all merge tools share."""

    async def test_damaged_note(self, conn):
        """A note that cannot be read is named."""
        _add_family(conn, 1)
        _add_family(conn, 2)
        note = {"handle": "n1", "gramps_id": "N1", "format": 0, "change": 0}
        _store(conn, "note", {**note, "private": False})
        data = '{"x": "gramps://Family/handle/f2"'
        conn.execute("UPDATE note SET json_data=?", (data,))
        conn.commit()
        text = (await merge_families_tool(MERGE))[0].text
        assert text.startswith(
            "Error: Nothing was changed: the data of note N1 is damaged"
        )

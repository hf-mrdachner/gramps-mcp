"""
Tests for the birth and death lines of every tool that shows them (issue #75).

The stored positions birth_ref_index and death_ref_index can be wrong. Each test
runs on a fresh copy of the synthetic database, in which John (I0001, 15 June
1950 - 1 March 2020) is deceased, and Jane (I0002, 30 November 1952, here born
in Secretville) and their child James (I0003) are living.
"""

import json
import sqlite3

import pytest

from gramps_mcp._gramps_db import GrampsXmlDB, _parse_xml
from gramps_mcp._vital_events import own_birth_and_death
from gramps_mcp.direct_client import GrampsDirectClient
from gramps_mcp.handlers.family_detail_handler import format_family_detail
from gramps_mcp.handlers.person_detail_handler import format_person_detail
from gramps_mcp.handlers.person_handler import format_person
from gramps_mcp.models.api_calls import ApiCalls
from gramps_mcp.tools import analysis
from gramps_mcp.tools import search_basic as basic
from gramps_mcp.tools import search_details as details
from gramps_mcp.tools.wikitree_export import prepare_biography_tool

from .conftest import _reset_client_singletons
from .conftest_sqlite import _eref, write_fixture_db

FATHER = 11  # Gramps role code

# Every place that shows the birth and death of John
PLACES = {
    "get_person": (details.get_person_tool, {"gramps_id": "I0001"}),
    "get_person_spouse": (details.get_person_tool, {"gramps_id": "I0002"}),
    "get_person_parent": (details.get_person_tool, {"gramps_id": "I0003"}),
    "get_family": (details.get_family_tool, {"gramps_id": "F0001"}),
    "find_person": (
        basic.find_type_tool,
        {"type": "person", "gql": 'gramps_id="I0001"'},
    ),
    "ancestors": (analysis.get_ancestors_tool, {"gramps_id": "I0003"}),
    "descendants": (analysis.get_descendants_tool, {"gramps_id": "I0040"}),
    "biography": (prepare_biography_tool, {"gramps_id": "I0001"}),
}


def _change(path, table, handle, **changes):
    """Merge changes into the JSON of one object."""
    conn = sqlite3.connect(path)
    with conn:
        row = conn.execute(
            f"SELECT json_data FROM {table} WHERE handle=?", (handle,)
        ).fetchone()
        conn.execute(
            f"UPDATE {table} SET json_data=? WHERE handle=?",
            (json.dumps({**json.loads(row[0]), **changes}), handle),
        )
    conn.close()


def _copy(path, table, source, handle, gramps_id, **changes):
    """Insert a changed copy of an object."""
    conn = sqlite3.connect(path)
    with conn:
        conn.execute(f"CREATE TEMP TABLE t AS SELECT * FROM {table}")
        conn.execute("DELETE FROM t WHERE handle<>?", (source,))
        data = json.loads(conn.execute("SELECT json_data FROM t").fetchone()[0])
        data.update(handle=handle, gramps_id=gramps_id, **changes)
        conn.execute(
            "UPDATE t SET handle=?, gramps_id=?, json_data=?",
            (handle, gramps_id, json.dumps(data)),
        )
        conn.execute(f"INSERT INTO {table} SELECT * FROM t")
    conn.close()


@pytest.fixture
def tree(tmp_path, monkeypatch):
    """Path of a database in which John also has a parent (I0040)."""
    path = tmp_path / "sqlite.db"
    write_fixture_db(path)
    name = {"_class": "PlaceName", "value": "Secretville", "lang": ""}
    _copy(
        path,
        "place",
        "h_pl_berlin",
        "h_pl_secret",
        "P0009",
        title="Secretville",
        name=name,
    )
    _change(path, "event", "h_ev_birth_jane", place="h_pl_secret")
    _copy(
        path,
        "person",
        "h_pe_john",
        "h_pe_grandpa",
        "I0040",
        event_ref_list=[],
        birth_ref_index=-1,
        death_ref_index=-1,
        family_list=["h_fa_grandpa"],
        person_ref_list=[],
    )
    _copy(
        path,
        "family",
        "h_fa_smith",
        "h_fa_grandpa",
        "F0040",
        father_handle="h_pe_grandpa",
        mother_handle=None,
        event_ref_list=[],
        child_ref_list=[{"ref": "h_pe_john"}],
    )
    _reset_client_singletons()
    monkeypatch.setenv("GRAMPS_DB_PATH", str(path))
    monkeypatch.setenv("GRAMPS_PRIVACY_MODE", "false")
    yield path
    _reset_client_singletons()


async def _show(place):
    """Return what a tool prints, up to the timeline (which has own checks)."""
    tool, args = PLACES[place]
    text = (await tool(dict(args)))[0].text
    assert "John Robert" in text, text
    return text.split("TIMELINE")[0]


@pytest.mark.parametrize("private", ["true", "false"])
@pytest.mark.parametrize("place", PLACES)
async def test_birth_of_a_child_is_not_the_fathers(tree, monkeypatch, place, private):
    """The scenario of the issue: linked with the role Father, index on it."""
    monkeypatch.setenv("GRAMPS_PRIVACY_MODE", private)
    _change(
        tree,
        "person",
        "h_pe_john",
        birth_ref_index=0,
        death_ref_index=1,
        event_ref_list=[_eref("h_ev_birth_jane", FATHER), _eref("h_ev_death_john")],
    )
    text = await _show(place)
    if private == "false":  # leave out Jane, whose own birth it is
        only_john = place == "get_person_spouse"
        text = "\n".join(
            line
            for line in text.splitlines()
            if ("John Robert" in line if only_john else "Jane" not in line)
        )
    assert "1952" not in text and "Secretville" not in text, text
    assert "2020" in text, text


@pytest.mark.parametrize("place", PLACES)
async def test_wrong_positions_do_not_hide_the_own_events(tree, place):
    """Both positions point to an event of the other kind."""
    _change(tree, "person", "h_pe_john", birth_ref_index=1, death_ref_index=0)
    text = await _show(place)
    if place not in ("ancestors", "descendants", "biography"):
        born, died = text.index("15 June 1950"), text.index("01 March 2020")
    else:
        born, died = text.index("1950"), text.index("2020")
    assert born < died, text


@pytest.mark.parametrize("place", PLACES)
async def test_event_shared_with_a_living_person_is_hidden(tree, monkeypatch, place):
    """Lines go through the privacy filter even if the event is the own one."""
    monkeypatch.setenv("GRAMPS_PRIVACY_MODE", "true")
    _change(
        tree,
        "person",
        "h_pe_john",
        birth_ref_index=0,
        death_ref_index=1,
        event_ref_list=[_eref("h_ev_birth_jane"), _eref("h_ev_death_john")],
    )
    text = await _show(place)
    assert "1952" not in text and "Secretville" not in text, text
    assert "2020" in text, text


@pytest.mark.parametrize("index", [-1, None, 7, 0])
@pytest.mark.parametrize("place", PLACES)
async def test_unusable_positions_and_null_entries(tree, place, index):
    """Position 0 is a null entry here."""
    _change(
        tree,
        "person",
        "h_pe_john",
        birth_ref_index=index,
        death_ref_index=index,
        event_ref_list=[None, _eref("h_ev_birth_john"), _eref("h_ev_death_john")],
    )
    text = await _show(place)
    assert "1950" in text and "2020" in text, text


@pytest.mark.parametrize("place", PLACES)
async def test_missing_reference_list(tree, place):
    _change(tree, "person", "h_pe_john", event_ref_list=None)
    text = await _show(place)
    assert "1950" not in text and "2020" not in text, text


async def test_missing_event_does_not_shift_the_positions(tree):
    """extended.events leaves out events that do not exist."""
    _change(
        tree,
        "person",
        "h_pe_john",
        birth_ref_index=1,
        death_ref_index=2,
        event_ref_list=[
            _eref("gone"),
            _eref("h_ev_birth_john"),
            _eref("h_ev_death_john"),
        ],
    )
    text = await _show("get_person")
    assert "Born: 15 June 1950 - " in text, text
    assert "Died: about 01 March 2020 (estimated) - " in text, text


async def test_burial_is_not_shown_as_death_on_sqlite(tree):
    _change(
        tree,
        "event",
        "h_ev_death_john",
        type={"_class": "EventType", "value": 19, "string": ""},
    )
    assert "Died:" not in await _show("get_person")


def _custom(handle, name):
    """Reference an event with a custom role."""
    role = {"_class": "EventRoleType", "value": 0, "string": name}
    return {**_eref(handle), "role": role}


@pytest.mark.parametrize("private", ["true", "false"])
@pytest.mark.parametrize(
    "ref,born_line",
    [
        (_eref("h_ev_birth_john", 14), True),  # Child
        (_eref("h_ev_birth_john", 15), True),  # Multiple birth
        # May mean midwife: the biography keeps it, the Born line does not
        (_custom("h_ev_birth_john", "Kind"), False),
    ],
)
async def test_birth_without_the_role_primary(
    tree, monkeypatch, ref, born_line, private
):
    monkeypatch.setenv("GRAMPS_PRIVACY_MODE", private)
    _change(tree, "person", "h_pe_john", event_ref_list=[ref, _eref("h_ev_death_john")])
    assert "was born on 15 June 1950" in await _show("biography")
    assert ("Born: 15 June 1950" in await _show("get_person")) is born_line
    assert ("1950" in await _show("ancestors")) is born_line


@pytest.mark.parametrize(
    "ref", [_eref("h_ev_birth_jane", 15), _custom("h_ev_birth_jane", "Hebamme")]
)
async def test_fallback_goes_through_the_privacy_filter(tree, monkeypatch, ref):
    monkeypatch.setenv("GRAMPS_PRIVACY_MODE", "true")
    _change(tree, "person", "h_pe_john", event_ref_list=[ref, _eref("h_ev_death_john")])
    for place in PLACES:
        text = await _show(place)
        assert "1952" not in text and "Secretville" not in text, text


@pytest.mark.parametrize("role", [2, 7, 10, 11, 12, 13])
async def test_biography_leaves_out_births_of_others(tree, role):
    _change(
        tree, "person", "h_pe_john", event_ref_list=[_eref("h_ev_birth_jane", role)]
    )
    assert "born" not in await _show("biography")


async def test_primary_birth_excludes_the_fallback(tree):
    refs = [_custom("h_ev_birth_jane", "Hebamme"), _eref("h_ev_birth_john")]
    _change(tree, "person", "h_pe_john", event_ref_list=refs)
    text = await _show("biography")
    assert "1950" in text and "1952" not in text, text


@pytest.mark.parametrize("first", [None, _eref("gone", FATHER)])
async def test_events_line_keeps_the_roles(tree, first):
    refs = [first, _eref("h_ev_birth_jane", FATHER), _eref("h_ev_death_john")]
    _change(tree, "person", "h_pe_john", event_ref_list=refs)
    text = await _show("find_person")
    assert "Events: Birth, Father (E0003), Death, Primary (E0002)\n" in text, text


# ---------------------------------------------------------------------------
# Selection rule
# ---------------------------------------------------------------------------


def _select(refs, birth=-1, death=-1, **fields):
    """Return the handles chosen for a list of (type, role) references."""
    events = {f"e{i}": {"handle": f"e{i}", "type": r[0]} for i, r in enumerate(refs)}
    person = {
        "birth_ref_index": birth,
        "death_ref_index": death,
        "event_ref_list": [{"ref": f"e{i}", "role": r[1]} for i, r in enumerate(refs)],
        **fields,
    }
    chosen = own_birth_and_death(person, events.get)
    return tuple(event and event["handle"] for event in chosen)


def test_position_decides_between_several_own_events():
    refs = [
        ("Birth", "Primary"),
        ("Birth", "Primary"),
        ("Death", "Primary"),
        ("Death", "Primary"),
    ]
    assert _select(refs, 1, 3) == ("e1", "e3")
    assert _select(refs, -1, 9) == ("e0", "e2")


def test_other_types_and_roles_are_never_chosen():
    refs = [
        ("Baptism", "Primary"),
        ("Burial", "Primary"),
        ("Birth", "Witness"),
        ("Death", "Informant"),
    ]
    for index in range(4):
        assert _select(refs, index, index) == (None, None)


def test_raw_gramps_types_are_understood():
    refs = [
        ({"value": 12, "string": ""}, {"value": 1, "string": ""}),
        ({"value": 13, "string": ""}, {"value": 1, "string": ""}),
    ]
    assert _select(refs) == ("e0", "e1")


# ---------------------------------------------------------------------------
# XML and Web backend
# ---------------------------------------------------------------------------

_XML = """<database xmlns="http://gramps-project.org/xml/1.7.1/">
<events>
 <event handle="b" id="E1"><type>Burial</type><dateval val="1900-01-09"/></event>
 <event handle="d" id="E2"><type>Death</type><dateval val="1900-01-05"/></event>
</events>
<people><person handle="p" id="I1"><gender>M</gender>
 <name type="Birth Name"><first>Karl</first><surname>Muster</surname></name>
 %s</person></people></database>"""
_BURIAL = '<eventref hlink="b" role="Primary"/>'
_DEATH = '<eventref hlink="d" role="Primary"/>'


@pytest.mark.parametrize(
    "refs,shown",
    [
        # As before: the XML backend shows a burial if there is no death
        (_BURIAL, "09 January 1900"),
        (_BURIAL + _DEATH, "05 January 1900"),
    ],
)
async def test_burial_on_the_xml_backend(monkeypatch, refs, shown):
    monkeypatch.setenv("GRAMPS_PRIVACY_MODE", "true")
    client = object.__new__(GrampsDirectClient)
    client._db = _parse_xml((_XML % refs).encode(), "test")
    assert isinstance(client._db, GrampsXmlDB)
    for show in (format_person, format_person_detail):
        assert f"Died: {shown} - " in await show(client, "t", "p")


class _Web:
    """Answers like Gramps Web: a deceased father and his living child's birth."""

    def __init__(self, role):
        self.event = {
            "handle": "e",
            "gramps_id": "E1",
            "type": "Birth",
            "place": "",
            "date": {"dateval": [30, 11, 1952, False]},
        }
        self.father = {
            "handle": "f",
            "gramps_id": "I1",
            "birth_ref_index": 0,
            "event_ref_list": [{"ref": "e", "role": role}],
        }
        self.child = {
            "handle": "c",
            "event_ref_list": [{"ref": "e", "role": "Primary"}],
        }

    async def make_api_call(self, api_call, params=None, tree_id="", handle=""):
        if api_call is ApiCalls.GET_LIVING:
            return {"living": handle == "c"}
        if api_call is ApiCalls.GET_PERSON:
            return {**self.father, "extended": {"events": [self.event]}}
        if api_call is ApiCalls.GET_EVENT:
            backlinks = {"person": [self.father, self.child]}
            return {**self.event, "extended": {"backlinks": backlinks}}
        return []


@pytest.mark.parametrize("private", ["true", "false"])
@pytest.mark.parametrize("show", [format_person, format_person_detail])
async def test_web_backend(monkeypatch, show, private):
    monkeypatch.setenv("GRAMPS_PRIVACY_MODE", private)
    text = await show(_Web("Father"), "t", "f")
    assert "I1" in text and "Born:" not in text
    text = await show(_Web("Primary"), "t", "f")
    shown = "[Living]" if private == "true" else "30 November 1952"
    assert f"Born: {shown} - " in text


class _WebFamily(_Web):
    """The same father and child as a family; counts the living checks."""

    def __init__(self):
        super().__init__("Primary")
        self.checks = []

    async def make_api_call(self, api_call, params=None, tree_id="", handle=""):
        if api_call is ApiCalls.GET_LIVING:
            self.checks.append(handle)
        if api_call is ApiCalls.GET_FAMILY:
            return {"extended": {"father": self.father, "children": [self.child]}}
        if api_call is ApiCalls.GET_PERSON and handle == "c":
            return {**self.child, "extended": {"events": [self.event]}}
        return await super().make_api_call(api_call, params, tree_id, handle)


async def test_web_living_checks_are_shared(monkeypatch):
    monkeypatch.setenv("GRAMPS_PRIVACY_MODE", "true")
    client = _WebFamily()
    text = await format_family_detail(client, "t", "x")
    assert "1952" not in text
    # Once for the name and once for everything else
    assert sorted(client.checks) == ["c", "c", "f", "f"]

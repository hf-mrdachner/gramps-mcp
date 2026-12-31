"""
Tests for twins who share one birth event, linked with the role Multiple birth.

John (I0001) is deceased. The living Jane (I0002) is his twin here, born on
30 November 1952 in Secretville (issue #75).
"""

import datetime

import pytest

from gramps_mcp._living import MAX_AGE, _is_living_local
from gramps_mcp._privacy_local import _OwnerIndex
from gramps_mcp.tools import search_details as details

from .conftest import _reset_client_singletons
from .conftest_sqlite import _eref
from .test_vital_events import PLACES, _change, tree  # noqa: F401 - fixture

PRIMARY, FATHER, CHILD, MULTIPLE = 1, 11, 14, 15
ROLE_NAMES = {PRIMARY: "Primary", CHILD: "Child", MULTIPLE: "Multiple birth"}
SHOWN = {
    **PLACES,
    "get_event": (details.get_event_tool, {"gramps_id": "E0003"}),
}
# (John's role, Jane's role)
ROLES = [
    (PRIMARY, MULTIPLE),
    (CHILD, MULTIPLE),
    (MULTIPLE, MULTIPLE),
    (MULTIPLE, PRIMARY),
]

_XML = """<database xmlns="http://gramps-project.org/xml/1.7.1/">
<events>
 <event handle="b" id="E0003"><type>Birth</type><dateval val="1952-11-30"/>
  <place hlink="s"/></event>
 <event handle="d" id="E0002"><type>Death</type><dateval val="2020-03-01"/></event>
</events>
<people>
 <person handle="john" id="I0001"><gender>M</gender>
  <name type="Birth Name"><first>John Robert</first><surname>Smith</surname></name>
  <eventref hlink="b" role="{john}"/><eventref hlink="d" role="Primary"/>
  <childof hlink="f0"/><parentin hlink="f1"/></person>
 <person handle="jane" id="I0002"><gender>F</gender>
  <name type="Birth Name"><first>Jane</first><surname>Doe</surname></name>
  <eventref hlink="b" role="{jane}"/><parentin hlink="f1"/></person>
 <person handle="james" id="I0003"><gender>M</gender>
  <name type="Birth Name"><first>James</first><surname>Smith</surname></name>
  <childof hlink="f1"/></person>
 <person handle="old" id="I0040"><gender>M</gender>
  <name type="Birth Name"><first>Opa</first><surname>Smith</surname></name>
  <parentin hlink="f0"/></person>
</people>
<families>
 <family handle="f1" id="F0001"><father hlink="john"/><mother hlink="jane"/>
  <childref hlink="james"/></family>
 <family handle="f0" id="F0040"><father hlink="old"/><childref hlink="john"/></family>
</families>
<places><placeobj handle="s" id="P0009" type="City"><ptitle>Secretville</ptitle>
 <pname value="Secretville"/></placeobj></places>
</database>"""


async def _text(place):
    """Return the complete output of a tool, which must not be an error."""
    tool, args = SHOWN[place]
    text = (await tool(dict(args)))[0].text
    assert not text.startswith(("Error", "Unexpected")), text
    assert ("E0003" if place == "get_event" else "John Robert") in text, text
    return text


async def _check(monkeypatch, place):
    """The birth is hidden in privacy mode, and visible without it."""
    monkeypatch.setenv("GRAMPS_PRIVACY_MODE", "true")
    text = await _text(place)
    assert "1952" not in text and "Secretville" not in text, text
    monkeypatch.setenv("GRAMPS_PRIVACY_MODE", "false")
    assert "1952" in await _text(place)


@pytest.mark.parametrize("john,jane", ROLES)
@pytest.mark.parametrize("place", SHOWN)
async def test_shared_birth_is_hidden_on_sqlite(
    tree, monkeypatch, place, john, jane  # noqa: F811
):
    refs = [_eref("h_ev_birth_jane", john), _eref("h_ev_death_john")]
    _change(tree, "person", "h_pe_john", event_ref_list=refs)
    refs = [_eref("h_ev_birth_jane", jane)]
    _change(tree, "person", "h_pe_jane", event_ref_list=refs)
    await _check(monkeypatch, place)


@pytest.mark.parametrize("john,jane", ROLES)
@pytest.mark.parametrize("place", [p for p in SHOWN if p != "biography"])
async def test_shared_birth_is_hidden_on_xml(tmp_path, monkeypatch, place, john, jane):
    """The biography is not available on this backend."""
    path = tmp_path / "tree.gramps"
    xml = _XML.format(john=ROLE_NAMES[john], jane=ROLE_NAMES[jane])
    path.write_text(xml, encoding="utf-8")
    _reset_client_singletons()
    monkeypatch.setenv("GRAMPS_DB_PATH", str(path))
    try:
        await _check(monkeypatch, place)
    finally:
        _reset_client_singletons()


_LIMIT = datetime.date.today().year - MAX_AGE


@pytest.mark.parametrize(
    "links,living",
    [
        ([(MULTIPLE, 12, _LIMIT + 1)], True),
        ([(MULTIPLE, 12, _LIMIT)], False),
        ([(MULTIPLE, 12, 0)], True),  # date unknown
        # The latest birth counts, in any order
        ([(MULTIPLE, 12, 1800), (CHILD, 12, 1960)], True),
        ([(CHILD, 12, 1800), (MULTIPLE, 12, 1960)], True),
        # An own Primary birth decides alone
        ([(MULTIPLE, 12, 1800), (PRIMARY, 12, 1960)], True),
        # The role says nothing at other events (baptism, death)
        ([(MULTIPLE, 15, 1800)], True),
        ([(MULTIPLE, 13, 1800)], True),
        ([(FATHER, 12, 1800)], True),
    ],
)
def test_living_status_of_a_twin(links, living):
    """Only a birth over 120 years ago makes somebody deceased."""
    events, refs = {}, []
    for number, (role, event_type, year) in enumerate(links):
        events[f"e{number}"] = {
            "handle": f"e{number}",
            "type": {"value": event_type, "string": ""},
            "date": {"dateval": [0, 0, year, False]},
        }
        refs.append(_eref(f"e{number}", role))
    person = {"handle": "p", "event_ref_list": refs}
    tree_data = {"person": [person], "family": [], "event": list(events.values())}
    assert _is_living_local(person, events.get) is living
    # A birth year never comes from the evidence of relatives and other events
    index = _OwnerIndex(lambda table: tree_data[table])
    assert "p" not in index.cleared

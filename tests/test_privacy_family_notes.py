"""
Notes on families with a living child in privacy mode (issue #106).

Intended behaviour: only the partners decide whether the note of a family is
hidden. With deceased or unrecorded parents it stays visible, even if it is about
a living child. Every tool that can return the note must treat it alike.
"""

import json
import sqlite3

import pytest

from gramps_mcp.models.api_calls import ApiCalls
from gramps_mcp.privacy import PrivacyFilter
from gramps_mcp.tools import search_basic as basic
from gramps_mcp.tools import search_details as details
from gramps_mcp.tools._visible_hits import WITHHELD_NOTICE

from .conftest import _reset_client_singletons
from .conftest_sqlite import _cref, _eref, _name, write_fixture_db

# Handle: (event type as in XML, as in SQLite, year); the others are living.
PERSONS = {
    "father": ("Death", 13, 2001),
    "mother": ("Death", 13, 2005),
    "living_mother": ("Birth", 12, 1950),
    "child": ("Birth", 12, 1980),
}
# Each family has the living child and one note.
FAMILIES = {
    "deceased": ("father", "mother"),
    "unrecorded": (None, None),
    "living": ("father", "living_mother"),
}
VISIBLE = ["deceased", "unrecorded"]


def _text(family):
    """Return the text of the family's note."""
    return f"Child of {family} parents"


def _write_xml(path):
    """Write the tree as a .gramps file."""
    events = people = families = notes = ""
    for handle, (kind, _, year) in PERSONS.items():
        events += (
            f'<event handle="e_{handle}" id="E_{handle}"><type>{kind}</type>'
            f'<dateval val="{year}"/></event>'
        )
        people += (
            f'<person handle="{handle}" id="I_{handle}"><gender>U</gender>'
            f'<name type="Birth Name"><first>{handle}</first></name>'
            f'<eventref hlink="e_{handle}" role="Primary"/></person>'
        )
    for family, partners in FAMILIES.items():
        links = "".join(
            f'<{tag} hlink="{handle}"/>'
            for tag, handle in zip(("father", "mother"), partners)
            if handle
        )
        families += (
            f'<family handle="f_{family}" id="F_{family}"><rel type="Married"/>'
            f'{links}<childref hlink="child"/><noteref hlink="n_{family}"/></family>'
        )
        notes += (
            f'<note handle="n_{family}" id="N_{family}" type="General">'
            f"<text>{_text(family)}</text></note>"
        )
    path.write_text(
        '<database xmlns="http://gramps-project.org/xml/1.7.2/">'
        f"<events>{events}</events><people>{people}</people>"
        f"<families>{families}</families><notes>{notes}</notes></database>",
        encoding="utf-8",
    )


def _write_sqlite(path):
    """Write the same tree as a Gramps SQLite database."""
    write_fixture_db(path)
    objects = []
    for handle, (_, kind, year) in PERSONS.items():
        event = {
            "handle": f"e_{handle}",
            "gramps_id": f"E_{handle}",
            "type": {"_class": "EventType", "value": kind, "string": ""},
            "date": {"_class": "Date", "dateval": [0, 0, year, False]},
        }
        person = {
            "handle": handle,
            "gramps_id": f"I_{handle}",
            "gender": 2,
            "primary_name": _name(handle, ""),
            "event_ref_list": [_eref(f"e_{handle}")],
        }
        objects += [("event", event), ("person", person)]
    for family, (father, mother) in FAMILIES.items():
        record = {
            "handle": f"f_{family}",
            "gramps_id": f"F_{family}",
            "father_handle": father,
            "mother_handle": mother,
            "child_ref_list": [_cref("child")],
            "type": {"_class": "FamilyRelType", "value": 0, "string": ""},
            "event_ref_list": [],
            "note_list": [f"n_{family}"],
        }
        note = {
            "handle": f"n_{family}",
            "gramps_id": f"N_{family}",
            "text": {"_class": "StyledText", "string": _text(family), "tags": []},
            "type": {"_class": "NoteType", "value": 1, "string": ""},
        }
        objects += [("family", record), ("note", note)]
    conn = sqlite3.connect(path)
    with conn:
        for table, obj in objects:
            conn.execute(
                f"INSERT INTO {table} (handle, gramps_id, json_data) VALUES (?, ?, ?)",
                (
                    obj["handle"],
                    obj["gramps_id"],
                    json.dumps({"_class": table.title(), **obj}),
                ),
            )
    conn.close()


@pytest.fixture(params=["sqlite", "xml"])
def tree(request, tmp_path, monkeypatch):
    """Open the tree with one of the local backends, privacy mode on."""
    path = tmp_path / {"sqlite": "sqlite.db", "xml": "tree.gramps"}[request.param]
    {"sqlite": _write_sqlite, "xml": _write_xml}[request.param](path)
    _reset_client_singletons()
    monkeypatch.setenv("GRAMPS_DB_PATH", str(path))
    monkeypatch.setenv("GRAMPS_PRIVACY_MODE", "true")
    yield
    _reset_client_singletons()


# Every way to read the text of the note: (tool, arguments for a family)
DETAILS = {
    "get_note": (details.get_note_tool, lambda f: {"gramps_id": f"N_{f}"}),
    "get_family": (details.get_family_tool, lambda f: {"gramps_id": f"F_{f}"}),
    "get_type": (
        details.get_type_tool,
        lambda f: {"type": "family", "gramps_id": f"F_{f}"},
    ),
}
SEARCHES = {
    "find_type_id": (
        basic.find_type_tool,
        lambda f: {"type": "note", "gql": f'gramps_id="N_{f}"'},
    ),
    "find_type_text": (
        basic.find_type_tool,
        lambda f: {"type": "note", "gql": f'text.string~"{_text(f)}"'},
    ),
    "find_anything": (basic.find_anything_tool, lambda f: {"query": _text(f)}),
}
PATHS = {**DETAILS, **SEARCHES}


async def _read(path, family):
    """Return the answer of one tool for the note of a family."""
    tool, arguments = PATHS[path]
    return (await tool(arguments(family)))[0].text


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize("family", VISIBLE)
async def test_living_child_does_not_hide_the_note(tree, path, family):
    answer = await _read(path, family)
    assert _text(family) in answer
    assert WITHHELD_NOTICE not in answer


@pytest.mark.parametrize("path", PATHS)
async def test_living_partner_hides_the_note(tree, monkeypatch, path):
    answer = await _read(path, "living")
    assert _text("living") not in answer
    if path in SEARCHES:
        assert answer == WITHHELD_NOTICE
    else:
        assert "[Living]" in answer
    monkeypatch.setenv("GRAMPS_PRIVACY_MODE", "false")
    assert _text("living") in await _read(path, "living")


@pytest.mark.parametrize("family", FAMILIES)
async def test_child_is_living_and_family_search_shows_no_text(tree, family):
    """The child must count as living, or the tests above would prove nothing."""
    children = (await _read("get_family", family)).split("CHILDREN:\n")[1]
    assert children.startswith("- [Living]") and "I_child" in children
    query = {"type": "family", "gql": f'gramps_id="F_{family}"'}
    answer = (await basic.find_type_tool(query))[0].text
    assert f"Attached notes: N_{family}" in answer and _text(family) not in answer


class _Web:
    """Answers like Gramps Web for the note of one family."""

    def __init__(self, family):
        father, mother = FAMILIES[family]
        self.family = {
            "father_handle": father,
            "mother_handle": mother,
            "child_ref_list": [{"ref": "child"}],
        }

    async def make_api_call(self, api_call, params=None, tree_id="", **url_params):
        if api_call == ApiCalls.GET_LIVING:
            return {"living": url_params["handle"] in ("living_mother", "child")}
        assert api_call == ApiCalls.GET_NOTE
        return {"extended": {"backlinks": {"family": [self.family]}}}


@pytest.mark.parametrize("family", FAMILIES)
async def test_web_backend_decides_alike(monkeypatch, family):
    """Gramps Web has its own implementation of the check."""
    monkeypatch.setenv("GRAMPS_PRIVACY_MODE", "true")
    hidden = await PrivacyFilter(_Web(family), "t").note_hidden("n")
    assert hidden is (family not in VISIBLE)

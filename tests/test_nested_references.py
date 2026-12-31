"""
Notes and citations on nested data such as names and attributes (issue #74).

The same synthetic tree is written as Gramps XML and as SQLite, with one note and
one citation at every place inside a person, family or event where the Gramps DTD
allows them. Both backends must hide, show and link them in the same way.
"""

import json
import sqlite3
from xml.sax.saxutils import quoteattr

import pytest

from gramps_mcp.direct_client import _load_gpkg
from gramps_mcp.tools import search_basic as basic
from gramps_mcp.tools import search_details as details

from .conftest import _reset_client_singletons
from .conftest_sqlite import _cref, _eref, _name, write_fixture_db

# Every element inside each object type that may hold a <noteref>
SLOTS = {
    "person": (
        "own",
        "name",
        "altname",
        "eventref",
        "eventref_attribute",
        "lds_ord",
        "objref",
        "objref_attribute",
        "address",
        "attribute",
        "personref",
    ),
    "family": (
        "own",
        "eventref",
        "eventref_attribute",
        "lds_ord",
        "objref",
        "objref_attribute",
        "childref",
        "attribute",
    ),
    "event": ("own", "objref", "objref_attribute", "attribute"),
}
CASES = [f"{table}_{slot}" for table, slots in SLOTS.items() for slot in slots]
# Born 1980 or 1850, both without a death event
OWNERS = {"living": ("1", 1980), "dead": ("2", 1850)}


def _tag(name, content="", **attributes):
    """Return one XML element."""
    attrs = "".join(f" {k}={quoteattr(v)}" for k, v in attributes.items())
    return f"<{name}{attrs}>{content}</{name}>"


def _owner_xml(owner):
    """Return the XML of a person with a family and a birth: {section: xml}."""
    number, year = OWNERS[owner]

    def refs(slot):
        key = f"{owner}_{slot}"
        return _tag("noteref", hlink=f"n_{key}") + _tag("citationref", hlink=f"c_{key}")

    def attribute(slot):
        return _tag("attribute", refs(slot), type="Hobby", value="x")

    def shared(table):
        """Elements that persons and families have in common."""
        return (
            _tag("lds_ord", refs(f"{table}_lds_ord"), type="baptism")
            + media(table)
            + attribute(f"{table}_attribute")
            + refs(f"{table}_own")
        )

    def media(table):
        inner = attribute(f"{table}_objref_attribute") + refs(f"{table}_objref")
        return _tag("objref", inner, hlink="h_me_photo")

    def event_ref(table, handle, role):
        inner = attribute(f"{table}_eventref_attribute") + refs(f"{table}_eventref")
        return _tag("eventref", inner, hlink=handle, role=role)

    def name(slot, first, **attributes):
        content = _tag("first", first) + _tag("surname", "Muster")
        return _tag("name", content + refs(slot), **attributes)

    birth, marriage = f"birth_{owner}", f"marriage_{owner}"
    person = (
        _tag("gender", "M")
        + name("person_name", "Karl", type="Birth Name")
        + name("person_altname", "Carlo", type="Married Name", alt="1")
        + event_ref("person", birth, "Primary")
        + _tag("address", _tag("city", "Musterstadt") + refs("person_address"))
        + _tag("parentin", hlink=f"family_{owner}")
        + _tag("personref", refs("person_personref"), hlink="helper", rel="Godfather")
        + shared("person")
    )
    family = (
        _tag("rel", type="Married")
        + _tag("father", hlink=f"person_{owner}")
        + event_ref("family", marriage, "Family")
        + _tag("childref", refs("family_childref"), hlink="helper")
        + shared("family")
    )
    event = (
        _tag("type", "Birth")
        + _tag("dateval", val=str(year))
        + attribute("event_attribute")
        + refs("event_own")
        + media("event")
    )
    return {
        "events": _tag("event", event, handle=birth, id=f"E10{number}")
        + _tag("event", _tag("type", "Marriage"), handle=marriage, id=f"E20{number}"),
        "people": _tag("person", person, handle=f"person_{owner}", id=f"I10{number}"),
        "families": _tag("family", family, handle=f"family_{owner}", id=f"F10{number}"),
    }


def _write_xml(path):
    """Write the tree as a .gramps file."""
    parts = [_owner_xml(owner) for owner in OWNERS]
    helper = _tag("person", _tag("gender", "U"), handle="helper", id="I900")
    sections = {
        name: "".join(part[name] for part in parts)
        for name in ("events", "people", "families")
    }
    sections["people"] += helper
    sections["citations"] = "".join(
        _tag("citation", _tag("confidence", "2"), handle=f"c_{o}_{c}", id=f"C_{o}_{c}")
        for o in OWNERS
        for c in CASES
    )
    sections["notes"] = "".join(
        _tag(
            "note",
            _tag("text", f"secret {c}"),
            handle=f"n_{o}_{c}",
            id=f"N_{o}_{c}",
            type="General",
        )
        for o in OWNERS
        for c in CASES
    )
    path.write_text(
        _tag(
            "database",
            "".join(_tag(k, v) for k, v in sections.items()),
            xmlns="http://gramps-project.org/xml/1.7.2/",
        ),
        encoding="utf-8",
    )


def _owner_json(owner):
    """Return the same objects as _owner_xml in Gramps JSON: [(table, object)]."""
    number, year = OWNERS[owner]

    def refs(slot):
        key = f"{owner}_{slot}"
        return {"note_list": [f"n_{key}"], "citation_list": [f"c_{key}"]}

    def attribute(slot):
        kind = {"_class": "AttributeType", "value": 0, "string": "Hobby"}
        return [{"_class": "Attribute", "type": kind, "value": "x", **refs(slot)}]

    def media(table):
        return [
            {
                "_class": "MediaRef",
                "ref": "h_me_photo",
                "rect": None,
                "attribute_list": attribute(f"{table}_objref_attribute"),
                **refs(f"{table}_objref"),
            }
        ]

    def shared(table):
        return {
            "lds_ord_list": [
                {"_class": "LdsOrd", "type": 0, **refs(f"{table}_lds_ord")}
            ],
            "media_list": media(table),
            "attribute_list": attribute(f"{table}_attribute"),
            **refs(f"{table}_own"),
        }

    def event_ref(table, handle, role):
        return [
            {
                **_eref(handle, role),
                "attribute_list": attribute(f"{table}_eventref_attribute"),
                **refs(f"{table}_eventref"),
            }
        ]

    birth, marriage = f"birth_{owner}", f"marriage_{owner}"

    def event(handle, gramps_id, kind, **fields):
        return (
            "event",
            {
                "_class": "Event",
                "handle": handle,
                "gramps_id": gramps_id,
                "type": {"_class": "EventType", "value": kind, "string": ""},
                "description": "",
                "place": "",
                "date": {},
                "note_list": [],
                "citation_list": [],
                **fields,
            },
        )

    return [
        (
            "person",
            {
                "_class": "Person",
                "handle": f"person_{owner}",
                "gramps_id": f"I10{number}",
                "gender": 1,
                "birth_ref_index": 0,
                "death_ref_index": -1,
                "primary_name": {**_name("Karl", "Muster"), **refs("person_name")},
                "alternate_names": [
                    {**_name("Carlo", "Muster", 3), **refs("person_altname")}
                ],
                "event_ref_list": event_ref("person", birth, 1),
                "address_list": [
                    {
                        "_class": "Address",
                        "city": "Musterstadt",
                        **refs("person_address"),
                    }
                ],
                "person_ref_list": [
                    {
                        "_class": "PersonRef",
                        "ref": "helper",
                        "rel": "Godfather",
                        **refs("person_personref"),
                    }
                ],
                "family_list": [f"family_{owner}"],
                "parent_family_list": [],
                "urls": [],
                **shared("person"),
            },
        ),
        (
            "family",
            {
                "_class": "Family",
                "handle": f"family_{owner}",
                "gramps_id": f"F10{number}",
                "father_handle": f"person_{owner}",
                "mother_handle": None,
                "type": {"_class": "FamilyRelType", "value": 0, "string": ""},
                "event_ref_list": event_ref("family", marriage, 8),
                "child_ref_list": [{**_cref("helper"), **refs("family_childref")}],
                **shared("family"),
            },
        ),
        event(
            birth,
            f"E10{number}",
            12,
            media_list=media("event"),
            date={
                "_class": "Date",
                "modifier": 0,
                "quality": 0,
                "text": "",
                "dateval": [0, 0, year, False],
            },
            attribute_list=attribute("event_attribute"),
            **refs("event_own"),
        ),
        event(marriage, f"E20{number}", 1),
    ]


def _write_sqlite(path):
    """Write the tree as a Gramps SQLite database."""
    write_fixture_db(path)
    objects = [entry for owner in OWNERS for entry in _owner_json(owner)]
    objects.append(
        (
            "person",
            {
                "_class": "Person",
                "handle": "helper",
                "gramps_id": "I900",
                "gender": 2,
                "primary_name": _name("", ""),
                "event_ref_list": [],
            },
        )
    )
    for owner in OWNERS:
        for case in CASES:
            key = f"{owner}_{case}"
            objects.append(
                (
                    "citation",
                    {
                        "_class": "Citation",
                        "handle": f"c_{key}",
                        "gramps_id": f"C_{key}",
                        "page": "",
                        "confidence": 2,
                        "source_handle": "",
                        "date": {},
                        "note_list": [],
                    },
                )
            )
            objects.append(
                (
                    "note",
                    {
                        "_class": "Note",
                        "handle": f"n_{key}",
                        "gramps_id": f"N_{key}",
                        "text": {"_class": "StyledText", "string": f"secret {case}"},
                        "type": {"_class": "NoteType", "value": 1, "string": ""},
                    },
                )
            )
    conn = sqlite3.connect(path)
    with conn:
        for table, obj in objects:
            conn.execute(
                f"INSERT INTO {table} (handle, gramps_id, json_data) VALUES (?, ?, ?)",
                (obj["handle"], obj["gramps_id"], json.dumps(obj)),
            )
    conn.close()


@pytest.fixture(scope="module")
def trees(tmp_path_factory):
    """Write the tree in both formats and return {backend: path}."""
    folder = tmp_path_factory.mktemp("nested")
    paths = {"xml": folder / "tree.gramps", "sqlite": folder / "sqlite.db"}
    _write_xml(paths["xml"])
    _write_sqlite(paths["sqlite"])
    return paths


@pytest.fixture
def use(trees, monkeypatch):
    """Return a function that selects backend and privacy mode for the tools."""

    def select(backend, privacy):
        _reset_client_singletons()
        path = trees.get(backend, backend)
        monkeypatch.setenv("GRAMPS_DB_PATH", str(path))
        monkeypatch.setenv("GRAMPS_PRIVACY_MODE", "true" if privacy else "false")

    yield select
    _reset_client_singletons()


async def _note(owner, case):
    return (await details.get_note_tool({"handle": f"n_{owner}_{case}"}))[0].text


async def _citation(owner, case):
    return (await details.get_citation_tool({"handle": f"c_{owner}_{case}"}))[0].text


@pytest.mark.parametrize("backend", ["xml", "sqlite"])
@pytest.mark.parametrize("case", CASES)
async def test_note_of_living_person_is_hidden(use, backend, case):
    use(backend, privacy=True)
    text = await _note("living", case)
    assert "secret" not in text and "[Living]" in text, text
    assert f"secret {case}" in await _note("dead", case)
    query = {"type": "note", "gql": f'gramps_id="N_living_{case}"'}
    assert "secret" not in (await basic.find_type_tool(query))[0].text


@pytest.mark.parametrize("privacy", [True, False])
async def test_both_backends_answer_alike(use, privacy):
    answers = {}
    for backend in ("xml", "sqlite"):
        use(backend, privacy)
        answers[backend] = [
            await get(owner, case)
            for get in (_note, _citation)
            for owner in OWNERS
            for case in CASES
        ]
    assert answers["xml"] == answers["sqlite"]


@pytest.mark.parametrize("backend", ["xml", "sqlite"])
@pytest.mark.parametrize("case", CASES)
async def test_links_name_the_owner_once(use, backend, case):
    use(backend, privacy=False)
    link = {
        "person": "* Person: Karl Muster (I102)",
        "family": "* Familie: F102",
        "event": "* Event: Birth (E102)",
    }[case.split("_")[0]]
    citation = await _citation("dead", case)
    assert citation.split("**Verwendet von:**\n")[1] == link
    note = await _note("dead", case)
    assert f"secret {case}" in note
    # get_note looks for persons and families only
    expected = "* Keine Verknüpfungen gefunden" if "Event" in link else link
    assert note.split("**Verlinkt mit:**\n")[1] == expected


def _shape(value):
    """Keep handles, attributes and nesting; drop fields XML does not have."""
    if isinstance(value, list):
        return [_shape(item) for item in value]
    if not isinstance(value, dict):
        return value
    # Reason: SQLite keeps attribute types as {value, string}; the XML parser uses
    # the plain name, as for all types. Tools that show attributes accept both.
    if value.keys() == {"value", "string"}:
        return value["string"]
    kept = ("ref", "rel", "value", "type", "city", "first_name")
    return {
        k: _shape(v)
        for k, v in value.items()
        if k in kept or k in ("note_list", "citation_list", "attribute_list")
    }


def test_xml_objects_are_structured_like_sqlite(trees):
    from gramps_mcp._gramps_sqlite import _load_sqlite

    xml, sqlite = _load_gpkg(str(trees["xml"])), _load_sqlite(str(trees["sqlite"]))
    fields = {
        "person": (
            "primary_name",
            "alternate_names",
            "event_ref_list",
            "media_list",
            "address_list",
            "attribute_list",
            "person_ref_list",
        ),
        "family": ("event_ref_list", "media_list", "child_ref_list", "attribute_list"),
        "event": ("media_list", "attribute_list"),
    }
    for table, names in fields.items():
        handle = "birth_dead" if table == "event" else f"{table}_dead"
        left, right = xml.get(table, handle), sqlite.get(table, handle)
        for name in names:
            assert _shape(left[name]) == _shape(right[name]), (table, name)
    sqlite.close()


# Gramps 3.x: <last> names, sources with own notes instead of citations
_OLD_XML = """<database xmlns="http://gramps-project.org/xml/1.3.0/">
<events><event handle="e1" id="E1"><type>Birth</type><dateval val="1980"/>
  <attribute type="Age" value="0"><sourceref hlink="s1"/><noteref hlink="n1"/>
  </attribute></event></events>
<people><person handle="p1" id="I1"><gender>M</gender>
  <name type="Birth Name"><first>Karl</first><last>Muster</last>
    <noteref hlink="n2"/><sourceref hlink="s1"><spage>1</spage></sourceref></name>
  <eventref hlink="e1" role="Primary"/>{extra}</person>
  <person handle="p2" id="I2"><gender>M</gender>
  <eventref hlink="e2" role="Primary"/>
  <attribute type="Hobby" value="x"><noteref hlink="n3"/></attribute></person></people>
<sources><source handle="s1" id="S1"><stitle>Buch</stitle></source></sources>
<notes><note handle="n1" id="N1" type="General"><text>secret 1</text></note>
<note handle="n2" id="N2" type="General"><text>secret 2</text></note>
<note handle="n3" id="N3" type="General"><text>secret 3</text></note></notes>
</database>"""


async def test_old_xml_and_notes_shared_with_the_deceased(use, tmp_path):
    """A note that a deceased person has too stays visible (see README)."""
    path = tmp_path / "old.gramps"
    shared = '<personref hlink="p2" rel="x"><noteref hlink="n3"/></personref>'
    xml = _OLD_XML.replace("{extra}", shared).replace(
        "<events>",
        '<events><event handle="e2" id="E2"><type>Death</type></event>',
    )
    path.write_text(xml, encoding="utf-8")
    use(path, privacy=True)
    texts = [
        (await details.get_note_tool({"handle": f"n{number}"}))[0].text
        for number in (1, 2, 3)
    ]
    assert ["secret" in text for text in texts] == [False, False, True]
    assert "(I1)" in texts[2] and "(I2)" in texts[2]

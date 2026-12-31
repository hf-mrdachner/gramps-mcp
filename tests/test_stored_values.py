"""Tests that values which are already stored survive a write, and type numbers."""

import json
import sqlite3

import pytest
from gramps_object_schema import problems
from gramps_schema import SCHEMA

from gramps_mcp._gramps_objects import complete_object, new_object
from gramps_mcp._gramps_schema import OBJECT_CLASS
from gramps_mcp._gramps_sqlite import GrampsSqliteDB
from gramps_mcp._gramps_types import _ALL_MAPS, type_from_name
from gramps_mcp.client import GrampsAPIError
from gramps_mcp.models.parameters.family_params import FamilySaveParams

# Class -> English names from -1 or 0 upwards, copied from _DATAMAP in Gramps 6.0.8
GRAMPS_NAMES = {
    "EventType": (
        "Unknown|Custom|Marriage|Marriage Settlement|Marriage License|"
        "Marriage Contract|Marriage Banns|Engagement|Divorce|Divorce Filing|"
        "Annulment|Alternate Marriage|Adopted|Birth|Death|Adult Christening|"
        # Reason: Gramps shows 17 as Bat Mitzvah, only its XML says Bas Mitzvah.
        "Baptism|Bar Mitzvah|Bat Mitzvah|Blessing|Burial|Cause Of Death|Census|"
        "Christening|Confirmation|Cremation|Degree|Education|Elected|Emigration|"
        "First Communion|Immigration|Graduation|Medical Information|"
        "Military Service|Naturalization|Nobility Title|Number of Marriages|"
        "Occupation|Ordination|Probate|Property|Religion|Residence|Retirement|"
        "Will|Stillbirth"
    ),
    "EventRoleType": (
        "Unknown|Custom|Primary|Clergy|Celebrant|Aide|Bride|Groom|Witness|Family|"
        "Informant|Godparent|Father|Mother|Parent|Child|Multiple birth|Friend|"
        "Neighbor|Officiator"
    ),
    "NameType": "Unknown|Custom|Also Known As|Birth Name|Married Name",
    "NameOriginType": (
        "Unknown|Custom||Inherited|Given|Taken|Patronymic|Matronymic|Feudal|"
        "Pseudonym|Patrilineal|Matrilineal|Occupation|Location"
    ),
    "PlaceType": (
        "Unknown|Custom|Country|State|County|City|Parish|Locality|Street|Province|"
        "Region|Department|Neighborhood|District|Borough|Municipality|Town|"
        "Village|Hamlet|Farm|Building|Number"
    ),
    "NoteType": (
        "Unknown|Custom|General|Research|Transcript|Person Note|Attribute Note|"
        "Address Note|Association Note|LDS Note|Family Note|Event Note|"
        "Event Reference Note|Source Note|Source Reference Note|Place Note|"
        "Repository Note|Repository Reference Note|Media Note|"
        "Media Reference Note|Child Reference Note|Name Note|Source text|Citation|"
        "Report|Html code|To Do|Link|Analysis"
    ),
    "RepositoryType": (
        "Unknown|Custom|Library|Cemetery|Church|Archive|Album|Web site|Bookstore|"
        "Collection|Safe"
    ),
    "UrlType": "Unknown|Custom|E-mail|Web Home|Web Search|FTP",
    "AttributeType": (
        "Unknown|Custom|Caste|Description|Identification Number|National Origin|"
        "Number of Children|Social Security Number|Nickname|Cause|Agency|Age|"
        "Father Age|Mother Age|Witness|Time|Occupation"
    ),
    "SrcAttributeType": "Unknown|Custom",
    "SourceMediaType": (
        "Unknown|Custom|Audio|Book|Card|Electronic|Fiche|Film|Magazine|Manuscript|"
        "Map|Newspaper|Photo|Tombstone|Video"
    ),
    "StyledTextTagType": (
        "Unknown|bold|italic|underline|fontface|fontsize|fontcolor|highlight|"
        "superscript|link|strikethrough|subscript"
    ),
    "FamilyRelType": "Married|Unmarried|Civil Union|Unknown|Custom",
    "ChildRefType": ("None|Birth|Adopted|Stepchild|Sponsored|Foster|Unknown|Custom"),
}
GRAMPS_DEFAULTS = {
    "EventType": 12,
    "EventRoleType": 1,
    "NameType": 2,
    "NameOriginType": 1,
    "PlaceType": -1,
    "NoteType": 1,
    "RepositoryType": 1,
    "UrlType": -1,
    "AttributeType": 3,
    "SrcAttributeType": -1,
    "SourceMediaType": 2,
    "StyledTextTagType": -1,
    "FamilyRelType": 3,
    "ChildRefType": 1,
}


def test_type_tables_are_those_of_gramps():
    expected = {
        cls: dict(enumerate(names.split("|"), -1 if names[:3] == "Unk" else 0))
        for cls, names in GRAMPS_NAMES.items()
    }

    assert _ALL_MAPS == expected


@pytest.mark.parametrize("cls", GRAMPS_DEFAULTS)
def test_defaults_are_those_of_gramps(cls):
    assert type_from_name(None, cls) == {
        "_class": cls,
        "value": GRAMPS_DEFAULTS[cls],
        "string": "",
    }


@pytest.fixture
def db():
    """Return an empty in-memory database."""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return GrampsSqliteDB(conn=conn, db_path=":memory:")


def _stored(db, table):
    return json.loads(db._conn.execute(f"SELECT json_data FROM {table}").fetchone()[0])


def _put(db, table, **fields):
    db.put(table, {"handle": "h1", **fields})
    return _stored(db, table)


def _store(db, table, **changes):
    """Store JSON as Gramps could have written it."""
    data = {**_put(db, table), **changes}
    db._conn.execute(f"UPDATE {table} SET json_data=?", (json.dumps(data),))


def _custom(cls, value=0):
    return {"_class": cls, "value": value, "string": ""}


class TestStoredValuesStay:
    """The form a caller reads does not tell everything that is stored."""

    def test_custom_type_without_text(self, db):
        _store(db, "event", type=_custom("EventType"))

        db.put("event", db.get("event", "h1"))

        assert _stored(db, "event")["type"] == _custom("EventType")

    def test_custom_type_without_text_next_to_a_changed_entry(self, db):
        entries = [
            complete_object("Attribute", {"value": v})
            | {"type": _custom("AttributeType")}
            for v in "ab"
        ]
        _store(db, "person", attribute_list=entries)
        read = db.get("person", "h1")["attribute_list"]

        after = _put(db, "person", attribute_list=[{"value": "new"}, *read])

        assert after["attribute_list"][1:] == entries

    def test_defaults_of_new_objects(self, db):
        assert _put(db, "family")["type"] == _custom("FamilyRelType", 3)
        db.delete("family", "h1")
        url = _put(db, "person", urls=[{"path": "x"}])["urls"][0]
        assert url["type"] == _custom("UrlType", -1)

    @pytest.mark.parametrize("newyear", [2, [3, 25]])
    def test_begin_of_the_year(self, db, newyear):
        date = {"dateval": [1, 2, 1700, False], "newyear": newyear}

        assert _put(db, "event", date=date)["date"]["newyear"] == newyear
        read = db.get("event", "h1")["date"]
        after = _put(db, "event", date={**read, "quality": 1})
        assert after["date"]["newyear"] == newyear


class TestPlaceTitle:
    @pytest.mark.parametrize("title", ["Title of my own", "", "Old, County"])
    @pytest.mark.parametrize("whole", [True, False])
    def test_unchanged_name_keeps_the_title(self, db, title, whole):
        _put(db, "place", name={"value": "Old"}, title=title)
        read = db.get("place", "h1")

        after = _put(db, "place", **(read if whole else {"name": read["name"]}))

        assert after["title"] == title

    def test_other_language_of_the_name_keeps_the_title(self, db):
        _put(db, "place", name={"value": "Old"}, title="T")

        after = _put(db, "place", name={"value": "Old", "lang": "de"})

        assert after["title"] == "T"

    def test_given_title_wins(self, db):
        for fields in (
            {"name": {"value": "A"}, "title": "T"},
            {"title": "U", "name": {"value": "B"}},
        ):
            assert _put(db, "place", **fields)["title"] == fields["title"]

    def test_changed_name_changes_the_title(self, db):
        assert _put(db, "place", name={"value": "Old"})["title"] == "Old"
        _put(db, "place", title="Old, County")

        assert _put(db, "place", name={"value": "New"})["title"] == "New, County"

    @pytest.mark.parametrize(
        "old, title, expected",
        [
            ("Old", "", "New"),
            ("Old", "Old", "New"),
            ("Old, X", "Old, X, County", "New, County"),
            ("Old", "Title of my own", "Title of my own"),
            ("Old", "My farm, County", "My farm, County"),
            ("Old", "Older town, County", "Older town, County"),
            ("", "Title of my own", "Title of my own"),
        ],
    )
    def test_only_a_title_made_from_the_name_changes(self, db, old, title, expected):
        _store(db, "place", name=complete_object("PlaceName", old), title=title)

        assert _put(db, "place", name={"value": "New"})["title"] == expected


class TestRecognisedForms:
    @pytest.mark.parametrize(
        "rect, expected",
        [
            ([10, 20, None, None], [10, 20, 100, 100]),
            ([None, None, 30, 40], [0, 0, 30, 40]),
        ],
    )
    def test_missing_corners_of_a_region_are_those_of_the_image(
        self, db, rect, expected
    ):
        after = _put(db, "person", media_list=[{"ref": "m1", "rect": rect}])

        assert after["media_list"][0]["rect"] == expected

    def test_link_without_text_is_refused(self, db):
        tag = {"name": "link", "value": 5, "ranges": [[0, 1]]}
        with pytest.raises(GrampsAPIError, match="value"):
            db.put("note", {"handle": "h1", "text": {"string": "a", "tags": [tag]}})

    @pytest.mark.parametrize(
        "given, stored",
        [
            ({"dateval": ["1", "2", "1850", False]}, {"dateval": [1, 2, 1850, False]}),
            ({"dateval": [1, 2, 1850, "true"]}, {"dateval": [1, 2, 1850, True]}),
            ({"dateval": [1, 2, 3], "modifier": "about"}, {"modifier": 3}),
            ({"dateval": [1, 2, 3], "modifier": "2"}, {"modifier": 2}),
            ({"dateval": [1, 2, 3], "quality": "Estimated"}, {"quality": 1}),
            ({"dateval": [1, 2, 3], "calendar": "French Republican"}, {"calendar": 3}),
        ],
    )
    def test_dates(self, db, given, stored):
        date = _put(db, "event", date=given)["date"]

        assert stored.items() <= date.items()
        assert problems(date, "Date") == []

    @pytest.mark.parametrize(
        "table, field, alias",
        [
            ("person", "event_ref_list", "event_handle"),
            ("person", "media_list", "media_handle"),
            ("person", "person_ref_list", "person_handle"),
            ("family", "event_ref_list", "event_handle"),
            ("family", "child_ref_list", "child_handle"),
            ("place", "placeref_list", "place_handle"),
            ("source", "reporef_list", "repository_handle"),
        ],
    )
    def test_other_names_of_a_reference(self, db, table, field, alias):
        after = _put(db, table, **{field: [{alias: "x1"}]})

        assert after[field][0]["ref"] == "x1" and alias not in after[field][0]

    def test_single_values_in_place_of_lists(self, db):
        after = _put(
            db,
            "person",
            note_list=[{"ref": "n1"}],
            citation_list="c1",
            attribute_list={"type": "T", "value": "v"},
        )

        assert after["note_list"] == ["n1"] and after["citation_list"] == ["c1"]
        assert after["attribute_list"][0]["value"] == "v"

    @pytest.mark.parametrize(
        "text, cls, value",
        [("Unknown(22)", "NoteType", 22), ("Unknown(27)", "NoteType", 27)],
    )
    def test_types_as_earlier_versions_showed_them(self, db, text, cls, value):
        expected = _custom(cls, value)
        for given in (text, {"value": 0, "string": text}):
            assert _put(db, "note", type=given)["type"] == expected

    @pytest.mark.parametrize(
        "date",
        [
            {"dateval": ["x", 2, 1850, False]},
            {"dateval": "1850"},
            {"dateval": [1, 2, 3], "modifier": "perhaps"},
            {"dateval": [1, 2, 3], "newyear": [1, 2, 3]},
            {"dateval": [1, 2, 3], "calendar": 1850},
            {"dateval": [1, 2, 3], "modifier": 9},
            {"dateval": [1, 2, 3], "quality": -1},
            {"dateval": [1, 2, 3], "newyear": 4},
        ],
    )
    def test_unclear_dates_are_refused(self, db, date):
        with pytest.raises(GrampsAPIError):
            db.put("event", {"handle": "h1", "date": date})


def test_stored_number_out_of_range_does_not_block_other_changes(db):
    date = complete_object("Date", {"dateval": [1, 2, 1850]}) | {"calendar": 1850}
    _store(db, "event", date=date)
    read = db.get("event", "h1")

    after = _put(db, "event", **{**read, "description": "new"})

    assert after["description"] == "new" and after["date"] == date


@pytest.mark.parametrize("obj_type", OBJECT_CLASS)
def test_new_objects_do_not_share_lists(obj_type):
    first = new_object(obj_type)
    for value in first.values():
        if isinstance(value, list):
            value.append("x")

    assert "x" not in json.dumps(new_object(obj_type).get("tag_list"))


@pytest.mark.parametrize("name, value", [("Civil Union", 2), ("Engaged", 4)])
def test_family_tool_takes_the_relationship(db, name, value):
    params = FamilySaveParams(relationship=name)
    # Reason: the server passes the dumped model to the tool, which reads it again.
    params = FamilySaveParams(**params.model_dump())

    stored = _put(db, "family", **params.model_dump(exclude_none=True))

    assert stored["type"]["value"] == value
    assert stored["type"]["string"] == ("" if value == 2 else name)

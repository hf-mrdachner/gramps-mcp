"""Input for records of all types, in the form a caller of put() gives it."""

from gramps_mcp._gramps_schema import OBJECT_CLASS

DATE = {"dateval": [1, 2, 1850, False], "calendar": 1, "sortval": 2396800}
CITED = {"citation_list": ["c1"], "note_list": ["n1"], "private": True}
ATTRIBUTE = {"type": "Nickname", "value": "Al", **CITED}
OWN_ATTRIBUTE = {"type": "Shoe size", "value": 44}
MEDIA_REF = {
    "ref": "m1",
    "rect": [1, 2, 30, 40],
    "attribute_list": [ATTRIBUTE, OWN_ATTRIBUTE, {"value": "x"}],
    **CITED,
}
EVENT_REF = {
    "ref": "e1",
    "role": "Witness",
    "attribute_list": [ATTRIBUTE, OWN_ATTRIBUTE],
    **CITED,
}
URL = {"path": "https://example.com", "desc": "Page", "type": "Web Home"}
ADDRESS = {"street": "Main St", "postal": 1234, "date": DATE, **CITED}
NAME = {
    "first_name": "Anna",
    "call": "Anna",
    "type": "Married Name",
    "date": DATE,
    "surname_list": [
        {"surname": "Example", "prefix": "von", "origintype": "Patronymic"},
        {"surname": "Test", "primary": False, "origintype": "House name"},
    ],
    **CITED,
}
LDS = {
    "type": 2,
    "status": 5,
    "temple": "LONDO",
    "place": "p1",
    "famc": "f1",
    "date": DATE,
    **CITED,
}
LINKED = {"media_list": [MEDIA_REF], "attribute_list": [ATTRIBUTE, OWN_ATTRIBUTE]}
LISTS = {"note_list": ["n1"], "tag_list": ["t1"]}
SRC_LINKED = {
    "media_list": [MEDIA_REF],
    "attribute_list": [{"type": "Nickname", "value": "x"}],
}
REPO_REFS = [
    {"ref": "r1"},
    {"ref": "r1", "media_type": {"string": "Film"}, "call_number": 12},
    {"ref": "r1", "media_type": "Book", "note_list": ["n1"], "private": True},
    {"ref": "r1", "type": "Papyrus", "callno": "A 1"},
]

# Table -> smallest and full input for put()
MINIMAL = {table: {} for table in OBJECT_CLASS}
FULL = {
    "person": {
        "gender": 1,
        "primary_name": NAME,
        "alternate_names": [NAME, {}],
        "event_ref_list": [EVENT_REF, {"ref": "e2"}],
        "family_list": ["f1"],
        "parent_family_list": ["f2"],
        "address_list": [ADDRESS, {}],
        "urls": [URL, {"path": "x"}],
        "lds_ord_list": [LDS, {}],
        "person_ref_list": [{"ref": "i2", "rel": "Friend", **CITED}, {"ref": "i2"}],
        **LINKED,
        **CITED,
        **LISTS,
    },
    "family": {
        "father_handle": "i1",
        "mother_handle": "i2",
        "relationship": "Civil Union",
        "child_ref_list": [{"ref": "i3", "frel": "Adopted", **CITED}, {"ref": "i4"}],
        "event_ref_list": [EVENT_REF, {"ref": "e2"}],
        "lds_ord_list": [LDS],
        **LINKED,
        **CITED,
        **LISTS,
    },
    "event": {
        "type": "Housewarming",
        "date": DATE,
        "description": "D",
        "place": "p1",
        **LINKED,
        **CITED,
        **LISTS,
    },
    "place": {
        "name": {"value": "Town", "lang": "en", "date": DATE},
        "place_type": "Town",
        "title": "Town",
        "lat": "1",
        "long": "2",
        "code": "T",
        "alt_names": ["Old", {"value": "Older", "date": DATE}],
        "alt_loc": [{"city": "Town", "parish": "St. X"}, {}],
        "placeref_list": [{"ref": "p2", "date": DATE}, {"ref": "p3"}],
        "urls": [URL],
        "media_list": ["m1", MEDIA_REF],
        **CITED,
        **LISTS,
    },
    "source": {
        "title": "S",
        "author": "A",
        "pubinfo": "P",
        "abbrev": "B",
        "reporef_list": REPO_REFS,
        "private": True,
        **SRC_LINKED,
        **LISTS,
    },
    "citation": {
        "source_handle": "s1",
        "page": "3",
        "confidence": 4,
        "date": DATE,
        "private": True,
        **SRC_LINKED,
        **LISTS,
    },
    "note": {
        "type": "Event Note",
        "format": 1,
        "tag_list": ["t1"],
        "text": {
            "string": "bold text",
            "tags": [{"name": "bold", "value": None, "ranges": [[0, 4]]}],
        },
    },
    "media": {
        "path": "a.jpg",
        "mime": "image/jpeg",
        "desc": "A",
        "checksum": "0",
        "date": DATE,
        "attribute_list": [ATTRIBUTE],
        **CITED,
        **LISTS,
    },
    "repository": {
        "name": "R",
        "type": "Archive",
        "address_list": [ADDRESS],
        "urls": [URL],
        **LISTS,
    },
}

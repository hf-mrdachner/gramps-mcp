"""
Description of the objects Gramps 6.0.8 can load, and a check of stored JSON.

Derived by hand from get_schema(), __init__() and set_object_state() of the
classes in gramps/gen/lib, independently of the tables in src. Every key listed
has to be present, because Gramps restores an object from exactly these keys.
"""

from typing import Any, Dict, List

TEXT, NUMBER, FLAG, HANDLE, HANDLE_OR_NULL, ANY = (
    "text number flag handle null any".split()
)


def _keys(names: str, kind: Any) -> Dict[str, Any]:
    """Return a dict with the same kind for all names."""
    return {name: kind for name in names.split()}


CITED = _keys("citation_list note_list", [HANDLE])
PRIVATE = {"private": FLAG}
ROW = {
    **_keys("handle gramps_id", TEXT),
    "change": NUMBER,
    "tag_list": [HANDLE],
    **PRIVATE,
}
PLACE_PARTS = _keys("street locality city county state country postal phone", TEXT)

OBJECTS: Dict[str, Dict[str, Any]] = {
    "Person": {
        "gender": NUMBER,
        "primary_name": "Name",
        "alternate_names": ["Name"],
        "birth_ref_index": NUMBER,
        "death_ref_index": NUMBER,
        "event_ref_list": ["EventRef"],
        "person_ref_list": ["PersonRef"],
        "family_list": [HANDLE],
        "parent_family_list": [HANDLE],
        "media_list": ["MediaRef"],
        "address_list": ["Address"],
        "attribute_list": ["Attribute"],
        "urls": ["Url"],
        "lds_ord_list": ["LdsOrd"],
        **CITED,
        **ROW,
    },
    "Family": {
        "father_handle": HANDLE_OR_NULL,
        "mother_handle": HANDLE_OR_NULL,
        "child_ref_list": ["ChildRef"],
        "type": "FamilyRelType",
        "event_ref_list": ["EventRef"],
        "media_list": ["MediaRef"],
        "attribute_list": ["Attribute"],
        "lds_ord_list": ["LdsOrd"],
        **CITED,
        **ROW,
    },
    "Event": {
        "type": "EventType",
        "date": "Date",
        "description": TEXT,
        "place": HANDLE_OR_NULL,
        "media_list": ["MediaRef"],
        "attribute_list": ["Attribute"],
        **CITED,
        **ROW,
    },
    "Place": {
        **_keys("title long lat code", TEXT),
        "name": "PlaceName",
        "alt_names": ["PlaceName"],
        "placeref_list": ["PlaceRef"],
        "place_type": "PlaceType",
        "alt_loc": ["Location"],
        "urls": ["Url"],
        "media_list": ["MediaRef"],
        **CITED,
        **ROW,
    },
    "Source": {
        **_keys("title author pubinfo abbrev", TEXT),
        "reporef_list": ["RepoRef"],
        "media_list": ["MediaRef"],
        "attribute_list": ["SrcAttribute"],
        "note_list": [HANDLE],
        **ROW,
    },
    "Citation": {
        "date": "Date",
        "page": TEXT,
        "confidence": NUMBER,
        "source_handle": HANDLE_OR_NULL,
        "media_list": ["MediaRef"],
        "attribute_list": ["SrcAttribute"],
        "note_list": [HANDLE],
        **ROW,
    },
    "Note": {"text": "StyledText", "format": NUMBER, "type": "NoteType", **ROW},
    "Media": {
        **_keys("path mime desc checksum", TEXT),
        "thumb": ANY,
        "date": "Date",
        "attribute_list": ["Attribute"],
        **CITED,
        **ROW,
    },
    "Repository": {
        "type": "RepositoryType",
        "name": TEXT,
        "address_list": ["Address"],
        "urls": ["Url"],
        "note_list": [HANDLE],
        **ROW,
    },
    "Name": {
        **_keys("first_name suffix title group_as call nick famnick", TEXT),
        "surname_list": ["Surname"],
        "type": "NameType",
        "sort_as": NUMBER,
        "display_as": NUMBER,
        "date": "Date",
        **CITED,
        **PRIVATE,
    },
    "Surname": {
        **_keys("surname prefix connector", TEXT),
        "primary": FLAG,
        "origintype": "NameOriginType",
    },
    "EventRef": {
        "ref": HANDLE,
        "role": "EventRoleType",
        "attribute_list": ["Attribute"],
        **CITED,
        **PRIVATE,
    },
    "ChildRef": {
        "ref": HANDLE,
        "frel": "ChildRefType",
        "mrel": "ChildRefType",
        **CITED,
        **PRIVATE,
    },
    "PersonRef": {"ref": HANDLE, "rel": TEXT, **CITED, **PRIVATE},
    "PlaceRef": {"ref": HANDLE, "date": "Date"},
    "MediaRef": {
        "ref": HANDLE,
        "rect": ANY,
        "attribute_list": ["Attribute"],
        **CITED,
        **PRIVATE,
    },
    "RepoRef": {
        "ref": HANDLE,
        "call_number": TEXT,
        "media_type": "SourceMediaType",
        "note_list": [HANDLE],
        **PRIVATE,
    },
    "Attribute": {"type": "AttributeType", "value": TEXT, **CITED, **PRIVATE},
    "SrcAttribute": {"type": "SrcAttributeType", "value": TEXT, **PRIVATE},
    "Address": {"date": "Date", **PLACE_PARTS, **CITED, **PRIVATE},
    "Location": {**PLACE_PARTS, "parish": TEXT},
    "Url": {"path": TEXT, "desc": TEXT, "type": "UrlType", **PRIVATE},
    "LdsOrd": {
        "date": "Date",
        "type": NUMBER,
        "status": NUMBER,
        "place": TEXT,
        "famc": HANDLE_OR_NULL,
        "temple": TEXT,
        **CITED,
        **PRIVATE,
    },
    "PlaceName": {"value": TEXT, "date": "Date", "lang": TEXT},
    "StyledText": {"string": TEXT, "tags": ["StyledTextTag"]},
    "StyledTextTag": {"name": "StyledTextTagType", "value": ANY, "ranges": [ANY]},
    "Date": {
        **_keys("calendar modifier quality sortval newyear", NUMBER),
        "dateval": [ANY],
        "text": TEXT,
        "format": ANY,
    },
}

# Highest standard value of each type; custom types need a text
TYPES: Dict[str, int] = {
    "EventType": 45,
    "FamilyRelType": 4,
    "EventRoleType": 18,
    "ChildRefType": 7,
    "NameType": 3,
    "NameOriginType": 12,
    "PlaceType": 20,
    "NoteType": 27,
    "RepositoryType": 9,
    "UrlType": 4,
    "AttributeType": 15,
    "SrcAttributeType": 0,
    "SourceMediaType": 13,
    "StyledTextTagType": 10,
}
CUSTOM = {"FamilyRelType": 4, "ChildRefType": 7, "StyledTextTagType": -1}
_PYTHON_TYPES = {
    TEXT: str,
    NUMBER: int,
    FLAG: bool,
    HANDLE: str,
    HANDLE_OR_NULL: (str, type(None)),
}


def _type_problems(value: Any, cls: str, path: str) -> List[str]:
    """Return what keeps Gramps from loading a type."""
    if not isinstance(value, dict) or set(value) != {"_class", "value", "string"}:
        return [f"{path}: incomplete type {value!r}"]
    if value["_class"] != cls or type(value["value"]) is not int:
        return [f"{path}: not a {cls}: {value!r}"]
    if not -1 <= value["value"] <= TYPES[cls]:
        return [f"{path}: unknown number {value!r}"]
    is_custom = value["value"] == CUSTOM.get(cls, 0) and cls != "StyledTextTagType"
    if is_custom != bool(value["string"]):
        return [f"{path}: text and number do not fit {value!r}"]
    return []


def problems(value: Any, kind: Any, path: str = "") -> List[str]:
    """
    Compare stored JSON with the structure Gramps needs.

    Args:
        value: JSON value.
        kind: Kind, class name, or a list with one of them for a list.
        path: Place of the value, for the messages.

    Returns:
        One message per missing key, wrong class or wrong kind of value.
    """
    path = path or str(kind)
    if isinstance(kind, list):
        if not isinstance(value, list):
            return [f"{path}: not a list: {value!r}"]
        return [
            problem
            for index, entry in enumerate(value)
            for problem in problems(entry, kind[0], f"{path}[{index}]")
        ]
    if kind == ANY:
        return []
    if kind in TYPES:
        return _type_problems(value, kind, path)
    if kind not in OBJECTS:
        # Reason: True is an int in Python, but not in Gramps' schema.
        fits = isinstance(value, _PYTHON_TYPES[kind])
        if not fits or (kind == NUMBER and isinstance(value, bool)):
            return [f"{path}: not a {kind}: {value!r}"]
        return []
    if not isinstance(value, dict) or value.get("_class") != kind:
        return [f"{path}: not a {kind}: {value!r}"]
    fields = OBJECTS[kind]
    found = [f"{path}: {key} is missing" for key in fields.keys() - value.keys()]
    if kind == "Date" and len(value.get("dateval") or []) not in (4, 8):
        found.append(f"{path}: bad dateval {value.get('dateval')!r}")
    for key in fields.keys() & value.keys():
        found += problems(value[key], fields[key], f"{path}.{key}")
    return found

# gramps-mcp - AI-Powered Genealogy Research & Management
# Copyright (C) 2025 cabout.me
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published
# by the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.

"""
Structure of the objects of Gramps 6.0, as stored in the JSON of a database.

The tables mirror get_schema() and the constructors of the classes in
gramps.gen.lib. The conversion based on them is in _gramps_objects.
"""

from typing import Any, Dict, NamedTuple, Optional


class Field(NamedTuple):
    """One key of a Gramps object: kind of value, default, and class of the value."""

    kind: str
    default: Any = None
    cls: str = ""


_TEXT = Field("text", "")
_FLAG = Field("flag", False)
ANY = Field("any")
NUMBER = Field("number", 0)
_HANDLE = Field("handle")
_HANDLES = Field("handles")
_DATE = Field("object", cls="Date")
_PRIVATE = {"private": _FLAG}
_NOTES = {"note_list": _HANDLES}
_CITED = {"citation_list": _HANDLES, **_NOTES}
_TAGGED = {"tag_list": _HANDLES, **_PRIVATE}


def _type(cls: str, default: Optional[str] = None) -> Field:
    """Describe a type; default is a name that replaces the default of Gramps."""
    return Field("type", default, cls)


def _objects(cls: str) -> Field:
    """Describe a list of objects of one class."""
    return Field("objects", cls=cls)


def _texts(names: str) -> Dict[str, Field]:
    """Describe text fields, given by their names separated by spaces."""
    return dict.fromkeys(names.split(), _TEXT)


_ATTRIBUTES = {"attribute_list": _objects("Attribute")}
_SRC_ATTRIBUTES = {"attribute_list": _objects("SrcAttribute")}
_MEDIA = {"media_list": _objects("MediaRef")}
_URLS = {"urls": _objects("Url")}
_ADDRESSES = {"address_list": _objects("Address")}
_LDS = {"lds_ord_list": _objects("LdsOrd")}
_LOCATION = _texts("street locality city county state country postal phone")

# The keys handle, gramps_id and change belong to the row and are not listed.
# fmt: off
SCHEMAS: Dict[str, Dict[str, Field]] = {
    "Person": {
        "gender": Field("number", 2),
        "primary_name": Field("object", cls="Name"),
        "alternate_names": _objects("Name"),
        "birth_ref_index": Field("number", -1),
        "death_ref_index": Field("number", -1),
        "event_ref_list": _objects("EventRef"),
        "person_ref_list": _objects("PersonRef"),
        "family_list": _HANDLES,
        "parent_family_list": _HANDLES,
        **_MEDIA, **_ADDRESSES, **_ATTRIBUTES, **_URLS, **_LDS, **_CITED, **_TAGGED,
    },
    "Family": {
        "father_handle": _HANDLE,
        "mother_handle": _HANDLE,
        "child_ref_list": _objects("ChildRef"),
        "type": _type("FamilyRelType"),
        "event_ref_list": _objects("FamilyEventRef"),
        **_MEDIA, **_ATTRIBUTES, **_LDS, **_CITED, **_TAGGED,
    },
    "Event": {
        "type": _type("EventType"),
        "date": _DATE,
        "description": _TEXT,
        "place": Field("handle", ""),
        **_MEDIA, **_ATTRIBUTES, **_CITED, **_TAGGED,
    },
    "Place": {
        **_texts("title long lat code"),
        "name": Field("object", cls="PlaceName"),
        "alt_names": _objects("PlaceName"),
        "placeref_list": _objects("PlaceRef"),
        "place_type": _type("PlaceType"),
        "alt_loc": _objects("Location"),
        **_URLS, **_MEDIA, **_CITED, **_TAGGED,
    },
    "Source": {
        **_texts("title author pubinfo abbrev"),
        "reporef_list": _objects("RepoRef"),
        **_MEDIA, **_SRC_ATTRIBUTES, **_NOTES, **_TAGGED,
    },
    "Citation": {
        "date": _DATE,
        "page": _TEXT,
        "confidence": Field("number", 2),
        "source_handle": _HANDLE,
        **_MEDIA, **_SRC_ATTRIBUTES, **_NOTES, **_TAGGED,
    },
    "Note": {
        "text": Field("object", cls="StyledText"),
        "format": NUMBER,
        "type": _type("NoteType"),
        **_TAGGED,
    },
    "Media": {
        **_texts("path mime desc checksum"),
        "thumb": ANY,
        "date": _DATE,
        **_ATTRIBUTES, **_CITED, **_TAGGED,
    },
    "Repository": {
        "type": _type("RepositoryType"),
        "name": _TEXT,
        **_ADDRESSES, **_URLS, **_NOTES, **_TAGGED,
    },
    "Name": {
        **_texts("first_name suffix title group_as call nick famnick"),
        "surname_list": _objects("Surname"),
        "type": _type("NameType"),
        "sort_as": NUMBER,
        "display_as": NUMBER,
        "date": _DATE,
        **_CITED, **_PRIVATE,
    },
    "Surname": {
        **_texts("surname prefix connector"),
        "primary": Field("flag", True),
        "origintype": _type("NameOriginType"),
    },
    "EventRef": {
        "ref": _HANDLE, "role": _type("EventRoleType"),
        **_ATTRIBUTES, **_CITED, **_PRIVATE,
    },
    # Reason: Gramps gives the events of a family the role Family.
    "FamilyEventRef": {
        "ref": _HANDLE, "role": _type("EventRoleType", "Family"),
        **_ATTRIBUTES, **_CITED, **_PRIVATE,
    },
    "ChildRef": {
        "ref": _HANDLE,
        "frel": _type("ChildRefType"),
        "mrel": _type("ChildRefType"),
        **_CITED, **_PRIVATE,
    },
    "PersonRef": {"ref": _HANDLE, "rel": _TEXT, **_CITED, **_PRIVATE},
    "PlaceRef": {"ref": _HANDLE, "date": _DATE},
    "MediaRef": {
        "ref": _HANDLE, "rect": Field("list"),
        **_ATTRIBUTES, **_CITED, **_PRIVATE,
    },
    "RepoRef": {
        "ref": _HANDLE,
        "call_number": _TEXT,
        "media_type": _type("SourceMediaType"),
        **_NOTES, **_PRIVATE,
    },
    "Attribute": {
        "type": _type("AttributeType"), "value": _TEXT, **_CITED, **_PRIVATE,
    },
    "SrcAttribute": {"type": _type("SrcAttributeType"), "value": _TEXT, **_PRIVATE},
    "Address": {"date": _DATE, **_LOCATION, **_CITED, **_PRIVATE},
    "Location": {**_LOCATION, "parish": _TEXT},
    "Url": {**_texts("path desc"), "type": _type("UrlType"), **_PRIVATE},
    "LdsOrd": {
        "date": _DATE,
        "type": Field("lds_type", 0),
        "status": Field("lds_status", 0),
        "place": _TEXT,
        "famc": _HANDLE,
        "temple": _TEXT,
        **_CITED, **_PRIVATE,
    },
    "PlaceName": {"value": _TEXT, "date": _DATE, "lang": _TEXT},
    "StyledText": {"string": _TEXT, "tags": _objects("StyledTextTag")},
    "StyledTextTag": {
        "name": _type("StyledTextTagType"),
        "value": ANY,
        "ranges": Field("list", []),
    },
    "Date": {
        **dict.fromkeys("calendar modifier quality sortval newyear".split(), NUMBER),
        "dateval": Field("dateval"),
        "text": _TEXT,
        "format": ANY,
    },
}
# fmt: on
# Reason: the events of a family differ from those of a person only by a default.
STORED_CLASS: Dict[str, str] = {"FamilyEventRef": "EventRef"}
OBJECT_CLASS: Dict[str, str] = {
    cls.lower(): cls
    for cls in "Person Family Event Place Source Citation Note Media Repository".split()
}

# Other names of a key -> key Gramps uses
_REF_ALIASES = {"handle": "ref"}
KEY_ALIASES: Dict[str, Dict[str, str]] = {
    "Url": {"href": "path", "description": "desc"},
    "RepoRef": {**_REF_ALIASES, "callno": "call_number", "type": "media_type"},
    "LdsOrd": {"family_handle": "famc"},
    "Date": {"string": "text"},
    **dict.fromkeys(
        "EventRef FamilyEventRef ChildRef PersonRef PlaceRef MediaRef".split(),
        _REF_ALIASES,
    ),
}
# Key that a plain string stands for
TEXT_KEYS: Dict[str, str] = {
    "PlaceName": "value",
    "StyledText": "string",
    "Surname": "surname",
    "Url": "path",
    "Date": "text",
    **{cls: "ref" for cls, fields in SCHEMAS.items() if "ref" in fields},
}
NUMBER_NAMES: Dict[str, Dict[str, int]] = {
    "lds_type": {
        "baptism": 0,
        "endowment": 1,
        "sealed to parents": 2,
        "sealed to spouse": 3,
        "confirmation": 4,
        "initiatory": 5,
    },
    "lds_status": {
        "": 0,
        "<no status>": 0,
        "bic": 1,
        "born in covenant": 1,
        "canceled": 2,
        "child": 3,
        "cleared": 4,
        "completed": 5,
        "dns": 6,
        "do not seal": 6,
        "infant": 7,
        "pre-1970": 8,
        "qualified": 9,
        "dns/can": 10,
        "do not seal/cancel": 10,
        "stillborn": 11,
        "submitted": 12,
        "uncleared": 13,
    },
}
# Lists of objects by name, for a list on an object that has none in Gramps
LISTS_BY_NAME: Dict[str, Field] = {
    name: field
    for cls in reversed(list(SCHEMAS))
    for name, field in SCHEMAS[cls].items()
    if field.kind == "objects"
}
LISTS_BY_NAME["attribute_list"] = _objects("Attribute")
LISTS_BY_NAME["event_ref_list"] = _objects("EventRef")

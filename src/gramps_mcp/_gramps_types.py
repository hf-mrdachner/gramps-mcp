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
Type tables of Gramps 6.0 and conversion of types to and from their JSON.

Gramps stores a type as ``{"_class": "EventType", "value": 12, "string": ""}``.
It cannot load a type without a value, or a custom type without a string. The
numbers, names and defaults mirror the subclasses of GrampsType in gramps.gen.lib.
"""

import re
from typing import Any, Dict, Optional

from .client import GrampsAPIError

# fmt: off
EVENT_TYPE: Dict[int, str] = {
    -1: "Unknown", 0: "Custom",
    1: "Marriage", 2: "Marriage Settlement", 3: "Marriage License",
    4: "Marriage Contract", 5: "Marriage Banns", 6: "Engagement",
    7: "Divorce", 8: "Divorce Filing", 9: "Annulment",
    10: "Alternate Marriage", 11: "Adopted", 12: "Birth", 13: "Death",
    14: "Adult Christening", 15: "Baptism", 16: "Bar Mitzvah",
    17: "Bat Mitzvah", 18: "Blessing", 19: "Burial", 20: "Cause Of Death",
    21: "Census", 22: "Christening", 23: "Confirmation", 24: "Cremation",
    25: "Degree", 26: "Education", 27: "Elected", 28: "Emigration",
    29: "First Communion", 30: "Immigration", 31: "Graduation",
    32: "Medical Information", 33: "Military Service", 34: "Naturalization",
    35: "Nobility Title", 36: "Number of Marriages", 37: "Occupation",
    38: "Ordination", 39: "Probate", 40: "Property", 41: "Religion",
    42: "Residence", 43: "Retirement", 44: "Will", 45: "Stillbirth",
}
FAMILY_REL_TYPE: Dict[int, str] = {
    0: "Married", 1: "Unmarried", 2: "Civil Union", 3: "Unknown", 4: "Custom",
}
EVENT_ROLE_TYPE: Dict[int, str] = {
    -1: "Unknown", 0: "Custom", 1: "Primary", 2: "Clergy", 3: "Celebrant",
    4: "Aide", 5: "Bride", 6: "Groom", 7: "Witness", 8: "Family",
    9: "Informant", 10: "Godparent", 11: "Father", 12: "Mother",
    13: "Parent", 14: "Child", 15: "Multiple birth", 16: "Friend",
    17: "Neighbor", 18: "Officiator",
}
CHILD_REF_TYPE: Dict[int, str] = {
    0: "None", 1: "Birth", 2: "Adopted", 3: "Stepchild",
    4: "Sponsored", 5: "Foster", 6: "Unknown", 7: "Custom",
}
NAME_TYPE: Dict[int, str] = {
    -1: "Unknown", 0: "Custom", 1: "Also Known As",
    2: "Birth Name", 3: "Married Name",
}
NAME_ORIGIN_TYPE: Dict[int, str] = {
    -1: "Unknown", 0: "Custom", 1: "", 2: "Inherited", 3: "Given", 4: "Taken",
    5: "Patronymic", 6: "Matronymic", 7: "Feudal", 8: "Pseudonym",
    9: "Patrilineal", 10: "Matrilineal", 11: "Occupation", 12: "Location",
}
PLACE_TYPE: Dict[int, str] = {
    -1: "Unknown", 0: "Custom", 1: "Country", 2: "State", 3: "County",
    4: "City", 5: "Parish", 6: "Locality", 7: "Street", 8: "Province",
    9: "Region", 10: "Department", 11: "Neighborhood", 12: "District",
    13: "Borough", 14: "Municipality", 15: "Town", 16: "Village",
    17: "Hamlet", 18: "Farm", 19: "Building", 20: "Number",
}
NOTE_TYPE: Dict[int, str] = {
    -1: "Unknown", 0: "Custom", 1: "General", 2: "Research", 3: "Transcript",
    4: "Person Note", 5: "Attribute Note", 6: "Address Note",
    7: "Association Note", 8: "LDS Note", 9: "Family Note", 10: "Event Note",
    11: "Event Reference Note", 12: "Source Note", 13: "Source Reference Note",
    14: "Place Note", 15: "Repository Note", 16: "Repository Reference Note",
    17: "Media Note", 18: "Media Reference Note", 19: "Child Reference Note",
    20: "Name Note", 21: "Source text", 22: "Citation", 23: "Report",
    24: "Html code", 25: "To Do", 26: "Link", 27: "Analysis",
}
REPOSITORY_TYPE: Dict[int, str] = {
    -1: "Unknown", 0: "Custom", 1: "Library", 2: "Cemetery", 3: "Church",
    4: "Archive", 5: "Album", 6: "Web site", 7: "Bookstore", 8: "Collection",
    9: "Safe",
}
URL_TYPE: Dict[int, str] = {
    -1: "Unknown", 0: "Custom", 1: "E-mail", 2: "Web Home",
    3: "Web Search", 4: "FTP",
}
ATTRIBUTE_TYPE: Dict[int, str] = {
    -1: "Unknown", 0: "Custom", 1: "Caste", 2: "Description",
    3: "Identification Number", 4: "National Origin", 5: "Number of Children",
    6: "Social Security Number", 7: "Nickname", 8: "Cause", 9: "Agency",
    10: "Age", 11: "Father Age", 12: "Mother Age", 13: "Witness", 14: "Time",
    15: "Occupation",
}
SOURCE_MEDIA_TYPE: Dict[int, str] = {
    -1: "Unknown", 0: "Custom", 1: "Audio", 2: "Book", 3: "Card",
    4: "Electronic", 5: "Fiche", 6: "Film", 7: "Magazine", 8: "Manuscript",
    9: "Map", 10: "Newspaper", 11: "Photo", 12: "Tombstone", 13: "Video",
}

# Types that are plain strings in the normalised objects
TYPE_MAPS: Dict[str, Dict[int, str]] = {
    "EventType": EVENT_TYPE,
    "FamilyRelType": FAMILY_REL_TYPE,
    "EventRoleType": EVENT_ROLE_TYPE,
    "ChildRefType": CHILD_REF_TYPE,
    "NameType": NAME_TYPE,
    "NameOriginType": NAME_ORIGIN_TYPE,
    "PlaceType": PLACE_TYPE,
    "NoteType": NOTE_TYPE,
    "RepositoryType": REPOSITORY_TYPE,
    "UrlType": URL_TYPE,
    "AttributeType": ATTRIBUTE_TYPE,
    "SrcAttributeType": {-1: "Unknown", 0: "Custom"},
    "SourceMediaType": SOURCE_MEDIA_TYPE,
}
_ALL_MAPS: Dict[str, Dict[int, str]] = {
    **TYPE_MAPS,
    "StyledTextTagType": {
        -1: "Unknown", 0: "bold", 1: "italic", 2: "underline", 3: "fontface",
        4: "fontsize", 5: "fontcolor", 6: "highlight", 7: "superscript",
        8: "link", 9: "strikethrough", 10: "subscript",
    },
}
TYPE_CLASSES = frozenset(_ALL_MAPS)

# Value of a custom type, where it is not 0
_CUSTOM: Dict[str, int] = {
    "FamilyRelType": 4, "ChildRefType": 7, "StyledTextTagType": -1,
}
# Value Gramps gives to a new object
_DEFAULT: Dict[str, int] = {
    "EventType": 12, "FamilyRelType": 3, "EventRoleType": 1, "ChildRefType": 1,
    "NameType": 2, "NameOriginType": 1, "PlaceType": -1, "NoteType": 1,
    "RepositoryType": 1, "UrlType": -1, "AttributeType": 3,
    "SrcAttributeType": -1, "SourceMediaType": 2, "StyledTextTagType": -1,
}
# Other spellings: Gramps XML says "Bas Mitzvah", earlier versions of this
# project said "HTML code".
_ALIASES: Dict[str, Dict[str, int]] = {
    "EventType": {"Bas Mitzvah": 17},
    "NoteType": {"HTML code": 24},
}
# Reason: earlier versions of this project wrote these numbers, which Gramps
# does not have, so their meaning is certain.
_RETIRED: Dict[str, Dict[int, str]] = {
    "RepositoryType": {
        10: "Computer Format", 11: "Audio/Video", 12: "Collection",
        13: "Miscellaneous",
    },
}
# fmt: on
_FORMER_NOTE_NAMES = frozenset(f"Unknown({value})" for value in range(22, 28))
_VALUES_BY_NAME: Dict[str, Dict[str, int]] = {
    cls: {**{name: value for value, name in names.items()}, **_ALIASES.get(cls, {})}
    for cls, names in _ALL_MAPS.items()
}
_UNNAMED = re.compile(r"Unknown\((-?\d+)\)")
_NUMBER = re.compile(r"\s*-?\d+\s*")


def type_name(obj: Any) -> str:
    """
    Convert a typed Gramps JSON object to its display string.

    Args:
        obj: Typed object with ``_class``, or a plain value.

    Returns:
        The custom text, the name of a standard type, or ``"Unknown(<value>)"``.
    """
    if not isinstance(obj, dict):
        return str(obj) if obj is not None else ""
    if obj.get("string"):
        return obj["string"]
    cls, value = obj.get("_class", ""), obj.get("value", -1)
    name = _ALL_MAPS.get(cls, {}).get(value)
    if name is None:
        name = _RETIRED.get(cls, {}).get(value, f"Unknown({value})")
    return name


def type_from_name(name: Optional[str], cls: str) -> Dict[str, Any]:
    """
    Convert a type name to a complete Gramps type object.

    Args:
        name: Name of the type, e.g. ``"Birth"``. A name Gramps does not have
            becomes a custom type with this text, an empty one the type Unknown,
            and None the type Gramps gives to a new object.
        cls: Gramps class name, e.g. ``"EventType"``.

    Returns:
        Dict like ``{"_class": "EventType", "value": 12, "string": ""}``.
    """
    if name is None:
        return {"_class": cls, "value": _DEFAULT[cls], "string": ""}
    values, custom = _VALUES_BY_NAME[cls], _CUSTOM.get(cls, 0)
    name = name.strip()
    unnamed = _UNNAMED.fullmatch(name)
    if name in values:
        value = values[name]
    elif not name:
        value = values["Unknown"]
    elif unnamed:
        # Reason: type_name() shows a number without a name like this.
        value = int(unnamed.group(1))
    else:
        value = custom
    is_custom = value == custom and bool(name) and name != "Unknown"
    return {"_class": cls, "value": value, "string": name if is_custom else ""}


def complete_type(
    value: Any, cls: str, path: str, strict: bool, default: Optional[str] = None
) -> Any:
    """
    Convert any form of a type to a complete Gramps type object.

    Args:
        value: Type name, number, or dict with or without ``_class``, ``value``
            and ``string``; None if there is no type.
        cls: Gramps class name.
        path: Where the value belongs, for the error message.
        strict: Whether to refuse a value that is no type; otherwise it is
            returned as it is.
        default: Name to use if there is no type, instead of Gramps' default.

    Returns:
        Complete type object. One that already is complete keeps its content.

    Raises:
        GrampsAPIError: If strict and the value is no type.
    """
    keys = {"_class", "value", "string"}
    source = value if isinstance(value, dict) else {"value": value}
    number, text = source.get("value"), source.get("string")
    if isinstance(number, float) and number.is_integer():
        number = int(number)
    if (
        isinstance(value, dict)
        and isinstance(number, str)
        and _NUMBER.fullmatch(number)
    ):
        number = int(number)
    if isinstance(number, str):
        # Reason: a name in the wrong key is still the name of the type.
        number, text = None, text or number
    if (
        not isinstance(text, (str, type(None)))
        or not (number is None or type(number) is int)
        or (number is None and text is None and set(source) - keys)
    ):
        if strict:
            raise GrampsAPIError(
                f"{path}: not a type: {value!r}. Give the name of the type as a string."
            )
        return value
    if number is None:
        return type_from_name(default if text is None else text, cls)
    if cls == "NoteType" and text in _FORMER_NOTE_NAMES:
        # Reason: earlier versions did not know these types, showed them like this
        # and wrote the text back as a custom type.
        return type_from_name(text, cls)
    if not text:
        names = _RETIRED.get(cls, {})
        if cls == "SrcAttributeType" and number not in _ALL_MAPS[cls]:
            # Reason: sources and citations have no standard types; this number
            # is one of the attributes of persons, families, events and media.
            names = ATTRIBUTE_TYPE
        if number in names:
            return type_from_name(names[number], cls)
        if text is None and number == _CUSTOM.get(cls, 0):
            return type_from_name("", cls)
    return {"_class": cls, "value": number, "string": text or ""}

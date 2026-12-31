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
Combining the data of two places that the user considers to be the same.

As Place.merge() in gramps.gen.lib, this keeps the name of the other place as an
alternate name and adds its lists. Gramps drops code, coordinates and type of the
other place; here empty fields are filled, and different values are reported.
"""

from copy import deepcopy
from typing import Any, List, Optional, Tuple

from .._gramps_objects import complete_object
from .details import (
    _canonical,
    append_to_list,
    combine_details,
    get_entries,
    get_list,
    merge_references,
    merge_tags,
    ref_target,
    type_key,
)
from .family_details import _merge_fields
from .names import _value_key

_TYPES = {"place_type": "PlaceType"}
_COORDINATES = ("lat", "long")
# Fields that are combined on their own or identify the record
_SPECIAL_FIELDS = frozenset(
    "_class handle gramps_id change private title name alt_names placeref_list "
    "alt_loc lat long urls media_list citation_list note_list tag_list".split()
)


def _text(value: Any) -> str:
    """Return a text field without surrounding spaces, or an empty string."""
    return str(value).strip() if value is not None else ""


def _objects(cls: str, entries: list) -> List[dict]:
    """
    Return the entries of a list as complete Gramps objects.

    Args:
        cls: Class of the entries, e.g. "PlaceName".
        entries: Stored entries; not modified.

    Returns:
        New dicts, without null entries.
    """
    # Reason: earlier versions of the MCP tools stored alternate names and
    # places as plain strings and left out _class and empty fields.
    return [
        complete_object(cls, deepcopy(entry), strict=False)
        for entry in entries
        if isinstance(entry, (dict, str))
    ]


def place_name(place: dict) -> str:
    """
    Return the name of a place, or its title if it has none.

    Args:
        place: Place JSON.

    Returns:
        Text for the user, "?" if there is neither.
    """
    names = _objects("PlaceName", [place.get("name")])
    value = _text(names[0].get("value")) if names else ""
    return value or _text(place.get("title")) or "?"


def _is_covered(name: dict, stored: List[dict]) -> bool:
    """
    Check whether leaving out a place name loses nothing.

    Args:
        name: Complete PlaceName dict.
        stored: Complete PlaceName dicts the place already has.

    Returns:
        True if one of them has the same text, and also the language, the date
        and any other data unless the name has none.
    """
    language, date = _text(name.get("lang")), _value_key("date", name.get("date"))
    # Reason: Gramps knows no other keys, but earlier writes may have stored some,
    # such as citations.
    extra = {
        key: value
        for key, value in name.items()
        if key not in ("_class", "value", "lang", "date") and _value_key(key, value)
    }
    return any(
        _text(name.get("value")) == _text(other.get("value"))
        and all(value == other.get(key) for key, value in extra.items())
        and language in ("", _text(other.get("lang")))
        and (date is None or date == _value_key("date", other.get("date")))
        for other in stored
    )


def _merge_place_names(place: dict, other: dict) -> List[str]:
    """
    Add the name and the alternate names of another place as alternate names.

    Args:
        place: Place JSON, modified in place.
        other: Place JSON that is going to be deleted; not modified.

    Returns:
        Descriptions of the changes.
    """
    changes: List[str] = []
    names = _objects("PlaceName", [other.get("name")])
    own = _objects("PlaceName", [place.get("name")])
    if names and _text(names[0]["value"]) and not (own and _text(own[0]["value"])):
        place["name"] = own_name = names.pop()
        own = [own_name]
        changes.append("name taken over")
        if not _text(place.get("title")):
            # Reason: as for a new place, the tools show a place by its title.
            place["title"] = own_name["value"]
    stored = own + _objects("PlaceName", get_list(place, "alt_names"))
    added: List[str] = []
    for name in names + _objects("PlaceName", get_list(other, "alt_names")):
        if _text(name.get("value")) and not _is_covered(name, stored):
            append_to_list(place, "alt_names", name)
            stored.append(name)
            added.append(repr(name["value"]))
    if added:
        changes.append(f"+{len(added)} alt_names: {', '.join(added)}")
    return changes


def _dropped_title(place: dict, other: dict) -> List[str]:
    """
    Report the title of the other place unless it says nothing new.

    Args:
        place: Place JSON with the merged names.
        other: Place JSON that is going to be deleted.

    Returns:
        One line, or nothing.
    """
    # Reason: an empty title is not filled. It usually is the name followed by
    # the enclosing places, and those of the loser are not taken over.
    names = _objects("PlaceName", [place.get("name"), *get_list(place, "alt_names")])
    title = _text(other.get("title"))
    known = {"", _text(place.get("title")), *(_text(n.get("value")) for n in names)}
    if title in known:
        return []
    kept = _text(place.get("title"))
    return [f"Different title: kept {kept!r}, dropped {title!r}"]


def _merge_coordinates(place: dict, other: dict) -> Tuple[List[str], List[str]]:
    """
    Take over latitude and longitude together, or not at all.

    Args:
        place: Place JSON, modified in place.
        other: Place JSON that is going to be deleted; not modified.

    Returns:
        Descriptions of the changes, and of what is dropped.
    """
    own, new = ([_text(p.get(n)) for n in _COORDINATES] for p in (place, other))
    if all(value in ("", known) for value, known in zip(new, own)):
        return [], []
    # Reason: a latitude of one place and a longitude of another are a third
    # place. A half is completed only if the other place has the same half.
    if all(value in ("", known) for value, known in zip(own, new)):
        for name in _COORDINATES:
            place[name] = other.get(name) or ""
        return ["coordinates taken over"], []
    texts = [f"lat {pair[0] or '-'} long {pair[1] or '-'}" for pair in (own, new)]
    return [], [f"Different coordinates: kept {texts[0]}, dropped {texts[1]}"]


def _merge_locations(place: dict, other: dict) -> List[str]:
    """
    Add the alternate locations of another place.

    Args:
        place: Place JSON, modified in place.
        other: Place JSON that is going to be deleted; not modified.

    Returns:
        Descriptions of the changes.
    """
    known = [_canonical(x) for x in _objects("Location", get_entries(place, "alt_loc"))]
    added = 0
    for location in _objects("Location", get_entries(other, "alt_loc")):
        empty = not any(v for k, v in location.items() if k != "_class")
        if not empty and _canonical(location) not in known:
            append_to_list(place, "alt_loc", location)
            known.append(_canonical(location))
            added += 1
    return [f"+{added} alt_loc"] if added else []


def _url_key(url: dict) -> tuple:
    """Return what identifies a complete Url dict; as in Gramps, not its privacy."""
    return type_key(url.get("type")), _text(url.get("path")), _text(url.get("desc"))


def _merge_urls(place: dict, other: dict) -> List[str]:
    """
    Add the URLs of another place; an equal one only passes on its privacy.

    Args:
        place: Place JSON, modified in place.
        other: Place JSON that is going to be deleted; not modified.

    Returns:
        Descriptions of the changes.
    """
    changes: List[str] = []
    added = 0
    for url in _objects("Url", get_entries(other, "urls")):
        urls = get_list(place, "urls")
        keys = [[_url_key(u) for u in _objects("Url", [entry])] for entry in urls]
        if [_url_key(url)] not in keys:
            append_to_list(place, "urls", url)
            added += 1
            continue
        index = keys.index([_url_key(url)])
        if isinstance(urls[index], str):
            urls[index] = _objects("Url", [urls[index]])[0]
        changes += [f"urls: {text}" for text in combine_details(urls[index], url)]
    return ([f"+{added} urls"] if added else []) + changes


def combine_places(place: dict, other: dict) -> Tuple[List[str], List[str]]:
    """
    Add everything another place holds to a place, except its enclosing places.

    Args:
        place: Place JSON to keep, modified in place.
        other: Place JSON that is going to be deleted; not modified.

    Returns:
        Descriptions of the changes, and one line per value that is dropped.
    """
    changes = _merge_place_names(place, other)
    dropped = _dropped_title(place, other)
    filled, conflicts = _merge_fields(place, other, _TYPES, _SPECIAL_FIELDS)
    dropped += [
        f"Different {name}: kept {kept}, dropped {lost}"
        for name, kept, lost, _ in conflicts
    ]
    coordinates, different = _merge_coordinates(place, other)
    dropped += different
    changes += filled + coordinates
    changes += _merge_locations(place, other) + _merge_urls(place, other)
    changes += combine_details(place, other) + merge_tags(place, other)
    return changes + merge_references(place, other, "media_list")[0], dropped


def enclosing_places(place: dict) -> List[dict]:
    """
    Return the links of a place to the places that enclose it.

    Args:
        place: Place JSON; not modified.

    Returns:
        Complete PlaceRef dicts that refer to a place.
    """
    refs = _objects("PlaceRef", get_entries(place, "placeref_list"))
    return [ref for ref in refs if ref_target(ref)]


def same_enclosure(ref: dict, other: dict) -> bool:
    """
    Check whether two links mean the same place at the same time.

    Args:
        ref: Complete PlaceRef dict.
        other: Complete PlaceRef dict.

    Returns:
        True if handle and date are equal.
    """
    dates = [_value_key("date", r.get("date")) for r in (ref, other)]
    return ref_target(ref) == ref_target(other) and dates[0] == dates[1]


def replace_enclosing_place(place: dict, old: str, new: str) -> Optional[List[str]]:
    """
    Let a place lie in another place instead of the one that is deleted.

    Args:
        place: Place JSON, modified in place.
        old: Handle of the deleted place.
        new: Handle of the place that replaces it.

    Returns:
        Descriptions of what is not obvious, or None if the place does not lie
        in the old one.
    """
    if not any(ref_target(ref) == old for ref in enclosing_places(place)):
        return None
    entries = get_list(place, "placeref_list")
    result: List[Any] = []
    seen: List[dict] = []
    for entry in entries:
        refs = enclosing_places({"placeref_list": [entry]})
        if refs and ref_target(refs[0]) in (old, new):
            entry = {**refs[0], "ref": new}
            if any(same_enclosure(entry, other) for other in seen):
                continue
            seen.append(entry)
        result.append(entry)
    place["placeref_list"] = result
    return ["already lay in the winner"] if len(result) < len(entries) else []

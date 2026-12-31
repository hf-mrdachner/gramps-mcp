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
Combining the details of two Gramps objects that become one.

The rules follow the is_equivalent() and merge() methods of the classes in
gramps.gen.lib: two references are the same if they agree in handle and role
(events), region (media) or relationship (persons). Their notes, citations,
attributes and privacy are combined; any other pair is kept as two references.
Unlike Gramps, an empty value is no difference, the other one is used instead.
"""

import json
from copy import deepcopy
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

_ROLE_UNKNOWN = -1
_ROLE_PRIMARY = 1
_TYPE_CUSTOM = 0
_INDEX_FIELDS = ("birth_ref_index", "death_ref_index")


def get_list(obj: dict, field: str) -> list:
    """
    Return a list field of a Gramps object, treating null like an empty list.

    Args:
        obj: Gramps JSON dict.
        field: Name of the list field.

    Returns:
        The stored list, or a new empty list if the field is missing or null.
    """
    # Reason: the default of dict.get() applies only to a missing key, not to
    # a key whose value is null.
    return obj.get(field) or []


def get_entries(obj: dict, field: str) -> list:
    """
    Return the entries of a list field without those that are null.

    Args:
        obj: Gramps JSON dict.
        field: Name of the list field.

    Returns:
        New list with the stored entries, empty if the field is missing or null.
        Positions differ from the stored list if that has null entries.
    """
    return [entry for entry in get_list(obj, field) if entry is not None]


def append_to_list(obj: dict, field: str, item: Union[dict, str]) -> None:
    """
    Append an item to a list field, creating the list if it is missing or null.

    Args:
        obj: Gramps JSON dict, modified in place.
        field: Name of the list field.
        item: Entry to append.
    """
    if obj.get(field) is None:
        obj[field] = []
    obj[field].append(item)


def ref_target(ref: Optional[dict]) -> Optional[str]:
    """
    Return the handle a reference points to.

    Args:
        ref: Entry of a reference list, possibly null or without a handle.

    Returns:
        The handle, or None if the entry refers to nobody.
    """
    return (ref or {}).get("ref") or None


def type_key(value: Any) -> Any:
    """
    Return what identifies a Gramps type such as a role or attribute type.

    Args:
        value: Type object, or the bare value some writers store.

    Returns:
        The bare value, or a tuple with the text of a custom type.
    """
    if not isinstance(value, dict):
        return value
    # Reason: like Gramps, compare the text of custom types only.
    if value.get("value") == _TYPE_CUSTOM:
        return (_TYPE_CUSTOM, value.get("string") or "")
    return value.get("value")


def _role_key(ref: dict) -> Any:
    """Return the role of an event reference, or None if it is not known."""
    key = type_key(ref.get("role"))
    if key is None:
        # Reason: Gramps creates references with the role Primary.
        return _ROLE_PRIMARY
    return None if key in (_ROLE_UNKNOWN, (_TYPE_CUSTOM, "")) else key


def _rect_key(ref: dict) -> Optional[tuple]:
    """Return the region of a media reference, or None for the whole image."""
    rect = ref.get("rect") or ()
    if len(rect) == 4:
        # Reason: Gramps reads missing corners this way and treats both
        # rectangles below as "no region".
        rect = [d if c is None else c for c, d in zip(rect, (0, 0, 100, 100))]
        if rect in ([0, 0, 0, 0], [0, 0, 100, 100]):
            return None
    return tuple(rect) or None


def _rel_key(ref: dict) -> Optional[str]:
    """Return the relationship of a person reference, or None if empty."""
    return ref.get("rel") or None


# Reference list -> property that tells two references to one object apart
_DISTINCTIONS: Dict[str, Tuple[str, Callable[[dict], Any]]] = {
    "event_ref_list": ("role", _role_key),
    "media_list": ("rect", _rect_key),
    "person_ref_list": ("rel", _rel_key),
}
REFERENCE_FIELDS = frozenset(_DISTINCTIONS)


def _canonical(item: dict) -> str:
    """Return a text that is equal for objects with equal properties."""
    return json.dumps(item, sort_keys=True)


def _merge_attributes(kept: dict, other: dict) -> List[str]:
    """
    Add the attributes of one object to another.

    Args:
        kept: Gramps JSON dict, modified in place.
        other: Gramps JSON dict whose attributes are added.

    Returns:
        Descriptions of the changes made to kept.
    """
    changes: List[str] = []
    added = 0
    own = get_entries(kept, "attribute_list")
    for attribute in get_entries(other, "attribute_list"):
        key = (type_key(attribute.get("type")), attribute.get("value"))
        same = [a for a in own if (type_key(a.get("type")), a.get("value")) == key]
        if same:
            details = combine_details(same[0], attribute)
            changes += [f"attribute_list: {d}" for d in details]
        else:
            append_to_list(kept, "attribute_list", deepcopy(attribute))
            added += 1
    return ([f"+{added} attribute_list"] if added else []) + changes


def combine_details(kept: dict, other: dict) -> List[str]:
    """
    Add citations, notes, attributes and privacy of one object to another.

    Works on every Gramps object that has these properties. The other object is
    not modified and shares no data with the result.

    Args:
        kept: Gramps JSON dict, modified in place.
        other: Gramps JSON dict that is going to be dropped.

    Returns:
        Descriptions of the changes, empty if kept already had everything.
    """
    changes: List[str] = []
    for field in ("citation_list", "note_list"):
        added = 0
        for handle in get_entries(other, field):
            if handle not in get_list(kept, field):
                append_to_list(kept, field, handle)
                added += 1
        if added:
            changes.append(f"+{added} {field}")
    changes += _merge_attributes(kept, other)
    if other.get("private") and not kept.get("private"):
        kept["private"] = True
        changes.append("now private")
    elif kept.get("private") and not other.get("private"):
        changes.append("stays private, the other was public")
    return changes


def merge_tags(kept: dict, other: dict) -> List[str]:
    """
    Add the tags of one object to another.

    Args:
        kept: Gramps JSON dict, modified in place.
        other: Gramps JSON dict whose tags are added; not modified.

    Returns:
        Descriptions of the changes, empty if kept already had all tags.
    """
    own = set(get_list(kept, "tag_list"))
    tags = [tag for tag in get_entries(other, "tag_list") if tag not in own]
    for tag in dict.fromkeys(tags):
        append_to_list(kept, "tag_list", tag)
    return [f"+{len(set(tags))} tag_list"] if tags else []


def reference_values(obj: dict, field: str) -> List[Any]:
    """
    Return the distinguishing value of each entry of a reference list.

    Args:
        obj: Gramps JSON dict that owns the list.
        field: One of REFERENCE_FIELDS.

    Returns:
        One value per entry, None where it is empty.
    """
    get_value = _DISTINCTIONS[field][1]
    values = [get_value(ref or {}) for ref in get_list(obj, field)]
    if field == "event_ref_list":
        for index in (obj.get(name) for name in _INDEX_FIELDS):
            # Reason: a birth or death is the person's own event even if the
            # role is unknown; it must not become one they only witnessed.
            if index is not None and 0 <= index < len(values):
                if values[index] is None:
                    values[index] = _ROLE_PRIMARY
    return values


def merge_references(
    kept: dict, other: dict, field: str
) -> Tuple[List[str], Dict[int, int]]:
    """
    Merge the references of one object into the same list of another.

    Args:
        kept: Gramps JSON dict, modified in place.
        other: Gramps JSON dict whose references are added; not modified.
        field: One of REFERENCE_FIELDS.

    Returns:
        Tuple of the descriptions of all changes, and the position in the merged
        list of each entry of the other list.
    """
    key, get_value = _DISTINCTIONS[field]
    added = 0
    details: List[str] = []
    positions: Dict[int, int] = {}
    # Reason: as in Gramps, entries are only merged into those kept already
    # had, so that two references of the other object stay two. For the same
    # reason, only one entry is merged into another in spite of a different value.
    values = reference_values(kept, field)
    other_values = reference_values(other, field)

    for idx, ref in enumerate(get_list(other, field)):
        handle, value = ref_target(ref), other_values[idx]
        refs = get_list(kept, field)
        # Reason: two entries that refer to nobody are not the same reference.
        same = [
            i for i in range(len(values)) if handle and ref_target(refs[i]) == handle
        ]
        match = next((i for i in same if values[i] == value), None)
        if match is None:
            free = [i for i in same if i not in positions.values()]
            match = next((i for i in free if None in (values[i], value)), None)
        if match is not None:
            changes = combine_details(refs[match], ref)
            if get_value(refs[match]) is None and get_value(ref) is not None:
                refs[match][key] = deepcopy(ref.get(key))
                changes.append(f"{key} taken over")
            if values[match] is None:
                # Reason: also if both roles are unknown, but the other one is a
                # birth or death.
                values[match] = value
            if changes:
                details.append(f"{field} {handle}: {'; '.join(changes)}")
            positions[idx] = match
            continue
        equal = [i for i, r in enumerate(refs) if _canonical(r) == _canonical(ref)]
        if equal:
            positions[idx] = equal[0]
            continue
        append_to_list(kept, field, deepcopy(ref))
        added += 1
        positions[idx] = len(kept[field]) - 1
        if same:
            details.append(f"{field} {handle}: kept both, different {key}")
    return ([f"+{added} {field}"] if added else []) + details, positions


def replace_reference(obj: dict, field: str, old: str, new: str) -> Optional[List[str]]:
    """
    Let an object refer to another record instead of the one that is deleted.

    If it already refers to the new record, both references are merged. The
    birth_ref_index and death_ref_index of a person follow their event.

    Args:
        obj: Gramps JSON dict that owns the list, modified in place.
        field: One of REFERENCE_FIELDS.
        old: Handle of the deleted record.
        new: Handle of the record that replaces it.

    Returns:
        Descriptions of the details that were combined, or None if the object
        does not refer to the old record.
    """
    refs = get_list(obj, field)
    old_at = [i for i, ref in enumerate(refs) if ref_target(ref) == old]
    if not old_at:
        return None
    if not any(ref_target(ref) == new for ref in refs):
        obj[field] = [
            {**ref, "ref": new} if ref_target(ref) == old else ref for ref in refs
        ]
        return []
    kept_at = [i for i in range(len(refs)) if i not in old_at]
    kept: dict = {field: [refs[i] for i in kept_at]}
    moved: dict = {field: [{**refs[i], "ref": new} for i in old_at]}
    if field == "event_ref_list":
        # Reason: both lists are shorter, and merge_references() needs to know
        # which entry is the birth or death.
        for name in _INDEX_FIELDS:
            for part, positions in ((kept, kept_at), (moved, old_at)):
                if obj.get(name) in positions:
                    part[name] = positions.index(obj[name])
    changes, merged_at = merge_references(kept, moved, field)
    obj[field] = kept[field]
    for name in _INDEX_FIELDS:
        if name in moved:
            obj[name] = merged_at[moved[name]]
        elif name in kept:
            obj[name] = kept[name]
    return changes


def replace_nested_handle(obj: Any, field: str, old: str, new: str) -> bool:
    """
    Replace a handle in all lists of one name, at any depth of an object.

    Names, addresses, attributes and references have citations and notes of
    their own, so all of these lists are searched.

    Args:
        obj: Gramps JSON dict, or any value inside it; modified in place.
        field: Name of the lists, "citation_list" or "note_list".
        old: Handle of the deleted record.
        new: Handle of the record that replaces it; it is listed only once in
            each list that had the old one.

    Returns:
        True if anything was replaced.
    """
    if isinstance(obj, list):
        # Reason: a list and not a generator, because any() would stop early.
        return any([replace_nested_handle(item, field, old, new) for item in obj])
    if not isinstance(obj, dict):
        return False
    changed = False
    for name, value in obj.items():
        if name != field:
            changed |= replace_nested_handle(value, field, old, new)
        elif isinstance(value, list) and old in value:
            first = min(value.index(handle) for handle in (old, new) if handle in value)
            obj[name] = [
                new if i == first else handle
                for i, handle in enumerate(value)
                if i == first or handle not in (old, new)
            ]
            changed = True
    return changed


def merge_event_indices(
    kept: dict, other: dict, positions: Dict[int, int]
) -> List[str]:
    """
    Set birth_ref_index and death_ref_index after merging the event references.

    Args:
        kept: Person JSON with the merged event_ref_list, modified in place.
        other: Person JSON whose indices are adopted where kept has none.
        positions: Positions returned by merge_references().

    Returns:
        Descriptions of the changes.
    """
    changes: List[str] = []
    refs = get_list(kept, "event_ref_list")
    for field in _INDEX_FIELDS:
        adopted = kept[field] in (None, -1) and other[field] in positions
        index = positions[other[field]] if adopted else kept[field]
        if index is None or not 0 <= index < len(refs):
            continue
        if adopted and not ref_target(refs[index]):
            # Reason: a null entry is no birth or death.
            continue
        if _role_key(refs[index] or {}) not in (None, _ROLE_PRIMARY):
            # Reason: if both roles are kept, the person's own reference counts.
            index = next(
                (
                    i
                    for i, ref in enumerate(refs)
                    if ref_target(ref) == ref_target(refs[index])
                    and _role_key(ref or {}) == _ROLE_PRIMARY
                ),
                index,
            )
        if adopted:
            changes.append(f"adopted {field}")
        elif index != kept[field]:
            changes.append(f"{field} moved to the primary reference")
        kept[field] = index
    return changes

"""
Decides from Gramps data who counts as living.

Pure rule without database access; _privacy_local.py feeds it with the data of
the SQLite and XML backends.
"""

import datetime
import re
from typing import Callable, List, Optional

# Persons born at least this many years ago count as deceased.
MAX_AGE = 120

# Roles that make an event "the person's own" (EventRoleType ints as stored in
# SQLite, strings as returned by the XML and Web backends). A living witness
# does not make a deceased person's burial private.
_PRINCIPAL_ROLES = {
    -1, 1, 5, 6, 8, "Unknown", "Primary", "Bride", "Groom", "Family", "",
}

# Roles of somebody else's event (built-in Gramps roles as int and string).
_OTHER_ROLES = {
    2, 3, 4, 7, 9, 10, 11, 12, 13, 15, 16, 17, 18,
    "Clergy", "Celebrant", "Aide", "Witness", "Informant", "Godparent", "Father",
    "Mother", "Parent", "Multiple birth", "Friend", "Neighbor", "Officiator",
}
_OWN_ROLES = {-1, 1, "Unknown", "Primary", ""}
_CHILD_ROLES = {14, "Child"}
_BIRTH_TYPES = {12, "Birth"}
_DEATH_TYPES = {13, 19, 24, "Death", "Burial", "Cremation"}


def _type_value(value):
    """Return the int or string behind a raw or normalised Gramps type."""
    return value.get("value") if isinstance(value, dict) else value


def _role(ref: dict):
    """Return the role of an event reference; a missing one means Primary."""
    role = _type_value(ref.get("role", 1))
    return 1 if role is None else role


def _is_birth(event: Optional[dict]) -> bool:
    """Return True for a birth event, raw or normalised."""
    return bool(event) and _type_value(event.get("type")) in _BIRTH_TYPES


def _own_events(
    person: dict, get_event: Callable, types: set, is_own: Callable
) -> List[dict]:
    """Return the person's events of the given types whose role passes is_own."""
    found = []
    for ref in person.get("event_ref_list") or []:
        if is_own(_role(ref)):
            event = get_event(ref.get("ref", ""))
            if event and _type_value(event.get("type")) in types:
                found.append(event)
    return found


def _is_deceased(person: dict, get_event: Optional[Callable]) -> bool:
    """
    Return True if the person has a death (or burial) event of their own.

    Reason: the stored death_ref_index alone is no proof. It can be out of date
    or point to a death at which the person was only an informant.
    """
    if get_event:
        return bool(
            _own_events(person, get_event, _DEATH_TYPES, _OWN_ROLES.__contains__)
        )
    index = person.get("death_ref_index", -1)
    refs = person.get("event_ref_list") or []
    return index >= 0 and (index >= len(refs) or _role(refs[index]) in _OWN_ROLES)


# Upper estimates for converting years to Gregorian, by Gramps calendar number.
_TO_GREGORIAN = {
    0: lambda year: year,  # Gregorian
    1: lambda year: year,  # Julian
    2: lambda year: year - 3760,  # Hebrew
    3: lambda year: year + 1792,  # French Republican
    4: lambda year: year + 622,  # Persian
    5: lambda year: int(year * 0.970229 + 622.6),  # Islamic (lunar years)
    6: lambda year: year,  # Swedish
}

# Date modifiers without an end date, and the years Gramps itself adds to them
# (default of its "behavior.date-after-range" setting).
_OPEN_ENDED = (2, 7)  # after, from
_OPEN_ENDED_YEARS = 50


# A standalone year in a free-text date, or a decade such as 1850s or 1850er.
_TEXT_YEAR = re.compile(r"(?<!\d)(1\d{3}|20\d{2})(?!\d)(s\b|er\b)?")
_TEXT_OPEN_ENDED = re.compile(r"\b(after|from|since|nach|ab|seit)\b", re.IGNORECASE)


def _latest_text_year(text: str) -> Optional[int]:
    """Return the latest year a free-text date can mean, or None if it has none."""
    years = [int(y) + (9 if decade else 0) for y, decade in _TEXT_YEAR.findall(text)]
    if not years:
        return None
    return max(years) + (_OPEN_ENDED_YEARS if _TEXT_OPEN_ENDED.search(text) else 0)


def _latest_year(date: dict) -> Optional[int]:
    """Return the latest Gregorian year a date can mean, or None if unknown."""
    dateval = date.get("dateval") or []
    # Reason: ranges and spans hold a second [day, month, year] at index 4.
    years = [
        dateval[i]
        for i in (2, 6)
        if len(dateval) > i and isinstance(dateval[i], int) and dateval[i] > 0
    ]
    convert = _TO_GREGORIAN.get(date.get("calendar") or 0)
    if not years:
        # Reason: SQLite stores free text as "text", the XML parser as "string".
        return _latest_text_year(date.get("text") or date.get("string") or "")
    if convert is None:
        return None
    extra = _OPEN_ENDED_YEARS if date.get("modifier") in _OPEN_ENDED else 0
    return convert(max(years)) + extra


def _extract_birth_year(
    person_data: dict, get_event: Optional[Callable] = None
) -> Optional[int]:
    """
    Extract the (latest possible) birth year from a person's birth event.

    Args:
        person_data (dict): Person data dict.
        get_event (Optional[Callable]): Looks up an event dict by handle. Without
            it only events embedded via extend=all can be used.

    Returns:
        Optional[int]: Birth year, or None if not determinable.
    """
    if get_event and person_data.get("event_ref_list"):
        # Reason: like the death index, the stored birth index can be wrong. A
        # custom role may mean midwife, so it does not tell the person's age.
        births = _own_events(
            person_data, get_event, _BIRTH_TYPES, _OWN_ROLES.__contains__
        ) or _own_events(
            person_data, get_event, _BIRTH_TYPES, _CHILD_ROLES.__contains__
        )
        return _latest_year(births[0].get("date") or {}) if births else None
    birth_ref_index = person_data.get("birth_ref_index", -1)
    if birth_ref_index < 0:
        return None
    events = person_data.get("extended", {}).get("events", [])
    if birth_ref_index >= len(events):
        return None
    return _latest_year(events[birth_ref_index].get("date") or {})


def _is_living_local(person_data: dict, get_event: Optional[Callable] = None) -> bool:
    """
    Determine living status from person data without API calls.

    Rule: deceased if there is a death event. Potentially alive if birth year is
    within the last 120 years. Conservative (living) when birth year is unknown.

    Args:
        person_data (dict): Person data dict.
        get_event (Optional[Callable]): Looks up an event dict by handle.

    Returns:
        bool: True if the person should be treated as living.
    """
    if _is_deceased(person_data, get_event):
        return False
    birth_year = _extract_birth_year(person_data, get_event)
    if birth_year is not None:
        return birth_year > (datetime.date.today().year - MAX_AGE)
    return True  # Reason: no death and no usable birth year — conservative

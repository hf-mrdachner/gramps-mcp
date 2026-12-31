"""
Decides from Gramps data who counts as living.

Pure rule without database access; _privacy_local.py feeds it with the data of
the SQLite and XML backends.
"""

import datetime
import re
import unicodedata
from typing import Callable, Dict, Iterable, List, Optional, Set, Tuple

# Persons born at least this many years ago count as deceased.
MAX_AGE = 120

# Extra years required when only relatives show that a person is historical.
# Reason: a single wrong link or date must not expose somebody.
_RELATIVES_MARGIN = 20

# Years between the birth of a parent and that of a child
_MIN_PARENT_AGE = 12
_MAX_MOTHER_AGE = 60
_MAX_FATHER_AGE = 90

# Roles that make an event "the person's own" (EventRoleType ints as stored in
# SQLite, strings as returned by the XML and Web backends). A living witness
# does not make a deceased person's burial private.
_PRINCIPAL_ROLES = {
    -1, 1, 5, 6, 8, "Unknown", "Primary", "Bride", "Groom", "Family", "",
}

# Roles of somebody else's event (built-in Gramps roles as int and string).
_OTHER_ROLES = {
    2, 3, 4, 7, 9, 10, 11, 12, 13, 16, 17, 18,
    "Clergy", "Celebrant", "Aide", "Witness", "Informant", "Godparent", "Father",
    "Mother", "Parent", "Friend", "Neighbor", "Officiator",
}
_OWN_ROLES = {-1, 1, "Unknown", "Primary", ""}
# Roles of somebody who was born at a birth not entered as Primary. Reason: twins
# can share one birth event, which is then private as long as one of them lives.
_CHILD_ROLES = {14, 15, "Child", "Multiple birth"}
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
        if ref and is_own(_role(ref)):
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
    index = person.get("death_ref_index")
    if index is None or index < 0:
        return False
    refs = person.get("event_ref_list") or []
    # Reason: a null reference proves no death, so the person stays protected.
    return index >= len(refs) or bool(refs[index]) and _role(refs[index]) in _OWN_ROLES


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


# Free-text dates count only if the whole text is understood. Reason: a record
# number or half a range taken for an early year would expose a living person.
_MONTH = (
    r"(?:jan(?:uary?|uar)?|jän(?:ner)?|feb(?:ruary|ruar)?|m(?:ar(?:ch)?|är(?:z)?|rz)"
    r"|apr(?:il)?|ma[iy]|june?|juni|july?|juli|aug(?:ust)?|sept?(?:ember)?"
    r"|o[ck]t(?:ober)?|nov(?:ember)?|de[cz](?:ember)?)\.?"
)
_YEAR = r"((?:1[5-9]|20)\d\d)(ern?(?: jahren?)?|'?s)?"
_TEXT_DATE = (
    rf"(?:(?:\d\d?\.? )?{_MONTH} |{_MONTH} \d\d?,? |\d\d?\. ?\d\d?\. ?)?{_YEAR}"
    r"(?:-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01]))?"
)
_TEXT_PREFIX = (
    r"(?:(ab|after|from|nach|seit|since) |(?:about|abt\.?|bef\.?|before|between|bis"
    r"|ca\.?|circa|etwa|in den|in the|in|um|vor|zwischen) ?)?"
)
_TEXT_PATTERN = re.compile(
    rf"{_TEXT_PREFIX}{_TEXT_DATE}(?: ?(?:-|–|/|und|and|bis|to) ?{_TEXT_DATE})?",
    re.IGNORECASE,
)
_RANGE_WORDS = ("between", "zwischen")
_ANY_YEAR = re.compile(r"(?<!\d)(?:1[5-9]|20)\d\d(?!\d)")
_WESTERN_CALENDARS = (0, 1, 6)


def _year_with_suffix(year: str, suffix: Optional[str]) -> int:
    """Return the last year of a decade such as 1850s, or the year itself."""
    if not suffix:
        return int(year)
    # Reason: 1800s usually means the century, not only 1800 to 1809.
    return int(year) + (99 if year.endswith("00") else 9)


def _latest_text_year(text: str) -> Optional[int]:
    """Return the latest year of a free-text date, None if not fully understood."""
    text = " ".join(unicodedata.normalize("NFC", text).split())
    match = _TEXT_PATTERN.fullmatch(text)
    if not match:
        return None
    open_ended, *found = match.groups()
    years = [
        _year_with_suffix(year, suffix)
        for year, suffix in zip(found[::2], found[1::2])
        if year
    ]
    if len(years) < 2 and text.lower().startswith(_RANGE_WORDS):
        return None  # the end of the range is missing
    return max(years) + (_OPEN_ENDED_YEARS if open_ended else 0)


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
        if (date.get("calendar") or 0) not in _WESTERN_CALENDARS:
            return None
        # Reason: SQLite stores free text as "text", the XML parser as "string".
        return _latest_text_year(date.get("text") or date.get("string") or "")
    if convert is None:
        return None
    extra = _OPEN_ENDED_YEARS if date.get("modifier") in _OPEN_ENDED else 0
    return convert(max(years)) + extra


def _birth_year(event: dict) -> Optional[int]:
    """
    Return the latest year of a birth event, or None if unknown.

    Reason: a free text that is not fully understood must not make a person
    historical, but a recent year in it still protects them.
    """
    date = event.get("date") or {}
    year = _latest_year(date)
    if year is None:
        text = date.get("text") or date.get("string") or ""
        latest = max(map(int, _ANY_YEAR.findall(text)), default=0)
        if latest > datetime.date.today().year - MAX_AGE:
            return latest
    return year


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
        # Reason: with several birth events the latest keeps the person protected.
        years = [_birth_year(birth) for birth in births]
        return max((year for year in years if year is not None), default=None)
    birth_ref_index = person_data.get("birth_ref_index")
    if birth_ref_index is None or birth_ref_index < 0:
        return None
    events = person_data.get("extended", {}).get("events", [])
    if birth_ref_index >= len(events):
        return None
    return _birth_year(events[birth_ref_index])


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


_BIRTH_RELATIONS = {1, "Birth", "", None}

# A parent link: (parent handle, True for the father)
_Parents = Dict[str, List[Tuple[str, bool]]]


def _lower(bounds: Dict[str, int], handle: str, year: int) -> None:
    """Record a latest possible year unless a lower one is already known."""
    if year < bounds.get(handle, year + 1):
        bounds[handle] = year


def _peel(handles: Iterable[str], before: dict, after: dict) -> List[str]:
    """
    Return the handles in an order in which everything in before comes first.

    Handles inside a loop, or behind one, are missing from the result.
    """
    waiting = {h: len(before.get(h, ())) for h in handles}
    ready = [h for h, count in waiting.items() if not count]
    for handle in ready:  # grows while it is read
        for other in after.get(handle, ()):
            waiting[other] -= 1
            if not waiting[other]:
                ready.append(other)
    return ready


class Evidence:
    """
    Finds persons who are historical judging by their events and relatives.

    Feed it all persons, families and events of a tree, then call cleared().
    """

    def __init__(self):
        """Start without any data."""
        self._persons: Dict[str, dict] = {}
        self._families: List[dict] = []
        self._events: Dict[str, dict] = {}

    def add(self, table: str, obj: dict) -> None:
        """
        Add one object, in any order. Only the fields needed are kept.

        Args:
            table (str): "person", "family" or "event"; others are ignored.
            obj (dict): Raw or normalised Gramps object.
        """
        if table == "person":
            self._persons[obj.get("handle", "")] = {
                "event_ref_list": obj.get("event_ref_list") or []
            }
        elif table == "family":
            self._families.append({
                key: obj.get(key)
                for key in (
                    "father_handle", "mother_handle", "child_ref_list",
                    "event_ref_list",
                )
            })
        elif table == "event":
            self._events[obj.get("handle", "")] = {
                "type": obj.get("type"), "date": obj.get("date"),
            }

    def _years(self, obj: dict) -> List[int]:
        """Return the years of a person's or family's own events."""
        years = []
        for ref in obj.get("event_ref_list") or []:
            event = self._events.get(ref.get("ref", "")) if ref else None
            if not event or _role(ref) not in _PRINCIPAL_ROLES:
                continue
            year = _latest_year(event["date"] or {})
            if year is not None:
                years.append(year)
        return years

    def _parent_links(self) -> Tuple[_Parents, _Parents]:
        """Return each child's parents: over all links, and over birth links only."""
        every: _Parents = {}
        by_birth: _Parents = {}
        for family in self._families:
            for key, relation in (("father_handle", "frel"), ("mother_handle", "mrel")):
                parent = family[key]
                if parent not in self._persons:
                    continue
                link = (parent, key == "father_handle")
                for ref in family["child_ref_list"] or []:
                    child = ref.get("ref", "") if ref else ""
                    if child not in self._persons:
                        continue
                    every.setdefault(child, []).append(link)
                    if _type_value(ref.get(relation)) in _BIRTH_RELATIONS:
                        by_birth.setdefault(child, []).append(link)
        return every, by_birth

    def _children_first(self, parents: _Parents) -> List[str]:
        """
        Order all persons so that children come before their parents.

        Links inside a loop (somebody is their own ancestor) are removed from
        parents: at least one of them is wrong, and nobody knows which.
        """
        up, down = _both_directions(parents)
        # Reason: peeling from both ends leaves the loops and what lies between.
        in_loop = set(self._persons) - set(_peel(self._persons, down, up))
        in_loop -= set(_peel(self._persons, up, down))
        for child in in_loop:
            parents[child] = [p for p in parents[child] if p[0] not in in_loop]
        up, down = _both_directions(parents)
        return _peel(self._persons, down, up)

    def cleared(self, today_year: Optional[int] = None) -> Set[str]:
        """
        Return the persons who count as deceased because of evidence.

        Persons with a recorded birth year are never included; it alone decides.

        Args:
            today_year (Optional[int]): Current year; for tests.

        Returns:
            Set[str]: Handles of the persons cleared.
        """
        limit = (today_year or datetime.date.today().year) - MAX_AGE
        births: Dict[str, int] = {}
        deaths: Dict[str, int] = {}
        # Latest possible birth year per person
        bounds: Dict[str, int] = {}
        for handle, person in self._persons.items():
            birth = _extract_birth_year(person, self._events.get)
            if birth is not None:
                births[handle] = birth
            for year in self._years(person):
                _lower(bounds, handle, year)
            for event in _own_events(
                person, self._events.get, _DEATH_TYPES, _OWN_ROLES.__contains__
            ):
                year = _latest_year(event["date"] or {})
                if year is not None:
                    _lower(deaths, handle, year)
        for family in self._families:
            for key in ("father_handle", "mother_handle"):
                if family[key] in self._persons:
                    for year in self._years(family):
                        _lower(bounds, family[key], year)
        bounds.update(births)
        by_own_events = {h for h, year in bounds.items() if year <= limit}

        every, by_birth = self._parent_links()
        order = self._children_first(by_birth)

        def up() -> None:
            for child in order:
                if child in bounds:
                    for parent, _ in by_birth.get(child, ()):
                        if parent not in births:
                            _lower(bounds, parent, bounds[child] - _MIN_PARENT_AGE)

        def down() -> None:
            for child in reversed(order):
                if child in births:
                    continue
                for parent, is_father in by_birth.get(child, ()):
                    if parent in bounds:
                        age = _MAX_FATHER_AGE if is_father else _MAX_MOTHER_AGE
                        _lower(bounds, child, bounds[parent] + age)
                    if parent in deaths:
                        _lower(bounds, child, deaths[parent] + int(is_father))

        up()
        down()
        up()
        by_relatives = {
            h for h, year in bounds.items() if year <= limit - _RELATIVES_MARGIN
        }
        recent = {h for h, year in births.items() if year > limit}
        protected = _descendants(recent, _both_directions(every)[1])
        return (by_own_events | by_relatives) - set(births) - protected


def _both_directions(parents: _Parents) -> Tuple[dict, dict]:
    """Return {child: [parents]} and {parent: [children]} without the roles."""
    up = {child: [parent for parent, _ in links] for child, links in parents.items()}
    down: Dict[str, List[str]] = {}
    for child, links in up.items():
        for parent in links:
            down.setdefault(parent, []).append(child)
    return up, down


def _descendants(start: Set[str], children: Dict[str, List[str]]) -> Set[str]:
    """Return everybody below the given persons, also across loops."""
    found: Set[str] = set()
    waiting = list(start)
    while waiting:
        for child in children.get(waiting.pop(), ()):
            if child not in found:
                found.add(child)
                waiting.append(child)
    return found

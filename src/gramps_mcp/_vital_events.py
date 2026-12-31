"""
Selects the events shown as a person's birth and death.

Pure rule without database access, shared by all backends.
"""

from functools import lru_cache
from typing import Callable, List, Optional, Tuple

from ._living import (
    _BIRTH_TYPES,
    _CHILD_ROLES,
    _DEATH_TYPES,
    _OTHER_ROLES,
    _OWN_ROLES,
    _own_events,
)

_BURIAL_TYPES = {19, 24, "Burial", "Cremation"}
# Roles of the person born, if the birth is not entered as Primary
_BORN_ROLES = _CHILD_ROLES | {15, "Multiple birth"}


def _own_births(
    person: dict, get_event: Callable, custom_roles: bool = False
) -> List[dict]:
    """
    Return the person's births by the most reliable kind of role that exists.

    Primary comes first, then the roles of a child. With custom_roles, a custom
    role counts if there is nothing better, as in the privacy filter.
    """
    checks = [_OWN_ROLES.__contains__, _BORN_ROLES.__contains__]
    if custom_roles:
        checks.append(lambda role: role not in _OTHER_ROLES)
    for is_own in checks:
        births = _own_events(person, get_event, _BIRTH_TYPES, is_own)
        if births:
            return births
    return []


def _own_deaths(person: dict, get_event: Callable) -> List[dict]:
    """Return the person's own death events, without burials."""
    types = _DEATH_TYPES - _BURIAL_TYPES
    return _own_events(person, get_event, types, _OWN_ROLES.__contains__)


def biography_births_and_deaths(person: dict, get_event: Callable) -> List[dict]:
    """
    Return all births and deaths that a biography may tell of the person.

    Reason: a custom role can mean the person who was born or, say, the midwife.
    A biography is a draft for review, so it keeps such a birth.

    Args:
        person (dict): Person, raw or normalised.
        get_event (Callable): Looks up an event dict by handle.

    Returns:
        List[dict]: The objects returned by get_event.
    """
    births = _own_births(person, get_event, custom_roles=True)
    return births + _own_deaths(person, get_event)


def _preferred(person: dict, events: List[dict], index_key: str) -> Optional[dict]:
    """Return the event at the stored position if it is listed, else the first."""
    refs = person.get("event_ref_list") or []
    index = person.get(index_key)
    if isinstance(index, int) and 0 <= index < len(refs) and refs[index]:
        for event in events:
            if event.get("handle") == refs[index].get("ref"):
                return event
    return events[0] if events else None


def own_birth_and_death(
    person: dict, get_event: Callable
) -> Tuple[Optional[dict], Optional[dict]]:
    """
    Return the birth and the death event of a person.

    Reason: the stored positions can be out of date or point to an event of
    somebody else, so they only decide between several own events. Without a
    usable position the first own event counts, as when Gramps MCP sets them.

    Args:
        person (dict): Person, raw or normalised.
        get_event (Callable): Looks up an event dict by handle.

    Returns:
        Tuple[Optional[dict], Optional[dict]]: Birth and death, None if unknown.
    """
    # Reason: SQLite reads and parses the event on every lookup.
    get_event = lru_cache(maxsize=None)(get_event)
    births = _own_births(person, get_event)
    deaths = _own_deaths(person, get_event)
    # Reason: only the XML backend presents a burial as the death.
    if not deaths and person.get("burial_as_death"):
        deaths = _own_events(person, get_event, _BURIAL_TYPES, _OWN_ROLES.__contains__)
    birth = _preferred(person, births, "birth_ref_index")
    death = _preferred(person, deaths, "death_ref_index")
    return birth, death

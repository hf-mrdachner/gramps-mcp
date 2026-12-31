"""
Selects the events shown as a person's birth and death.

Pure rule without database access, shared by all backends.
"""

from functools import lru_cache
from typing import Callable, Optional, Tuple

from ._living import (
    _BIRTH_TYPES,
    _CHILD_ROLES,
    _DEATH_TYPES,
    _OWN_ROLES,
    _own_events,
    _role,
)

_BURIAL_TYPES = {19, 24, "Burial", "Cremation"}


def is_foreign_vital_event(ref: dict, event_type: str) -> bool:
    """
    Return True for a reference to the birth or death of somebody else.

    Args:
        ref (dict): Event reference of a person, raw or normalised.
        event_type (str): Name of the event's type.

    Returns:
        bool: True for a birth or death in which the person had another role.
    """
    if event_type == "Birth":
        # Reason: as in the living checks, a birth as the child is the own one.
        return _role(ref) not in _OWN_ROLES | _CHILD_ROLES
    return event_type == "Death" and _role(ref) not in _OWN_ROLES


def _own_event(
    person: dict, get_event: Callable, types: set, index_key: str
) -> Optional[dict]:
    """Return the own event of the given types, at the stored position if possible."""
    events = _own_events(person, get_event, types, _OWN_ROLES.__contains__)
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
    birth = _own_event(person, get_event, _BIRTH_TYPES, "birth_ref_index")
    death = _own_event(
        person, get_event, _DEATH_TYPES - _BURIAL_TYPES, "death_ref_index"
    )
    # Reason: only the XML backend presents a burial as the death.
    if death is None and person.get("burial_as_death"):
        death = _own_event(person, get_event, _BURIAL_TYPES, "death_ref_index")
    return birth, death

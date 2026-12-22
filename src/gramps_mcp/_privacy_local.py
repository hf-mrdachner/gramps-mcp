"""
Living checks on locally available Gramps data (SQLite and XML backends).

Low-level part of the privacy filter; tools use it through privacy.py.
"""
import datetime
import json
import logging
from typing import Callable, Iterable, List, Optional

from .config import privacy_mode_enabled

logger = logging.getLogger(__name__)

LIVING = "[Living]"

# Roles that make an event "the person's own" (EventRoleType ints as stored in
# SQLite, strings as returned by the XML and Web backends). A living witness
# does not make a deceased person's burial private.
_PRINCIPAL_ROLES = {-1, 1, 5, 6, 8, "Unknown", "Primary", "Bride", "Groom", "Family", ""}


def is_privacy_mode() -> bool:
    """
    Return True when GRAMPS_PRIVACY_MODE=true is set.

    Returns:
        bool: True if privacy mode is active.
    """
    return privacy_mode_enabled()


def person_name(person: dict) -> str:
    """Return "First Surname" from the primary name, without any redaction."""
    name = person.get("primary_name") or {}
    surnames = name.get("surname_list") or []
    surname = surnames[0].get("surname", "") if surnames else ""
    return f"{name.get('first_name', '')} {surname}".strip()


def year_only_date(date: Optional[dict]) -> dict:
    """
    Reduce a Gramps date to its year(s).

    Args:
        date (Optional[dict]): Gramps date object.

    Returns:
        dict: Date with day and month removed, or a [Living] text date when the
            year is not available separately (free-text dates).
    """
    date = date or {}
    dateval = list(date.get("dateval") or [])
    if len(dateval) < 3 or not isinstance(dateval[2], int) or dateval[2] <= 0:
        return {"text": LIVING}
    # Reason: ranges hold a second [day, month, year] starting at index 4.
    for start in (0, 4):
        dateval[start:start + 2] = [0] * len(dateval[start:start + 2])
    # Reason: text and sortval also contain the exact day, so copy neither.
    return {
        "dateval": dateval,
        "modifier": date.get("modifier", 0),
        "quality": date.get("quality", 0),
    }


# Date modifiers without an end date, and the years Gramps itself adds to them
# (default of its "behavior.date-after-range" setting).
_OPEN_ENDED = (2, 7)  # after, from
_OPEN_ENDED_YEARS = 50


def _latest_year(date: dict) -> Optional[int]:
    """Return the latest year a Gramps date can mean, or None if unknown."""
    dateval = date.get("dateval") or []
    # Reason: ranges and spans hold a second [day, month, year] at index 4.
    years = [
        dateval[i]
        for i in (2, 6)
        if len(dateval) > i and isinstance(dateval[i], int) and dateval[i] > 0
    ]
    if not years:
        return None
    extra = _OPEN_ENDED_YEARS if date.get("modifier") in _OPEN_ENDED else 0
    return max(years) + extra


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
    birth_ref_index = person_data.get("birth_ref_index", -1)
    if birth_ref_index < 0:
        return None
    event = None
    event_refs = person_data.get("event_ref_list") or []
    # Reason: persons listed or embedded in a family carry no extended events,
    # so without the lookup someone born in 1800 would count as living.
    if get_event and birth_ref_index < len(event_refs):
        event = get_event(event_refs[birth_ref_index].get("ref", ""))
    if event is None:
        events = person_data.get("extended", {}).get("events", [])
        if birth_ref_index >= len(events):
            return None
        event = events[birth_ref_index]
    return _latest_year(event.get("date") or {})


def _is_living_local(person_data: dict, get_event: Optional[Callable] = None) -> bool:
    """
    Determine living status from person data without API calls.

    Rule: deceased if death_ref_index >= 0. Potentially alive if birth year is
    within the last 120 years. Conservative (living) when birth year is unknown.

    Args:
        person_data (dict): Person data dict.
        get_event (Optional[Callable]): Looks up an event dict by handle.

    Returns:
        bool: True if the person should be treated as living.
    """
    if person_data.get("death_ref_index", -1) >= 0:
        return False
    birth_year = _extract_birth_year(person_data, get_event)
    if birth_year is not None:
        return birth_year > (datetime.date.today().year - 120)
    return True  # Reason: no death and no usable birth year — conservative


def _refs(items: Optional[Iterable]) -> List[str]:
    """Return the handles in a list of plain handles and/or ref dicts."""
    return [i.get("ref", "") if isinstance(i, dict) else i for i in items or []]


def _owns_event(obj: dict, event_handle: str) -> bool:
    """Return True if a person/family references the event as a principal."""
    refs = obj.get("event_ref_list") or []
    # Reason: a person's birth is their own event whatever role was entered.
    birth_index = obj.get("birth_ref_index", -1)
    if 0 <= birth_index < len(refs) and refs[birth_index].get("ref") == event_handle:
        return True
    for ref in refs:
        if ref.get("ref") == event_handle:
            role = ref.get("role", "")
            if isinstance(role, dict):
                role = role.get("value", 1)
            if role in _PRINCIPAL_ROLES:
                return True
    return False


def _event_owners(entries: List[tuple], event_handle: str) -> List[tuple]:
    """
    Select the (type, object) entries that decide whether an event is private.

    Args:
        entries (List[tuple]): All persons and families referencing the event.
        event_handle (str): Handle of the event.

    Returns:
        List[tuple]: The principals, or everyone if nobody has a principal role
            (custom roles say nothing about whose event it is).
    """
    owners = [entry for entry in entries if _owns_event(entry[1], event_handle)]
    return owners or entries


def _note_handles(obj) -> List[str]:
    """Return the notes attached to an object or to anything nested in it."""
    handles: List[str] = []
    values = obj
    if isinstance(obj, dict):
        # Reason: names, addresses, attributes and references have own notes.
        handles += _refs(obj.get("note_list"))
        values = [v for k, v in obj.items() if k != "note_list"]
    for value in values:
        if value and isinstance(value, (dict, list)):
            handles += _note_handles(value)
    return handles


# Fields the living checks need; the index keeps nothing else in memory.
_INDEXED_FIELDS = (
    "handle", "birth_ref_index", "death_ref_index", "event_ref_list",
    "father_handle", "mother_handle",
)


class _OwnerIndex:
    """Maps event and note handles to the objects that reference them."""

    def __init__(self, load: Callable):
        """
        Args:
            load (Callable): Returns all objects of a given type.
        """
        self.events: dict = {}
        self.notes: dict = {}
        for table in ("person", "family", "event"):
            for obj in load(table):
                entry = (table, {k: obj[k] for k in _INDEXED_FIELDS if k in obj})
                for handle in _refs(obj.get("event_ref_list")):
                    self.events.setdefault(handle, []).append(entry)
                for handle in _note_handles(obj):
                    self.notes.setdefault(handle, []).append(entry)


# Index of the most recently used SQLite connection: (connection, version, index)
_index_cache: Optional[tuple] = None


def _sqlite_index(conn, load: Callable) -> _OwnerIndex:
    """
    Return the owner index for a connection, rebuilding it after any write.

    Reason: building it reads the whole tree, and search results check every
    hit separately. total_changes covers writes through this connection,
    data_version those of other processes such as Gramps Desktop.
    """
    global _index_cache
    version = (
        conn.total_changes, conn.execute("PRAGMA data_version").fetchone()[0]
    )
    if (
        _index_cache is None
        or _index_cache[0] is not conn
        or _index_cache[1] != version
    ):
        _index_cache = (conn, version, _OwnerIndex(load))
    return _index_cache[2]


class LocalPrivacy:
    """
    Living checks for the backends that hold the database locally.

    Works on raw SQLite JSON as well as on normalised objects, because the
    fields it needs are the same in both.
    """

    def __init__(self, conn=None, xml_db=None):
        """
        Args:
            conn: SQLite connection to a Gramps database, or None.
            xml_db: GrampsXmlDB to use when there is no connection.
        """
        self._conn = conn
        self._xml_db = xml_db
        self._xml_index: Optional[_OwnerIndex] = None

    def get(self, table: str, handle: Optional[str]) -> Optional[dict]:
        """Return one object by type and handle, or None."""
        if not handle:
            return None
        if self._conn is None:
            return self._xml_db.get(table, handle)
        row = self._conn.execute(
            f"SELECT json_data FROM {table} WHERE handle=?", (handle,)  # noqa: S608
        ).fetchone()
        if not row:
            return None
        try:
            return json.loads(row[0])
        except ValueError:
            # Reason: without birth and death a person counts as living, so
            # whatever cannot be read stays hidden.
            logger.warning("Unreadable %s record %s", table, handle)
            return {"handle": handle}

    def _all(self, table: str) -> Iterable[dict]:
        """Return all objects of one type."""
        if self._conn is None:
            return self._xml_db.all(table)
        return self._readable_rows(table)

    def _readable_rows(self, table: str) -> Iterable[dict]:
        """Yield all rows of a table, skipping those with damaged JSON."""
        rows = self._conn.execute(
            f"SELECT handle, json_data FROM {table}"  # noqa: S608
        )
        for row in rows:
            try:
                obj = json.loads(row[1])
            except ValueError:
                logger.warning("Skipping unreadable %s record %s", table, row[0])
                continue
            yield obj

    def _index(self) -> _OwnerIndex:
        """Return the current owner index."""
        if self._conn is not None:
            return _sqlite_index(self._conn, self._all)
        if self._xml_index is None:
            self._xml_index = _OwnerIndex(self._all)
        return self._xml_index

    def person_living(self, person: Optional[dict]) -> bool:
        """Return True if the person counts as living."""
        return bool(person) and _is_living_local(
            person, lambda handle: self.get("event", handle)
        )

    def family_living(self, family: dict) -> bool:
        """Return True if either partner of the family counts as living."""
        return any(
            self.person_living(self.get("person", family.get(key)))
            for key in ("father_handle", "mother_handle")
        )

    def _all_partners_living(self, family: dict) -> bool:
        """Return True if the family has a living but no deceased partner."""
        partners = [
            self.get("person", family.get(key))
            for key in ("father_handle", "mother_handle")
        ]
        living = [self.person_living(person) for person in partners if person]
        return bool(living) and all(living)

    def _owned_by(self, handle: str, family_check: Callable) -> bool:
        """Return True if a living person, or a matching family, owns the event."""
        return any(
            self.person_living(obj) if table == "person" else family_check(obj)
            for table, obj in _event_owners(
                self._index().events.get(handle, []), handle
            )
        )

    def event_private(self, handle: str) -> bool:
        """Return True if the event belongs to a living person or couple."""
        return self._owned_by(handle, self.family_living)

    def event_year_private(self, handle: str) -> bool:
        """
        Return True if not even the year of a private event may be shown.

        False for events a living person shares with a deceased partner.
        """
        return self._owned_by(handle, self._all_partners_living)

    def note_private(self, handle: str) -> bool:
        """Return True if the note is attached to living persons only."""
        checks = {
            "person": self.person_living,
            "family": self.family_living,
            "event": lambda event: self.event_private(event.get("handle", "")),
        }
        owners = self._index().notes.get(handle, [])
        return bool(owners) and all(checks[table](obj) for table, obj in owners)

    def name(self, person: dict) -> str:
        """Return the person's name, or [Living] when it must not be shown."""
        if is_privacy_mode() and self.person_living(person):
            return LIVING
        return person_name(person)

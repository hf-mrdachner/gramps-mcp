"""
Living checks on locally available Gramps data (SQLite and XML backends).

Low-level part of the privacy filter; tools use it through privacy.py.
"""
import datetime
import json
import logging
from typing import Callable, Iterable, List, Optional, Union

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
        return bool(_own_events(person, get_event, _DEATH_TYPES, _OWN_ROLES.__contains__))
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
    if not years or convert is None:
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
        return birth_year > (datetime.date.today().year - 120)
    return True  # Reason: no death and no usable birth year — conservative


def _refs(items: Optional[Iterable]) -> List[str]:
    """Return the handles in a list of plain handles and/or ref dicts."""
    return [i.get("ref", "") if isinstance(i, dict) else i for i in items or []]


def _owns_event(obj: dict, event_handle: str, births: Iterable[str] = ()) -> bool:
    """Return True if a person/family references the event as a principal."""
    refs = obj.get("event_ref_list") or []
    for ref in refs:
        if ref.get("ref") != event_handle:
            continue
        role = _role(ref)
        if role in _PRINCIPAL_ROLES:
            return True
        # Reason: with the role Child or a custom one, a birth can be the
        # person's own even if the mother is entered as Primary. Somebody with a
        # Primary birth of their own is a midwife or the like in a custom role.
        if event_handle in births and role not in _OTHER_ROLES and (
            role in _CHILD_ROLES
            or not any(r.get("ref") in births and _role(r) in _OWN_ROLES for r in refs)
        ):
            return True
    return False


def _event_owners(
    entries: List[tuple], event_handle: str, births: Iterable[str] = ()
) -> List[tuple]:
    """
    Select the (type, object) entries that decide whether an event is private.

    Args:
        entries (List[tuple]): All persons and families referencing the event.
        event_handle (str): Handle of the event.
        births (Iterable[str]): Handles of the known birth events.

    Returns:
        List[tuple]: The principals, or everyone if nobody has a principal role
            (custom roles say nothing about whose event it is).
    """
    owners = [e for e in entries if _owns_event(e[1], event_handle, births)]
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
    "handle", "event_ref_list",
    "father_handle", "mother_handle",
)


class _OwnerIndex:
    """Maps event and note handles to the objects that reference them."""

    def __init__(self, load: Callable):
        """
        Args:
            load (Callable): Returns all objects of a given type, with the raw
                text in place of those that cannot be read.
        """
        # Raw text of damaged records, whose references are otherwise unknown
        self.damaged: List[str] = []
        self.births: set = set()
        self.events: dict = {}
        self.notes: dict = {}
        # Notes of records that belong to nobody (only with damaged records)
        self.public_notes: set = set()
        for table in ("person", "family", "event"):
            for obj in load(table):
                if isinstance(obj, str):
                    self.damaged.append(obj)
                    continue
                if table == "event" and _is_birth(obj):
                    self.births.add(obj.get("handle"))
                entry = (table, {k: obj[k] for k in _INDEXED_FIELDS if k in obj})
                for handle in _refs(obj.get("event_ref_list")):
                    self.events.setdefault(handle, []).append(entry)
                for handle in _note_handles(obj):
                    self.notes.setdefault(handle, []).append(entry)
        if not self.damaged:
            return
        # Reason: with damaged records, notes without an owner are hidden. The
        # notes of these types belong to nobody and must stay visible.
        for table in ("source", "citation", "place", "media", "repository"):
            for obj in load(table):
                if not isinstance(obj, str):
                    self.public_notes.update(_note_handles(obj))

    def in_damaged_record(self, handle: str) -> bool:
        """Return True if a damaged person, family or event mentions the handle."""
        return any(handle in text for text in self.damaged)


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


def _parse(text: Optional[str]) -> Union[dict, str]:
    """Return the object in a json_data column, or the raw text if it has none."""
    try:
        obj = json.loads(text)
    except (TypeError, ValueError):
        obj = None
    # Reason: "null" or a list is valid JSON, but no Gramps object either.
    return obj if isinstance(obj, dict) else str(text)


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
        obj = _parse(row[0])
        if isinstance(obj, dict):
            return obj
        # Reason: without birth and death a person counts as living, so
        # whatever cannot be read stays hidden.
        logger.warning("Unreadable %s record %s", table, handle)
        return {"handle": handle}

    def _all(self, table: str) -> Iterable[Union[dict, str]]:
        """Return all objects of one type, as raw text if unreadable."""
        if self._conn is None:
            return self._xml_db.all(table)
        return self._rows(table)

    def _rows(self, table: str) -> Iterable[Union[dict, str]]:
        """Yield all rows of a table, the raw text for those with damaged JSON."""
        rows = self._conn.execute(
            f"SELECT handle, json_data FROM {table}"  # noqa: S608
        )
        for row in rows:
            obj = _parse(row[1])
            if isinstance(obj, str):
                logger.warning("Unreadable %s record %s", table, row[0])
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
        index = self._index()
        entries = index.events.get(handle, [])
        # Reason: a person who cannot be read counts as living. The text of a
        # damaged record can be cut off, so also hide events without an owner.
        if index.damaged and (
            index.in_damaged_record(handle)
            or not any(_owns_event(obj, handle, index.births) for _, obj in entries)
        ):
            return True
        return any(
            self.person_living(obj) if table == "person" else family_check(obj)
            for table, obj in _event_owners(entries, handle, index.births)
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
        index = self._index()
        owners = index.notes.get(handle, [])
        if not owners and index.damaged:
            # Reason: it may belong to a person who cannot be read.
            return handle not in index.public_notes or index.in_damaged_record(handle)
        return bool(owners) and all(checks[table](obj) for table, obj in owners)

    def name(self, person: dict) -> str:
        """Return the person's name, or [Living] when it must not be shown."""
        if is_privacy_mode() and self.person_living(person):
            return LIVING
        return person_name(person)

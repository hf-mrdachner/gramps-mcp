"""
Living checks on locally available Gramps data (SQLite and XML backends).

Low-level part of the privacy filter; tools use it through privacy.py.
"""
import json
import logging
from typing import Callable, Iterable, List, Optional, Union

from ._living import (  # noqa: F401 - partly re-exported by privacy.py
    _CHILD_ROLES,
    _OTHER_ROLES,
    _OWN_ROLES,
    _PRINCIPAL_ROLES,
    Evidence,
    _extract_birth_year,
    _is_birth,
    _is_living_local,
    _role,
)
from .config import privacy_mode_enabled

logger = logging.getLogger(__name__)

LIVING = "[Living]"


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
    surnames = [entry for entry in name.get("surname_list") or [] if entry]
    surname = (surnames[0].get("surname") or "") if surnames else ""
    return f"{name.get('first_name') or ''} {surname}".strip()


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


def redact_event(event: dict, hide_year: bool) -> dict:
    """
    Return a copy of a private event for display, without date and place.

    Args:
        event (dict): Event of a living person or couple.
        hide_year (bool): False to keep the year.

    Returns:
        dict: The event with the private fields replaced.
    """
    return {
        **event,
        "date": {"text": LIVING} if hide_year else year_only_date(event.get("date")),
        "place": "",
        "description": "",
        "living": True,
    }


def _refs(items: Optional[Iterable]) -> List[str]:
    """Return the handles in a list of plain handles and/or ref dicts."""
    return [i.get("ref", "") if isinstance(i, dict) else i for i in items or []]


def _owns_event(obj: dict, event_handle: str, births: Iterable[str] = ()) -> bool:
    """Return True if a person/family references the event as a principal."""
    refs = [ref for ref in obj.get("event_ref_list") or [] if ref]
    for ref in refs:
        if ref.get("ref") != event_handle:
            continue
        role = _role(ref)
        if role in _PRINCIPAL_ROLES:
            return True
        # Reason: with a child role or a custom one, a birth can be the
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


def nested_handles(obj, field: str) -> List[str]:
    """
    Return the handles in a field of an object and of everything nested in it.

    Args:
        obj: Gramps object, or any value inside it.
        field (str): "note_list" or "citation_list".

    Returns:
        List[str]: The handles, repeated if they are attached more than once.
    """
    handles: List[str] = []
    values = obj
    if isinstance(obj, dict):
        # Reason: names, addresses, attributes and references have own notes
        # and citations.
        handles += _refs(obj.get(field))
        values = [v for k, v in obj.items() if k != field]
    for value in values:
        if value and isinstance(value, (dict, list)):
            handles += nested_handles(value, field)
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
        # Persons who are historical judging by their events and relatives
        self.cleared: set = set()
        evidence = Evidence()
        for table in ("person", "family", "event"):
            for obj in load(table):
                if isinstance(obj, str):
                    self.damaged.append(obj)
                    continue
                if table == "event" and _is_birth(obj):
                    self.births.add(obj.get("handle"))
                evidence.add(table, obj)
                entry = (table, {k: obj[k] for k in _INDEXED_FIELDS if k in obj})
                for handle in _refs(obj.get("event_ref_list")):
                    self.events.setdefault(handle, []).append(entry)
                for handle in nested_handles(obj, "note_list"):
                    self.notes.setdefault(handle, []).append(entry)
        self.cleared = evidence.cleared()
        if not self.damaged:
            return
        # Reason: with damaged records, notes without an owner are hidden. The
        # notes of these types belong to nobody and must stay visible.
        for table in ("source", "citation", "place", "media", "repository"):
            for obj in load(table):
                if not isinstance(obj, str):
                    self.public_notes.update(nested_handles(obj, "note_list"))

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
        # Reason: kept on the database object, whose data never changes, because
        # single checks create a new LocalPrivacy each time.
        if self._xml_db.owner_index is None:
            self._xml_db.owner_index = _OwnerIndex(self._all)
        return self._xml_db.owner_index

    def person_living(self, person: Optional[dict]) -> bool:
        """
        Return True if the person counts as living.

        Own death and birth decide first; without them, the evidence from other
        events and relatives does (see Evidence).
        """
        if not person or not _is_living_local(
            person, lambda handle: self.get("event", handle)
        ):
            return False
        return person.get("handle") not in self._index().cleared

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

    def event(self, event: Optional[dict]) -> Optional[dict]:
        """Return the event for display; see PrivacyFilter.event."""
        handle = event.get("handle", "") if event else ""
        if not handle or not is_privacy_mode() or not self.event_private(handle):
            return event
        return redact_event(event, self.event_year_private(handle))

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

"""
Privacy filter for living persons.

Redacts sensitive fields from person data when GRAMPS_PRIVACY_MODE is enabled,
preventing living persons' data from leaking to AI providers via MCP responses.
"""
import logging
from typing import Optional, Tuple

from ._privacy_local import (  # noqa: F401 - re-exported
    LIVING,
    LocalPrivacy,
    _extract_birth_year,
    _is_living_local,
    _event_owners,
    _is_birth,
    is_privacy_mode,
    nested_handles,
    person_name,
    redact_event,
    year_only_date,
)
from ._vital_events import own_birth_and_death
from .models.api_calls import ApiCalls

logger = logging.getLogger(__name__)

# Reason: Gramps' LivingProxyDb.MODE_REPLACE_COMPLETE_NAME - keeps living people
# in the report structure but replaces their names and drops their events.
# Gramps Web only accepts option values as strings.
_REPORT_REPLACE_COMPLETE_NAME = "3"


def _local_privacy(client) -> Optional[LocalPrivacy]:
    """Return a LocalPrivacy for a direct backend, None for the Web API."""
    from .direct_client import GrampsDirectClient
    from .sqlite_client import GrampsSqliteClient

    if isinstance(client, GrampsSqliteClient):
        return LocalPrivacy(conn=client._db._conn)
    if isinstance(client, GrampsDirectClient):
        return LocalPrivacy(xml_db=client._db)
    return None


def has_local_data(client) -> bool:
    """Return True if the client reads a local database, not Gramps Web."""
    return _local_privacy(client) is not None


async def is_living(person_data: dict, client, tree_id: str) -> bool:
    """
    Determine whether a person should be treated as living.

    Uses the native SQLite heuristic for direct backends, and the
    GET_LIVING web endpoint for the web backend.

    Args:
        person_data (dict): Person data dict.
        client: Any Gramps backend client instance.
        tree_id (str): Family tree identifier.

    Returns:
        bool: True if the person is (or may be) living.
    """
    local = _local_privacy(client)
    if local:
        return local.person_living(person_data)

    handle = person_data.get("handle", "")
    if not handle:
        return True
    try:
        result = await client.make_api_call(
            ApiCalls.GET_LIVING, tree_id=tree_id, handle=handle
        )
        if isinstance(result, bool):
            return result
        if isinstance(result, dict):
            return result.get("living", True)
    except Exception:
        logger.debug("GET_LIVING failed for %s, defaulting to living", handle)
    return True


def redact_person(person_data: dict) -> dict:
    """
    Return a shallow copy of person_data with sensitive fields replaced.

    Preserved: handle, gramps_id, gender, family_list, parent_family_list.
    Cleared: everything else that describes the person (names, events, notes,
             media, URLs, addresses, attributes, citations, associations).

    Args:
        person_data (dict): Original person data dict.

    Returns:
        dict: New dict with sensitive fields redacted.
    """
    redacted = dict(person_data)
    redacted["primary_name"] = {
        "first_name": "[Living]",
        "surname_list": [{"surname": "[Living]"}],
    }
    for key in (
        "alternate_names", "event_ref_list", "note_list", "media_list", "urls",
        "address_list", "attribute_list", "citation_list", "lds_ord_list",
        "person_ref_list",
    ):
        redacted[key] = []
    if "extended" in redacted:
        # Reason: family links stay visible, embedded events must not.
        redacted["extended"] = {
            key: value
            for key, value in redacted["extended"].items()
            if key in ("families", "parent_families")
        }
    redacted["birth_ref_index"] = -1
    redacted["death_ref_index"] = -1
    redacted["living"] = True
    return redacted


async def redact_if_living(person_data: dict, client, tree_id: str) -> dict:
    """
    Return redacted person data if privacy mode is on and person is living.

    Args:
        person_data (dict): Person data dict from make_api_call.
        client: Any Gramps backend client instance.
        tree_id (str): Family tree identifier.

    Returns:
        dict: Original or redacted person data dict.
    """
    # Reason: a family without a father or mother passes None or {} here.
    if not person_data or not is_privacy_mode():
        return person_data
    if not await is_living(person_data, client, tree_id):
        return person_data
    return redact_person(person_data)


class PrivacyFilter:
    """
    Single entry point for tools that display persons, events or notes.

    Create one per tool call: living checks are cached for its lifetime. With
    privacy mode off every method returns its input unchanged. Results are for
    display only and must never be written back to the database.
    """

    def __init__(self, client, tree_id: str):
        """
        Args:
            client: Any Gramps backend client instance.
            tree_id (str): Family tree identifier.
        """
        self.active = is_privacy_mode()
        self._client = client
        self._tree_id = tree_id
        self._local = _local_privacy(client) if self.active else None
        self._cache: dict = {}

    async def living(self, person: Optional[dict]) -> bool:
        """Return True if privacy mode is on and the person counts as living."""
        if not self.active or not person:
            return False
        key = person.get("handle") or id(person)
        if key not in self._cache:
            self._cache[key] = await is_living(person, self._client, self._tree_id)
        return self._cache[key]

    async def name(self, person: dict, default: str = "") -> str:
        """Return the display name, [Living] for a living person."""
        if await self.living(person):
            return LIVING
        return person_name(person) or default

    async def _living_id(self, gramps_id: str) -> bool:
        """Living check by Gramps ID; unknown persons count as living."""
        if not gramps_id:
            return True
        key = ("id", gramps_id)
        if key not in self._cache:
            try:
                found = await self._client.make_api_call(
                    ApiCalls.GET_PEOPLE,
                    tree_id=self._tree_id,
                    params={"gramps_id": gramps_id, "pagesize": 1},
                )
                self._cache[key] = not found or await self.living(found[0])
            except Exception:
                logger.debug("Lookup of %s failed, treating as living", gramps_id)
                self._cache[key] = True
        return self._cache[key]

    async def _web_backlinks(self, api_call: ApiCalls, handle: str) -> tuple:
        """Fetch an event or note and the objects referencing it from Gramps Web."""
        data = await self._client.make_api_call(
            api_call,
            tree_id=self._tree_id,
            handle=handle,
            params={"extend": "backlinks", "backlinks": True},
        )
        # Reason: Gramps Web sends an empty dict if there are none. A missing key
        # raises, and _private then hides the object.
        return data, data["extended"]["backlinks"]

    async def _web_family_living(self, family: dict, check=any) -> bool:
        """Return True if any partner (or, with check=all, each one) is living."""
        living = [
            await self.living({"handle": family[key]})
            for key in ("father_handle", "mother_handle")
            if family.get(key)
        ]
        return bool(living) and check(living)

    async def couple_living(self, family: dict) -> bool:
        """Return True if privacy mode is on and a partner may be living."""
        if not self.active:
            return False
        if self._local:
            return self._local.family_living(family)
        return await self._web_family_living(family)

    async def _web_event_private(self, handle: str, check=any) -> bool:
        """Web counterpart of LocalPrivacy.event_private."""
        event, backlinks = await self._web_backlinks(ApiCalls.GET_EVENT, handle)
        entries = [
            (kind, obj) for kind in ("person", "family") for obj in backlinks.get(kind, [])
        ]
        births = {handle} if _is_birth(event) else set()
        for kind, obj in _event_owners(entries, handle, births):
            if kind == "person" and await self.living(obj):
                return True
            if kind == "family" and await self._web_family_living(obj, check):
                return True
        return False

    async def _web_event_year_private(self, handle: str) -> bool:
        """Web counterpart of LocalPrivacy.event_year_private."""
        return await self._web_event_private(handle, all)

    async def _web_note_private(self, handle: str) -> bool:
        """Web counterpart of LocalPrivacy.note_private."""
        _, backlinks = await self._web_backlinks(ApiCalls.GET_NOTE, handle)
        found = [await self.living(p) for p in backlinks.get("person", [])]
        for family in backlinks.get("family", []):
            found.append(await self._web_family_living(family))
        for event in backlinks.get("event", []):
            found.append(await self._web_event_private(event.get("handle", "")))
        return bool(found) and all(found)

    async def _private(self, kind: str, handle: str) -> bool:
        """Cached event/note check that hides the object if the check fails."""
        if not self.active or not handle:
            return False
        key = (kind, handle)
        if key not in self._cache:
            try:
                if self._local:
                    self._cache[key] = getattr(self._local, f"{kind}_private")(handle)
                else:
                    self._cache[key] = await getattr(self, f"_web_{kind}_private")(
                        handle
                    )
            except Exception as exc:
                logger.debug("Privacy check for %s failed: %s", handle, exc)
                self._cache[key] = True
        return self._cache[key]

    async def note_hidden(self, handle: str) -> bool:
        """Return True if a note's text belongs to living persons only."""
        return await self._private("note", handle)

    async def withheld(self, kind: str, obj: dict) -> bool:
        """
        Return True if a search must not return this object.

        Args:
            kind (str): Object type; only persons, events and notes are private.
            obj (dict): The object that was found.
        """
        if kind == "person":
            return await self.living(obj)
        if kind in ("event", "note"):
            return await self._private(kind, obj.get("handle", ""))
        return False

    async def event(self, event: Optional[dict]) -> Optional[dict]:
        """
        Return the event for display, without date/place if it is private.

        Private means: own event of a living person, or event of a couple of
        which at least one partner is living. If the other partner is deceased,
        the year stays visible.
        """
        handle = event.get("handle", "") if event else ""
        if not event or not await self._private("event", handle):
            return event
        return redact_event(event, await self._private("event_year", handle))

    async def birth_and_death(
        self, person: dict
    ) -> Tuple[Optional[dict], Optional[dict]]:
        """
        Return a person's own birth and death event for display.

        Args:
            person (dict): Person from make_api_call with extend=all.

        Returns:
            Tuple[Optional[dict], Optional[dict]]: Birth and death as returned by
                event(), None for each that is not recorded.
        """
        events = (person.get("extended") or {}).get("events") or []
        # Reason: not by position, because events that do not exist are left out.
        by_handle = {event.get("handle"): event for event in events if event}
        birth, death = own_birth_and_death(person, by_handle.get)
        return await self.event(birth), await self.event(death)

    async def _timeline_date(self, handle: str) -> str:
        """Return the displayable date of a private event."""
        from .handlers.date_handler import format_date

        if not handle or await self._private("event_year", handle):
            return LIVING
        try:
            # Reason: timeline items hold a formatted date that differs by backend.
            event = await self._client.make_api_call(
                ApiCalls.GET_EVENT, tree_id=self._tree_id, handle=handle
            )
        except Exception:
            logger.debug("Event %s not available, hiding its date", handle)
            return LIVING
        return format_date(year_only_date(event.get("date")))

    async def timeline(self, items: Optional[list], subject_id: str = "") -> list:
        """
        Redact timeline items of a deceased person or of a family.

        Individual events of living relatives are dropped; shared family events
        stay listed without place and the living person's name, and with the
        year as their only date if one partner is deceased.

        Args:
            items (Optional[list]): Timeline items from make_api_call.
            subject_id (str): Gramps ID of the deceased person whose timeline
                this is; leave empty for the timeline of a family.
        """
        if not self.active:
            return items or []
        result = []
        for item in items or []:
            if not isinstance(item, dict):
                continue
            person = item.get("person") or {}
            # Reason: relationship "self" is no proof; in a family timeline
            # Gramps Web sets it for every member.
            person_id = person.get("gramps_id", "")
            is_subject = bool(subject_id) and person_id == subject_id
            living = (
                bool(person) and not is_subject and await self._living_id(person_id)
            )
            if living and item.get("role") != "Family":
                continue
            if living:
                person = {**person, "name_given": LIVING, "name_surname": ""}
            if living or await self._private("event", item.get("handle", "")):
                item = {
                    **item,
                    "person": person,
                    "date": await self._timeline_date(item.get("handle", "")),
                    "place": {},
                    "living": True,
                }
            result.append(item)
        return result


def report_privacy_options() -> dict:
    """
    Extra options for Gramps' ancestor/descendant reports.

    Returns:
        dict: Option that makes Gramps Web replace living persons' names and
            leave out their events, or an empty dict when privacy mode is off.
    """
    if not is_privacy_mode():
        return {}
    return {"living_people": _REPORT_REPLACE_COMPLETE_NAME}


# Reason: free text cannot be attributed to a person reliably.
_UNFILTERED_OUTPUT = (
    "free text (notes also attached to deceased persons or other records, media "
    "titles, source titles, citation pages, tree and place descriptions)"
)


def privacy_status_line() -> str:
    """
    One-line privacy status for tool output (e.g. open_database).

    Returns:
        str: "Privacy mode: ON (...)" or "Privacy mode: OFF".
    """
    if not is_privacy_mode():
        return "Privacy mode: OFF — living persons are NOT redacted."
    return (
        "Privacy mode: ON — living persons are redacted in all tools, "
        "except inside free text."
    )


def privacy_instructions() -> str:
    """
    Privacy paragraph for the MCP server instructions.

    Returns:
        str: Explanation of what privacy mode does and does not cover.
    """
    if not is_privacy_mode():
        return (
            "Privacy mode: OFF (GRAMPS_PRIVACY_MODE). Living persons' "
            "names, dates and places are returned unredacted by every tool."
        )
    return (
        "Privacy mode: ON (GRAMPS_PRIVACY_MODE). Living = no death event and "
        "birth < 120 years ago; without a birth year, no evidence from events or "
        "relatives that the person is historical (Gramps Web decides itself). "
        "All tools show living persons as [Living]; their events have no date or "
        "place. Events of a couple with one living and one deceased partner show "
        "only the year, which does not mean the exact date is unknown. [Living] means "
        "hidden, not missing: never fill in or overwrite such fields. gramps_id, "
        "handle, gender and family links stay visible.\n"
        f"NOT redacted: {_UNFILTERED_OUTPUT}. Do not repeat personal details of "
        "living persons found there. DNA matches are pseudonymous by design: "
        "only the name is hidden, match data stays visible.\n"
        "find_type and find_anything leave out living persons, their events and "
        "notes, and say so if there were any. That means the record exists: do not "
        "create it again, ask the user for its Gramps ID. Never use searches to "
        "find out or confirm hidden data."
    )

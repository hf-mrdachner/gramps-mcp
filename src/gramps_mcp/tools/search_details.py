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
Detail retrieval MCP tools for genealogy operations.

This module contains detail retrieval tools for getting comprehensive
person, family, and event information using direct API calls.
"""

import logging
from typing import Dict, List

from mcp.types import TextContent

from ..client import GrampsAPIError
from ..config import get_settings
from ..handlers.citation_handler import CONFIDENCE_LABELS as _CONFIDENCE_LABELS
from ..handlers.date_handler import format_date
from ..handlers.family_detail_handler import format_family_detail
from ..handlers.person_detail_handler import format_person_detail
from ..handlers.place_handler import format_place
from ..handlers.url_utils import url_description
from ..models.api_calls import ApiCalls
from ..privacy import LIVING, PrivacyFilter
from .search_basic import with_client

logger = logging.getLogger(__name__)


def _format_error_response(error: Exception, operation: str) -> List[TextContent]:
    """Format error into user-friendly MCP response."""
    if isinstance(error, GrampsAPIError):
        error_msg = str(error)
    else:
        error_msg = f"Unexpected error during {operation}: {str(error)}"

    logger.error(f"Tool error in {operation}: {error_msg}")
    return [TextContent(type="text", text=f"Error: {error_msg}")]


@with_client
async def get_person_tool(client, arguments: Dict) -> List[TextContent]:
    """
    Get comprehensive person information including parents, siblings, spouse and children.
    Accepts handle or gramps_id (e.g. 'I0001').
    """
    try:
        from ..gramps_id import resolve_handles

        arguments = await resolve_handles(arguments, {"handle": "person"}, client)
        handle = arguments.get("handle") or arguments.get("person_handle")
        if not handle:
            raise ValueError("handle or gramps_id is required")
        settings = get_settings()
        tree_id = settings.gramps_tree_id
        formatted_person = await format_person_detail(client, tree_id, handle)
        return [TextContent(type="text", text=formatted_person)]
    except Exception as e:
        return _format_error_response(e, "person details retrieval")


@with_client
async def get_family_tool(client, arguments: Dict) -> List[TextContent]:
    """
    Get detailed family information.
    Accepts family_handle, handle, or gramps_id (e.g. 'F0001').
    """
    try:
        from ..gramps_id import resolve_handles

        arguments = await resolve_handles(arguments, {"handle": "family"}, client)
        handle = arguments.get("handle") or arguments.get("family_handle")
        if not handle:
            raise ValueError("handle or gramps_id is required")
        settings = get_settings()
        tree_id = settings.gramps_tree_id
        formatted_family = await format_family_detail(client, tree_id, handle)
        return [TextContent(type="text", text=formatted_family)]
    except Exception as e:
        return _format_error_response(e, "family details retrieval")


@with_client
async def get_event_tool(client, arguments: Dict) -> List[TextContent]:
    """
    Get event details by gramps_id and find which persons have this event.
    Scans all persons in the database — fact-based, no guessing.
    """
    try:
        from ..gramps_id import resolve_handles

        arguments = await resolve_handles(arguments, {"handle": "event"}, client)
        handle = arguments.get("handle")
        settings = get_settings()
        tree_id = settings.gramps_tree_id
        privacy = PrivacyFilter(client, tree_id)
        if not handle:
            raise ValueError("handle or gramps_id is required")
        event = await client.make_api_call(
            ApiCalls.GET_EVENT, tree_id=tree_id, handle=handle
        )
        if not event:
            return [TextContent(type="text", text=f"Event {handle} not found")]
        event = await privacy.event(event)
        gramps_id = event.get("gramps_id", handle)

        # Format event details
        event_type = event.get("type", "Unknown")
        date = format_date(event.get("date", {}))
        place_handle = event.get("place", "")
        place = await format_place(client, tree_id, place_handle, inline=True)
        if event.get("living"):
            place = LIVING
        description = event.get("description", "")

        lines = [f"## {event_type} — {gramps_id} [{handle}]", ""]
        lines.append(f"* Datum: {date}")
        if place:
            lines.append(f"* Ort: {place}")
        if description:
            lines.append(f"* Beschreibung: {description}")

        # Citations
        for ch in event.get("citation_list", []):
            try:
                cit = await client.make_api_call(
                    ApiCalls.GET_CITATION, tree_id=tree_id, handle=ch
                )
                lines.append(f"* Citation: {cit.get('gramps_id', '?')}")
            except Exception:
                lines.append(f"* Citation: [broken ref {ch[:16]}]")

        # Find persons/families — scan all, GQL cannot search inside arrays
        all_persons = await client.make_api_call(
            ApiCalls.GET_PEOPLE, tree_id=tree_id, params={"pagesize": 99999}
        )
        all_families = await client.make_api_call(
            ApiCalls.GET_FAMILIES, tree_id=tree_id, params={"pagesize": 99999}
        )

        lines.append("")
        lines.append("**Personen/Familien mit diesem Event:**")
        found = []
        for person in all_persons:
            for ref in person.get("event_ref_list", []):
                ref_handle = ref.get("ref", "") if isinstance(ref, dict) else ref
                if ref_handle == handle:
                    role = (
                        ref.get("role", "Primary")
                        if isinstance(ref, dict)
                        else "Primary"
                    )
                    name = await privacy.name(person, "?")
                    pid = person.get("gramps_id", "")
                    found.append(f"* {name} ({pid}) — {role}")
                    break

        for family in all_families:
            for ref in family.get("event_ref_list", []):
                ref_handle = ref.get("ref", "") if isinstance(ref, dict) else ref
                if ref_handle == handle:
                    role = (
                        ref.get("role", "Family") if isinstance(ref, dict) else "Family"
                    )
                    fid = family.get("gramps_id", "")
                    found.append(f"* Familie {fid} — {role}")
                    break

        if found:
            lines.extend(found)
        else:
            lines.append("* Keine Person gefunden")

        return [TextContent(type="text", text="\n".join(lines))]

    except Exception as e:
        return _format_error_response(e, "event details retrieval")


@with_client
async def get_place_tool(client, arguments: Dict) -> List[TextContent]:
    """
    Get place details and all events/persons at this place.
    Scans all events — fact-based, no guessing.
    """
    try:
        from ..gramps_id import resolve_handles

        arguments = await resolve_handles(arguments, {"handle": "place"}, client)
        handle = arguments.get("handle")
        settings = get_settings()
        tree_id = settings.gramps_tree_id
        privacy = PrivacyFilter(client, tree_id)
        if not handle:
            raise ValueError("handle or gramps_id is required")
        place = await client.make_api_call(
            ApiCalls.GET_PLACE, tree_id=tree_id, handle=handle
        )
        if not place:
            return [TextContent(type="text", text=f"Place {handle} not found")]
        gramps_id = place.get("gramps_id", handle)
        name = place.get("name", {}).get("value", "") or gramps_id
        place_type = place.get("type", "")
        lat = place.get("lat", "")
        lon = place.get("long", "")
        urls = place.get("urls", [])

        lines = [f"## {name} ({place_type}) — {gramps_id} [{handle}]", ""]
        if lat and lon:
            lines.append(f"* Koordinaten: {lat}°N {lon}°E")
        for url in urls:
            if isinstance(url, dict):
                lines.append(
                    f"* {url_description(url) or 'URL'}: {url.get('path', '')}"
                )

        # Scan all events for this place handle
        all_events = await client.make_api_call(
            ApiCalls.GET_EVENTS, tree_id=tree_id, params={"pagesize": 99999}
        )

        # Build event handle → person name lookup via all persons
        all_persons = await client.make_api_call(
            ApiCalls.GET_PEOPLE, tree_id=tree_id, params={"pagesize": 99999}
        )
        event_to_persons: dict = {}
        event_handles_here = {
            e.get("handle", "") for e in all_events if e.get("place", "") == handle
        }
        for person in all_persons:
            pid = person.get("gramps_id", "")
            for ref in person.get("event_ref_list", []):
                eh = ref.get("ref", "") if isinstance(ref, dict) else ref
                # Reason: a living check can cost an API call, so only do it for
                # persons that are actually shown.
                if eh in event_handles_here:
                    name_str = await privacy.name(person, "?")
                    event_to_persons.setdefault(eh, []).append(f"{name_str} ({pid})")

        # Collect events at this place
        hits = []
        hidden = 0
        for event in all_events:
            if event.get("place", "") == handle:
                event = await privacy.event(event)
                # Reason: listing the event here would reveal its hidden place.
                if event.get("living"):
                    hidden += 1
                    continue
                etype = event.get("type", "?")
                date = format_date(event.get("date", {}))
                eid = event.get("gramps_id", "")
                ehandle = event.get("handle", "")
                persons = event_to_persons.get(ehandle, [])
                persons_str = ", ".join(persons) if persons else "—"
                hits.append((date, f"* {date} — {etype} ({eid}): {persons_str}"))

        lines.append(f"**Events an diesem Ort ({len(hits) + hidden}):**")
        if hidden:
            lines.append(f"* {LIVING}: {hidden} Event(s) lebender Personen ausgeblendet")
        if hits:
            for _, line in sorted(hits):
                lines.append(line)
        elif not hidden:
            lines.append("* Keine Events gefunden")

        return [TextContent(type="text", text="\n".join(lines))]

    except Exception as e:
        return _format_error_response(e, "place details retrieval")


@with_client
async def get_note_tool(client, arguments: Dict) -> List[TextContent]:
    """
    Get full note text by gramps_id and find which persons/families have it linked.
    Scans all persons and families — fact-based, no guessing. Notes attached only to
    other object types (events, citations, sources, places, media) are not found here.
    """
    try:
        from ..gramps_id import resolve_handles

        arguments = await resolve_handles(arguments, {"handle": "note"}, client)
        handle = arguments.get("handle")
        settings = get_settings()
        tree_id = settings.gramps_tree_id
        privacy = PrivacyFilter(client, tree_id)
        if not handle:
            raise ValueError("gramps_id is required")
        note = await client.make_api_call(
            ApiCalls.GET_NOTE, tree_id=tree_id, handle=handle
        )
        if not note:
            return [TextContent(type="text", text=f"Note {handle} not found")]
        gramps_id = note.get("gramps_id", handle)
        note_type = note.get("type", "Unknown")
        text = note.get("text", {}).get("string", "")
        if await privacy.note_hidden(handle):
            text = f"{LIVING} (text hidden: attached to living persons only)"

        lines = [f"## {note_type} Note — {gramps_id} [{handle}]", "", text, ""]

        # Find persons and families with this note linked — scan all, GQL
        # cannot search inside arrays
        all_persons = await client.make_api_call(
            ApiCalls.GET_PEOPLE, tree_id=tree_id, params={"pagesize": 99999}
        )
        all_families = await client.make_api_call(
            ApiCalls.GET_FAMILIES, tree_id=tree_id, params={"pagesize": 99999}
        )

        found = []
        for person in all_persons:
            if handle in person.get("note_list", []):
                name = await privacy.name(person, "?")
                pid = person.get("gramps_id", "")
                found.append(f"* Person: {name} ({pid})")

        for family in all_families:
            if handle in family.get("note_list", []):
                fid = family.get("gramps_id", "")
                found.append(f"* Familie: {fid}")

        lines.append("**Verlinkt mit:**")
        if found:
            lines.extend(found)
        else:
            lines.append("* Keine Verknüpfungen gefunden")

        return [TextContent(type="text", text="\n".join(lines))]

    except Exception as e:
        return _format_error_response(e, "note details retrieval")


@with_client
async def get_citation_tool(client, arguments: Dict) -> List[TextContent]:
    """
    Get citation details: page, date, confidence, source, and attributes
    (including _APID, used by Ancestry-style record resolution). Also finds
    which persons/families/events reference this citation.
    Scans all persons/families/events — fact-based, no guessing. Citations
    attached only to other object types (media, places, sources, repositories)
    are not found by this scan.
    """
    try:
        from ..gramps_id import resolve_handles

        arguments = await resolve_handles(arguments, {"handle": "citation"}, client)
        handle = arguments.get("handle")
        settings = get_settings()
        tree_id = settings.gramps_tree_id
        privacy = PrivacyFilter(client, tree_id)
        if not handle:
            raise ValueError("handle or gramps_id is required")
        citation = await client.make_api_call(
            ApiCalls.GET_CITATION, tree_id=tree_id, handle=handle
        )
        if not citation:
            return [TextContent(type="text", text=f"Citation {handle} not found")]
        gramps_id = citation.get("gramps_id", handle)

        # Source title
        source_title = ""
        source_handle = citation.get("source_handle", "")
        if source_handle:
            try:
                source = await client.make_api_call(
                    ApiCalls.GET_SOURCE, tree_id=tree_id, handle=source_handle
                )
                source_title = source.get("title", "") if source else ""
            except Exception:
                pass

        page = citation.get("page", "")
        date = format_date(citation.get("date", {}))
        confidence = citation.get("confidence", 2)
        confidence_label = _CONFIDENCE_LABELS.get(confidence, f"Unknown({confidence})")

        header = f"## Citation — {gramps_id} [{handle}]"
        lines = [header, ""]
        if source_title:
            lines.append(f"* Quelle: {source_title} ({source_handle})")
        if page:
            lines.append(f"* Seite: {page}")
        if date != "date unknown":
            lines.append(f"* Datum: {date}")
        lines.append(f"* Konfidenz: {confidence_label}")

        attribute_list = citation.get("attribute_list", [])
        for attr in attribute_list:
            if not isinstance(attr, dict):
                continue
            attr_type = attr.get("type", {})
            attr_type_str = (
                attr_type.get("string", "")
                if isinstance(attr_type, dict)
                else str(attr_type)
            )
            attr_value = attr.get("value", "")
            lines.append(f"* Attribut {attr_type_str}: {attr_value}")

        note_list = citation.get("note_list", [])
        if note_list:
            note_ids = []
            for note_handle in note_list:
                try:
                    note = await client.make_api_call(
                        ApiCalls.GET_NOTE, tree_id=tree_id, handle=note_handle
                    )
                    if note:
                        note_ids.append(note.get("gramps_id", ""))
                except Exception:
                    continue
            if note_ids:
                lines.append(f"* Notizen: {', '.join(note_ids)}")

        media_list = citation.get("media_list", [])
        if media_list:
            media_ids = []
            for media_ref in media_list:
                if not isinstance(media_ref, dict):
                    continue
                media_handle = media_ref.get("ref", "")
                if not media_handle:
                    continue
                try:
                    media = await client.make_api_call(
                        ApiCalls.GET_MEDIA_ITEM, tree_id=tree_id, handle=media_handle
                    )
                    if media:
                        media_ids.append(media.get("gramps_id", ""))
                except Exception:
                    continue
            if media_ids:
                lines.append(f"* Medien: {', '.join(media_ids)}")

        # Find persons/families/events referencing this citation — scan all,
        # GQL cannot search inside arrays
        all_persons = await client.make_api_call(
            ApiCalls.GET_PEOPLE, tree_id=tree_id, params={"pagesize": 99999}
        )
        all_families = await client.make_api_call(
            ApiCalls.GET_FAMILIES, tree_id=tree_id, params={"pagesize": 99999}
        )
        all_events = await client.make_api_call(
            ApiCalls.GET_EVENTS, tree_id=tree_id, params={"pagesize": 99999}
        )

        found = []
        for person in all_persons:
            if handle in person.get("citation_list", []):
                name = await privacy.name(person, "?")
                pid = person.get("gramps_id", "")
                found.append(f"* Person: {name} ({pid})")
        for family in all_families:
            if handle in family.get("citation_list", []):
                fid = family.get("gramps_id", "")
                found.append(f"* Familie: {fid}")
        for event in all_events:
            if handle in event.get("citation_list", []):
                etype = event.get("type", "?")
                eid = event.get("gramps_id", "")
                found.append(f"* Event: {etype} ({eid})")

        lines.append("")
        lines.append("**Verwendet von:**")
        if found:
            lines.extend(found)
        else:
            lines.append("* Keine Verknüpfungen gefunden")

        return [TextContent(type="text", text="\n".join(lines))]

    except Exception as e:
        return _format_error_response(e, "citation details retrieval")


@with_client
async def merge_places_tool(client, arguments: Dict) -> List[TextContent]:
    """
    Merge a duplicate place (loser) into a canonical place (winner).
    Redirects all events from loser to winner. dry_run=True by default.
    """
    try:
        winner_id = arguments.get("winner_id")
        loser_id = arguments.get("loser_id")
        dry_run = arguments.get("dry_run", True)

        if not winner_id or not loser_id:
            raise ValueError("winner_id and loser_id are required")

        settings = get_settings()
        tree_id = settings.gramps_tree_id
        privacy = PrivacyFilter(client, tree_id)

        # Resolve both places
        winners = await client.make_api_call(
            ApiCalls.GET_PLACES,
            tree_id=tree_id,
            params={"gramps_id": winner_id, "pagesize": 1},
        )
        losers = await client.make_api_call(
            ApiCalls.GET_PLACES,
            tree_id=tree_id,
            params={"gramps_id": loser_id, "pagesize": 1},
        )

        if not winners:
            return [TextContent(type="text", text=f"Winner {winner_id} nicht gefunden")]
        if not losers:
            return [TextContent(type="text", text=f"Loser {loser_id} nicht gefunden")]

        winner = winners[0]
        loser = losers[0]
        winner_handle = winner["handle"]
        loser_handle = loser["handle"]
        winner_name = winner.get("name", {}).get("value", winner_id)
        loser_name = loser.get("name", {}).get("value", loser_id)

        if winner_handle == loser_handle:
            return [
                TextContent(
                    type="text", text="Winner und Loser sind identisch — nichts zu tun."
                )
            ]

        # Scan all events for loser place
        all_events = await client.make_api_call(
            ApiCalls.GET_EVENTS, tree_id=tree_id, params={"pagesize": 99999}
        )
        affected_events = [e for e in all_events if e.get("place", "") == loser_handle]

        # Scan all places for child-places that reference the loser as parent
        all_places = await client.make_api_call(
            ApiCalls.GET_PLACES, tree_id=tree_id, params={"pagesize": 99999}
        )
        affected_child_places = [
            p
            for p in all_places
            if any(
                (r.get("ref", "") if isinstance(r, dict) else r) == loser_handle
                for r in p.get("placeref_list", [])
            )
        ]

        # The loser's placeref_list (parent-place link) is deliberately NOT
        # transferred to the winner, even if the winner has none — a
        # duplicate "loser" place with bad hierarchy data is exactly the
        # kind of place that gets merged away, so its parent link is not
        # trustworthy just because the winner's is empty (issue #51).
        loser_placrefs = loser.get("placeref_list", [])

        prefix = "[DRY RUN] " if dry_run else ""
        lines = [
            f"{prefix}merge_places: {loser_name} ({loser_id}) → {winner_name} ({winner_id})",
            f"{len(affected_events)} Events, {len(affected_child_places)} untergeordnete Orte betroffen",
        ]
        if loser_placrefs:
            lines.append(
                f"Loser hatte {len(loser_placrefs)} übergeordnete(n) Ort(e) — "
                "wird NICHT übernommen (ggf. manuell auf dem Winner setzen)."
            )
        lines.append("")

        for event in affected_events:
            event = await privacy.event(event)
            # Reason: the ID would reveal the hidden place of this event.
            if event.get("living"):
                lines.append(f"* Event: {LIVING}")
                continue
            eid = event.get("gramps_id", "?")
            etype = event.get("type", "?")
            date_str = format_date(event.get("date", {}))
            lines.append(f"* Event: {etype} {date_str} ({eid})")
        for place in affected_child_places:
            lines.append(
                f"* Ort: {place.get('name', {}).get('value', '?')} ({place.get('gramps_id', '?')})"
            )

        if not dry_run:
            # Redirect events
            for event in affected_events:
                await client.make_api_call(
                    ApiCalls.PUT_EVENT,
                    tree_id=tree_id,
                    handle=event["handle"],
                    params={"handle": event["handle"], "place": winner_handle},
                )
            # Redirect child places: replace loser ref with winner ref
            for place in affected_child_places:
                new_refs = [
                    (
                        {**r, "ref": winner_handle}
                        if (r.get("ref") if isinstance(r, dict) else r) == loser_handle
                        else r
                    )
                    for r in place.get("placeref_list", [])
                ]
                await client.make_api_call(
                    ApiCalls.PUT_PLACE,
                    tree_id=tree_id,
                    handle=place["handle"],
                    params={"handle": place["handle"], "placeref_list": new_refs},
                )
            # Delete loser
            await client.make_api_call(
                ApiCalls.DELETE_PLACE, tree_id=tree_id, handle=loser_handle
            )
            lines.append(f"\nFertig. {loser_id} ({loser_name}) gelöscht.")

        if dry_run:
            lines.append("\nRe-run mit dry_run=False um anzuwenden.")

        return [TextContent(type="text", text="\n".join(lines))]

    except Exception as e:
        return _format_error_response(e, "merge places")


@with_client
async def merge_events_tool(client, arguments: Dict) -> List[TextContent]:
    """
    Merge a duplicate event (loser) into a canonical event (winner).
    Transfers citations, notes, media and attributes from loser to winner.
    Removes loser from all person and family event_ref_lists, then deletes loser.
    dry_run=True by default.
    """
    try:
        winner_id = arguments.get("winner_id")
        loser_id = arguments.get("loser_id")
        dry_run = arguments.get("dry_run", True)

        if not winner_id or not loser_id:
            raise ValueError("winner_id and loser_id are required")

        settings = get_settings()
        tree_id = settings.gramps_tree_id
        privacy = PrivacyFilter(client, tree_id)

        winners = await client.make_api_call(
            ApiCalls.GET_EVENTS,
            tree_id=tree_id,
            params={"gramps_id": winner_id, "pagesize": 1},
        )
        losers = await client.make_api_call(
            ApiCalls.GET_EVENTS,
            tree_id=tree_id,
            params={"gramps_id": loser_id, "pagesize": 1},
        )
        if not winners:
            return [TextContent(type="text", text=f"Winner {winner_id} nicht gefunden")]
        if not losers:
            return [TextContent(type="text", text=f"Loser {loser_id} nicht gefunden")]

        winner = winners[0]
        loser = losers[0]
        winner_handle = winner["handle"]
        loser_handle = loser["handle"]

        if winner_handle == loser_handle:
            return [TextContent(type="text", text="Winner und Loser sind identisch.")]

        def _merge_unique(winner_lst: list, loser_lst: list) -> list:
            """Append loser items not already in winner (by handle/identity)."""

            def _key(i):
                return (i.get("ref") if isinstance(i, dict) else i) or str(i)

            existing = {_key(i) for i in winner_lst}
            return winner_lst + [i for i in loser_lst if _key(i) not in existing]

        # Merge citations, notes, media, attributes from loser (no duplicates)
        merged_cits = winner.get("citation_list", []) + [
            c
            for c in loser.get("citation_list", [])
            if c not in winner.get("citation_list", [])
        ]
        merged_notes = _merge_unique(
            winner.get("note_list", []), loser.get("note_list", [])
        )
        merged_media = _merge_unique(
            winner.get("media_list", []), loser.get("media_list", [])
        )
        merged_attrs = _merge_unique(
            winner.get("attribute_list", []), loser.get("attribute_list", [])
        )

        def _has_event_ref(obj: dict) -> bool:
            return any(
                (r.get("ref", "") if isinstance(r, dict) else r) == loser_handle
                for r in obj.get("event_ref_list", [])
            )

        # Find persons and families with loser event
        all_persons = await client.make_api_call(
            ApiCalls.GET_PEOPLE, tree_id=tree_id, params={"pagesize": 99999}
        )
        all_families = await client.make_api_call(
            ApiCalls.GET_FAMILIES, tree_id=tree_id, params={"pagesize": 99999}
        )
        affected_persons = [p for p in all_persons if _has_event_ref(p)]
        affected_families = [f for f in all_families if _has_event_ref(f)]

        prefix = "[DRY RUN] " if dry_run else ""
        winner_date = format_date((await privacy.event(winner)).get("date", {}))
        loser_date = format_date((await privacy.event(loser)).get("date", {}))
        loser_cits = loser.get("citation_list", [])
        winner_cits = winner.get("citation_list", [])
        lines = [
            f"{prefix}merge_events: {loser_id} ({loser_date}) → {winner_id} ({winner_date})",
            f"Citations: {len(winner_cits)} + {len(loser_cits)} → {len(merged_cits)}",
            f"Personen betroffen: {len(affected_persons)}, Familien betroffen: {len(affected_families)}",
            "",
        ]
        for p in affected_persons:
            name = await privacy.name(p)
            lines.append(
                f"* Person: {name} ({p.get('gramps_id', '?')})"
            )
        for f in affected_families:
            lines.append(f"* Familie ({f.get('gramps_id', '?')})")

        if not dry_run:
            # Update winner: merge citations, notes, media, attributes
            await client.make_api_call(
                ApiCalls.PUT_EVENT,
                tree_id=tree_id,
                handle=winner_handle,
                params={
                    "handle": winner_handle,
                    "citation_list": merged_cits,
                    "note_list": merged_notes,
                    "media_list": merged_media,
                    "attribute_list": merged_attrs,
                },
            )
            # Remove loser from each person's event_ref_list
            for person in affected_persons:
                new_refs = [
                    r
                    for r in person.get("event_ref_list", [])
                    if (r.get("ref", "") if isinstance(r, dict) else r) != loser_handle
                ]
                await client.make_api_call(
                    ApiCalls.PUT_PERSON,
                    tree_id=tree_id,
                    handle=person["handle"],
                    params={"handle": person["handle"], "event_ref_list": new_refs},
                )
            # Remove loser from each family's event_ref_list
            for family in affected_families:
                new_refs = [
                    r
                    for r in family.get("event_ref_list", [])
                    if (r.get("ref", "") if isinstance(r, dict) else r) != loser_handle
                ]
                await client.make_api_call(
                    ApiCalls.PUT_FAMILY,
                    tree_id=tree_id,
                    handle=family["handle"],
                    params={"handle": family["handle"], "event_ref_list": new_refs},
                )
            # Delete loser event
            await client.make_api_call(
                ApiCalls.DELETE_EVENT, tree_id=tree_id, handle=loser_handle
            )
            lines.append(
                f"\nFertig. {loser_id} gelöscht, Citations/Notes/Media gesichert."
            )
        else:
            lines.append("\nRe-run mit dry_run=False um anzuwenden.")

        return [TextContent(type="text", text="\n".join(lines))]

    except Exception as e:
        return _format_error_response(e, "merge events")


@with_client
async def merge_citations_tool(client, arguments: Dict) -> List[TextContent]:
    """
    Merge a duplicate citation (loser) into a canonical citation (winner).
    Redirects citation references from loser to winner across events, persons,
    families, places, and media, then deletes loser.
    dry_run=True by default.
    """
    try:
        winner_id = arguments.get("winner_id")
        loser_id = arguments.get("loser_id")
        dry_run = arguments.get("dry_run", True)

        if not winner_id or not loser_id:
            raise ValueError("winner_id and loser_id are required")

        settings = get_settings()
        tree_id = settings.gramps_tree_id
        privacy = PrivacyFilter(client, tree_id)

        winners = await client.make_api_call(
            ApiCalls.GET_CITATIONS,
            tree_id=tree_id,
            params={"gramps_id": winner_id, "pagesize": 1},
        )
        losers = await client.make_api_call(
            ApiCalls.GET_CITATIONS,
            tree_id=tree_id,
            params={"gramps_id": loser_id, "pagesize": 1},
        )
        if not winners:
            return [TextContent(type="text", text=f"Winner {winner_id} nicht gefunden")]
        if not losers:
            return [TextContent(type="text", text=f"Loser {loser_id} nicht gefunden")]

        winner_handle = winners[0]["handle"]
        loser_handle = losers[0]["handle"]

        if winner_handle == loser_handle:
            return [TextContent(type="text", text="Winner und Loser sind identisch.")]

        def _has_citation(obj: dict) -> bool:
            return loser_handle in obj.get("citation_list", [])

        def _replace_citation(cits: list) -> list:
            """Replace loser with winner, deduplicate."""
            new_cits: list = []
            seen: set = set()
            for c in cits:
                target = winner_handle if c == loser_handle else c
                if target not in seen:
                    new_cits.append(target)
                    seen.add(target)
            return new_cits

        # Scan all object types that carry citation_list
        all_events = await client.make_api_call(
            ApiCalls.GET_EVENTS, tree_id=tree_id, params={"pagesize": 99999}
        )
        all_persons = await client.make_api_call(
            ApiCalls.GET_PEOPLE, tree_id=tree_id, params={"pagesize": 99999}
        )
        all_families = await client.make_api_call(
            ApiCalls.GET_FAMILIES, tree_id=tree_id, params={"pagesize": 99999}
        )
        all_places = await client.make_api_call(
            ApiCalls.GET_PLACES, tree_id=tree_id, params={"pagesize": 99999}
        )
        all_media = await client.make_api_call(
            ApiCalls.GET_MEDIA, tree_id=tree_id, params={"pagesize": 99999}
        )

        affected_events = [e for e in all_events if _has_citation(e)]
        affected_persons = [p for p in all_persons if _has_citation(p)]
        affected_families = [f for f in all_families if _has_citation(f)]
        affected_places = [p for p in all_places if _has_citation(p)]
        affected_media = [m for m in all_media if _has_citation(m)]

        total = (
            len(affected_events)
            + len(affected_persons)
            + len(affected_families)
            + len(affected_places)
            + len(affected_media)
        )
        prefix = "[DRY RUN] " if dry_run else ""
        lines = [
            f"{prefix}merge_citations: {loser_id} → {winner_id}",
            (
                f"{total} Objekte betroffen ({len(affected_events)} Events, "
                f"{len(affected_persons)} Personen, {len(affected_families)} Familien, "
                f"{len(affected_places)} Orte, {len(affected_media)} Medien)"
            ),
            "",
        ]
        for e in affected_events:
            lines.append(f"* Event: {e.get('type', '?')} ({e.get('gramps_id', '?')})")
        for p in affected_persons:
            name = await privacy.name(p)
            lines.append(
                f"* Person: {name} ({p.get('gramps_id', '?')})"
            )
        for f in affected_families:
            lines.append(f"* Familie ({f.get('gramps_id', '?')})")
        for p in affected_places:
            lines.append(
                f"* Ort: {p.get('name', {}).get('value', '?')} ({p.get('gramps_id', '?')})"
            )
        for m in affected_media:
            lines.append(f"* Medium ({m.get('gramps_id', '?')})")

        if not dry_run:
            for event in affected_events:
                await client.make_api_call(
                    ApiCalls.PUT_EVENT,
                    tree_id=tree_id,
                    handle=event["handle"],
                    params={
                        "handle": event["handle"],
                        "citation_list": _replace_citation(
                            event.get("citation_list", [])
                        ),
                    },
                )
            for person in affected_persons:
                await client.make_api_call(
                    ApiCalls.PUT_PERSON,
                    tree_id=tree_id,
                    handle=person["handle"],
                    params={
                        "handle": person["handle"],
                        "citation_list": _replace_citation(
                            person.get("citation_list", [])
                        ),
                    },
                )
            for family in affected_families:
                await client.make_api_call(
                    ApiCalls.PUT_FAMILY,
                    tree_id=tree_id,
                    handle=family["handle"],
                    params={
                        "handle": family["handle"],
                        "citation_list": _replace_citation(
                            family.get("citation_list", [])
                        ),
                    },
                )
            for place in affected_places:
                await client.make_api_call(
                    ApiCalls.PUT_PLACE,
                    tree_id=tree_id,
                    handle=place["handle"],
                    params={
                        "handle": place["handle"],
                        "citation_list": _replace_citation(
                            place.get("citation_list", [])
                        ),
                    },
                )
            for media in affected_media:
                await client.make_api_call(
                    ApiCalls.PUT_MEDIA_ITEM,
                    tree_id=tree_id,
                    handle=media["handle"],
                    params={
                        "handle": media["handle"],
                        "citation_list": _replace_citation(
                            media.get("citation_list", [])
                        ),
                    },
                )
            await client.make_api_call(
                ApiCalls.DELETE_CITATION, tree_id=tree_id, handle=loser_handle
            )
            lines.append(f"\nFertig. {loser_id} gelöscht.")
        else:
            lines.append("\nRe-run mit dry_run=False um anzuwenden.")

        return [TextContent(type="text", text="\n".join(lines))]

    except Exception as e:
        return _format_error_response(e, "merge citations")


@with_client
async def find_duplicate_citations_tool(client, arguments: Dict) -> List[TextContent]:
    """
    Find duplicate citations grouped by (source, page).
    Two citations are duplicates when they reference the same source at the same page.
    Returns groups sorted by count (most duplicates first).
    """
    try:
        settings = get_settings()
        tree_id = settings.gramps_tree_id
        max_results = arguments.get("max_results", 50)
        source_filter = (arguments.get("source_filter") or "").lower()

        all_citations = await client.make_api_call(
            ApiCalls.GET_CITATIONS, tree_id=tree_id, params={"pagesize": 99999}
        )

        # Group by (source_handle, page)
        groups: dict = {}
        for cit in all_citations:
            source_handle = cit.get("source_handle", "")
            page = (cit.get("page") or "").strip()
            key = (source_handle, page)
            groups.setdefault(key, []).append(cit)

        duplicates = {k: v for k, v in groups.items() if len(v) > 1}

        if not duplicates:
            return [TextContent(type="text", text="Keine Duplikate gefunden.")]

        # Resolve source names (cached)
        source_cache: dict = {}
        unique_sources = {sh for sh, _ in duplicates}
        for sh in unique_sources:
            try:
                src = await client.make_api_call(
                    ApiCalls.GET_SOURCE, tree_id=tree_id, handle=sh
                )
                source_cache[sh] = src.get("title", sh[:16])
            except Exception:
                source_cache[sh] = sh[:16]

        # Filter by source name if requested
        if source_filter:
            duplicates = {
                k: v
                for k, v in duplicates.items()
                if source_filter in source_cache.get(k[0], "").lower()
            }
            if not duplicates:
                return [TextContent(type="text", text="Keine Duplikate gefunden.")]

        # Sort by count descending, limit output
        sorted_groups = sorted(duplicates.items(), key=lambda x: -len(x[1]))[
            :max_results
        ]

        total = sum(len(v) - 1 for v in duplicates.values())
        lines = [
            f"Citation-Duplikate: {len(duplicates)} Gruppen, {total} überflüssige Citations",
            f"(Zeige {len(sorted_groups)} von {len(duplicates)}, sortiert nach Häufigkeit)",
            "",
        ]
        for (source_handle, page), cits in sorted_groups:
            source_name = source_cache.get(source_handle, "?")
            page_str = f'"{page}"' if page else "(keine Seite)"
            ids = ", ".join(c.get("gramps_id", "?") for c in cits)
            lines.append(f"**{source_name[:70]}**")
            lines.append(f"  Seite: {page_str} → {len(cits)}×: {ids}")

        return [TextContent(type="text", text="\n".join(lines))]

    except Exception as e:
        return _format_error_response(e, "find duplicate citations")


@with_client
async def merge_families_tool(client, arguments: Dict) -> List[TextContent]:
    """
    Merge a duplicate family (loser) into a canonical family (winner).
    - Redirects person family_list / parent_family_list references.
    - Merges loser's child_ref_list, event_ref_list, citation_list,
      note_list, and media_list into winner (no data lost).
    - Deletes the loser family.
    dry_run=True by default.
    """
    try:
        winner_id = arguments.get("winner_id")
        loser_id = arguments.get("loser_id")
        dry_run = arguments.get("dry_run", True)

        if not winner_id or not loser_id:
            raise ValueError("winner_id and loser_id are required")

        settings = get_settings()
        tree_id = settings.gramps_tree_id
        privacy = PrivacyFilter(client, tree_id)

        winners = await client.make_api_call(
            ApiCalls.GET_FAMILIES,
            tree_id=tree_id,
            params={"gramps_id": winner_id, "pagesize": 1},
        )
        losers = await client.make_api_call(
            ApiCalls.GET_FAMILIES,
            tree_id=tree_id,
            params={"gramps_id": loser_id, "pagesize": 1},
        )
        if not winners:
            return [TextContent(type="text", text=f"Winner {winner_id} nicht gefunden")]
        if not losers:
            return [TextContent(type="text", text=f"Loser {loser_id} nicht gefunden")]

        winner = winners[0]
        loser = losers[0]
        winner_handle = winner["handle"]
        loser_handle = loser["handle"]

        if winner_handle == loser_handle:
            return [TextContent(type="text", text="Winner und Loser sind identisch.")]

        def _merge_ref_list(winner_lst: list, loser_lst: list) -> list:
            """Append loser items not already present in winner.

            Items are either dicts (with a 'ref' key) or plain handle strings.
            """

            def _key(i):
                return i.get("ref") if isinstance(i, dict) else i

            existing = {_key(i) for i in winner_lst}
            return winner_lst + [i for i in loser_lst if _key(i) not in existing]

        # Merge loser's lists into winner
        merged_children = _merge_ref_list(
            winner.get("child_ref_list", []), loser.get("child_ref_list", [])
        )
        merged_events = _merge_ref_list(
            winner.get("event_ref_list", []), loser.get("event_ref_list", [])
        )
        merged_cits = winner.get("citation_list", []) + [
            c
            for c in loser.get("citation_list", [])
            if c not in winner.get("citation_list", [])
        ]
        merged_notes = _merge_ref_list(
            winner.get("note_list", []), loser.get("note_list", [])
        )
        merged_media = _merge_ref_list(
            winner.get("media_list", []), loser.get("media_list", [])
        )

        new_children = len(merged_children) - len(winner.get("child_ref_list", []))
        new_events = len(merged_events) - len(winner.get("event_ref_list", []))

        # Find persons with loser in family_list or parent_family_list
        all_persons = await client.make_api_call(
            ApiCalls.GET_PEOPLE, tree_id=tree_id, params={"pagesize": 99999}
        )
        affected_as_parent = [
            p for p in all_persons if loser_handle in p.get("family_list", [])
        ]
        affected_as_child = [
            p for p in all_persons if loser_handle in p.get("parent_family_list", [])
        ]

        prefix = "[DRY RUN] " if dry_run else ""
        lines = [
            f"{prefix}merge_families: {loser_id} → {winner_id}",
            f"{len(affected_as_parent)} Elternteile, {len(affected_as_child)} Kinder betroffen",
            f"+{new_children} Kinder, +{new_events} Events vom Loser übernommen",
            "",
        ]
        for p in affected_as_parent + affected_as_child:
            name = await privacy.name(p)
            role = "Elternteil" if p in affected_as_parent else "Kind"
            lines.append(f"* {name} ({p.get('gramps_id', '?')}) — {role}")

        if not dry_run:
            # Update winner: merge children, events, citations, notes, media
            await client.make_api_call(
                ApiCalls.PUT_FAMILY,
                tree_id=tree_id,
                handle=winner_handle,
                params={
                    "handle": winner_handle,
                    "child_ref_list": merged_children,
                    "event_ref_list": merged_events,
                    "citation_list": merged_cits,
                    "note_list": merged_notes,
                    "media_list": merged_media,
                },
            )
            # Redirect person family_list references
            for p in affected_as_parent:
                new_fl = list(
                    dict.fromkeys(
                        winner_handle if h == loser_handle else h
                        for h in p.get("family_list", [])
                    )
                )
                await client.make_api_call(
                    ApiCalls.PUT_PERSON,
                    tree_id=tree_id,
                    handle=p["handle"],
                    params={"handle": p["handle"], "family_list": new_fl},
                )
            # Redirect person parent_family_list references
            for p in affected_as_child:
                new_pfl = list(
                    dict.fromkeys(
                        winner_handle if h == loser_handle else h
                        for h in p.get("parent_family_list", [])
                    )
                )
                await client.make_api_call(
                    ApiCalls.PUT_PERSON,
                    tree_id=tree_id,
                    handle=p["handle"],
                    params={"handle": p["handle"], "parent_family_list": new_pfl},
                )
            await client.make_api_call(
                ApiCalls.DELETE_FAMILY, tree_id=tree_id, handle=loser_handle
            )
            lines.append(f"\nFertig. {loser_id} gelöscht.")
        else:
            lines.append("\nRe-run mit dry_run=False um anzuwenden.")

        return [TextContent(type="text", text="\n".join(lines))]

    except Exception as e:
        return _format_error_response(e, "merge families")


@with_client
async def find_duplicate_events_tool(client, arguments: Dict) -> List[TextContent]:
    """
    Find duplicate events per person: same type + same date on the same person.
    Returns candidate pairs sorted by count. Use merge_events to fix them.
    """
    try:
        from ..models.api_calls import ApiCalls
        from ..handlers.date_handler import format_date

        settings = get_settings()
        tree_id = settings.gramps_tree_id
        privacy = PrivacyFilter(client, tree_id)
        max_results = arguments.get("max_results", 50)
        gramps_id_filter = arguments.get("gramps_id")

        all_persons = await client.make_api_call(
            ApiCalls.GET_PEOPLE, tree_id=tree_id, params={"pagesize": 99999}
        )

        if gramps_id_filter:
            all_persons = [
                p for p in all_persons if p.get("gramps_id") == gramps_id_filter
            ]

        duplicates = []
        for person in all_persons:
            pid = person.get("gramps_id", "")
            erefs = person.get("event_ref_list", [])
            events_data = []
            for ref in erefs:
                eh = ref.get("ref", "") if isinstance(ref, dict) else ref
                if not eh:
                    continue
                try:
                    ev = await client.make_api_call(
                        ApiCalls.GET_EVENT, tree_id=tree_id, handle=eh
                    )
                    etype = ev.get("type", "?")
                    date = ev.get("date", {})
                    dateval = (
                        tuple(date.get("dateval", [])) if isinstance(date, dict) else ()
                    )
                    modifier = date.get("modifier", 0) if isinstance(date, dict) else 0
                    key = (etype, dateval, modifier)
                    events_data.append(
                        (key, etype, ev.get("gramps_id", "?"), eh, format_date(date))
                    )
                except Exception:
                    continue

            groups: dict = {}
            for key, etype, eid, eh, date_str in events_data:
                groups.setdefault(key, []).append((eid, eh, date_str, etype))

            for key, items in groups.items():
                if len(items) > 1:
                    duplicates.append((person, pid, items))

        total = sum(len(v) - 1 for _, _, v in duplicates)
        shown = duplicates[:max_results]
        lines = [
            f"Duplikat-Events: {len(duplicates)} Gruppen, {total} überflüssige Events",
            f"(Zeige {len(shown)} von {len(duplicates)})",
            "",
        ]
        for person, pid, items in shown:
            name = await privacy.name(person)
            etype = items[0][3]
            event = await privacy.event({"handle": items[0][1]})
            date_str = LIVING if event.get("living") else items[0][2]
            eids = ", ".join(i[0] for i in items)
            lines.append(f"**{name} ({pid})** — {etype} {date_str}: {eids}")

        return [TextContent(type="text", text="\n".join(lines))]

    except Exception as e:
        return _format_error_response(e, "find duplicate events")


async def get_type_tool(arguments: Dict) -> List[TextContent]:
    """Universal get tool for person and family details."""
    entity_type = arguments.get("type")
    # Reason: the server passes validated params, where type is an enum.
    entity_type = getattr(entity_type, "value", entity_type)
    handle = arguments.get("handle")
    gramps_id = arguments.get("gramps_id")

    if not handle and not gramps_id:
        return [TextContent(type="text", text="Error: handle or gramps_id is required")]

    # If gramps_id provided but no handle, find the handle first
    if gramps_id and not handle:
        from .search_basic import find_type_tool

        search_result = await find_type_tool(
            {"type": entity_type, "gql": f'gramps_id="{gramps_id}"', "max_results": 1}
        )

        # Extract handle from search result
        search_text = search_result[0].text
        # Reason: pass search failures (e.g. no database connected) on unchanged
        # instead of reporting them as a missing record.
        if search_text.startswith("Error:"):
            return search_result

        import re

        # Reason: the handle ends its result line; names can contain brackets too.
        handle_match = re.search(r"\[([^\]]+)\]\s*$", search_text, re.MULTILINE)
        if not handle_match:
            return [
                TextContent(
                    type="text",
                    text=f"Error: {entity_type} with gramps_id '{gramps_id}' not found",
                )
            ]
        handle = handle_match.group(1)

    if entity_type == "person":
        return await get_person_tool({"person_handle": handle})
    elif entity_type == "family":
        return await get_family_tool({"family_handle": handle})

    return [
        TextContent(
            type="text",
            text=f"Error: get_type supports person and family, not '{entity_type}'",
        )
    ]

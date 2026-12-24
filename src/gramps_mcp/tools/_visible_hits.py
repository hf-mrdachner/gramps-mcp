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
Runs a search for the search tools and withholds hits in privacy mode.

A hit confirms the value that was searched for. Living persons, their events and
their notes are therefore left out completely instead of being redacted, and the
answer says that something was withheld, so that it is not taken for "nothing
found" (issue #73).
"""

import asyncio
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from pydantic import BaseModel

from ..models.api_calls import ApiCalls
from ..privacy import PrivacyFilter, has_local_data

# Reason: fixed text. An ID, a type or a number would give away hidden data.
WITHHELD_NOTICE = (
    "Note: the database contains matching records that cannot be returned in "
    "privacy mode (living persons, their events or notes). This is not the same as "
    "'nothing found': do not create a new record because of it, ask the user."
)
CUT_OFF_NOTICE = (
    "Note: not all matches were checked, because privacy mode makes long searches "
    "slow. There may be more results: narrow the search or ask for more of them."
)

# Object type of the hits of each call that can return private objects.
# Full-text search names the type in every hit instead.
_PRIVATE_KINDS = {
    ApiCalls.GET_PEOPLE: "person",
    ApiCalls.GET_EVENTS: "event",
    ApiCalls.GET_NOTES: "note",
    ApiCalls.GET_SEARCH: None,
}

# Reason: on Gramps Web every living check is a request of its own.
WEB_PAGE_SIZE = 100
WEB_MAX_PAGES = 5  # more if the caller asks for more results than that
WEB_PARALLEL_CHECKS = 10
_DEFAULT_PAGE_SIZE = 20


@dataclass
class SearchHits:
    """Result of a search, ready for display."""

    hits: List[Dict] = field(default_factory=list)
    # Number of matches, without withheld ones
    total: int = 0
    # There are more visible matches than total says
    more: bool = False
    withheld: bool = False
    cut_off: bool = False

    def render(self, noun: str, suffix: str = "", body: str = "") -> str:
        """
        Build the text of the answer.

        Args:
            noun (str): What was searched for, in the plural.
            suffix (str): Text after the noun, e.g. " matching 'x'".
            body (str): The formatted hits.

        Returns:
            str: Header, hits and notices.
        """
        notices = []
        if self.withheld:
            notices.append(WITHHELD_NOTICE)
        if self.cut_off:
            notices.append(CUT_OFF_NOTICE)
        if not self.hits:
            return "\n".join(notices) or f"No {noun} found{suffix}"
        shown = len(self.hits)
        count = f"more than {self.total}" if self.more else str(self.total)
        header = f"Found {count} {noun}{suffix}"
        if self.more or self.total > shown:
            header += f" (showing {shown})"
        return f"{header}:\n\n{body}" + "\n".join(notices)


async def visible_hits(
    client, api_call: ApiCalls, params: BaseModel, tree_id: str
) -> SearchHits:
    """
    Run a search and leave out what privacy mode does not allow to be returned.

    Args:
        client: Any Gramps backend client instance.
        api_call (ApiCalls): List or full-text search call.
        params (BaseModel): Validated search parameters.
        tree_id (str): Family tree identifier.

    Returns:
        SearchHits: The hits to display and what to say about the others.
    """
    privacy = PrivacyFilter(client, tree_id)
    if not privacy.active or api_call not in _PRIVATE_KINDS:
        return await _all_hits(client, api_call, params, tree_id)

    wanted = params.pagesize or _DEFAULT_PAGE_SIZE
    skip = ((params.page or 1) - 1) * wanted
    found = SearchHits()
    # Reason: checks of a local database are cheap and cannot run in parallel.
    parallel = 1 if has_local_data(client) else WEB_PARALLEL_CHECKS

    async def is_withheld(item: Dict) -> bool:
        kind = _PRIVATE_KINDS[api_call] or str(item.get("object_type", "")).lower()
        return await privacy.withheld(kind, item.get("object", item))

    needed = skip + wanted
    async for items in _matches(client, api_call, params, tree_id, needed, found):
        for start in range(0, len(items), parallel):
            if parallel > 1 and len(found.hits) == wanted:
                # Reason: looking for one more visible match could take hundreds
                # of requests, so only say that there may be more.
                found.cut_off = True
                return found
            chunk = items[start : start + parallel]
            checks = await asyncio.gather(*(is_withheld(item) for item in chunk))
            for item, withheld in zip(chunk, checks):
                if withheld:
                    found.withheld = True
                elif skip:
                    skip -= 1
                    found.total += 1
                elif len(found.hits) < wanted:
                    found.hits.append(item)
                    found.total += 1
                else:
                    # Reason: checking all matches only to count them is slow.
                    found.more = True
                    return found
    return found


async def _all_hits(
    client, api_call: ApiCalls, params: BaseModel, tree_id: str
) -> SearchHits:
    """Run a search whose hits need no privacy check."""
    total: Optional[int] = None
    if api_call == ApiCalls.GET_SEARCH:
        response, headers = await client.make_api_call(
            api_call=api_call, params=params, tree_id=tree_id, with_headers=True
        )
        if headers.get("x-total-count") is not None:
            total = int(headers["x-total-count"])
    else:
        response = await client.make_api_call(
            api_call=api_call, params=params, tree_id=tree_id
        )
        if isinstance(response, dict):
            total = response.get("total_count")
    items = _items(response)
    hits = items[: params.pagesize] if params.pagesize else items
    return SearchHits(hits=hits, total=len(items) if total is None else total)


def _items(response) -> List[Dict]:
    """Return the hits in a response, which is a list or a dict with "data"."""
    items = response if isinstance(response, list) else response.get("data", [])
    return [item for item in items if isinstance(item, dict)]


async def _matches(
    client,
    api_call: ApiCalls,
    params: BaseModel,
    tree_id: str,
    needed: int,
    found: SearchHits,
):
    """
    Yield lists of matches, independent of the requested page.

    Sets found.cut_off if matches were left unread. At least ``needed`` matches
    are read if there are that many.

    Reason: withheld hits must not use up the page, otherwise visible matches
    behind them would be lost without a trace.
    """

    async def fetch(page: int, pagesize: int) -> List[Dict]:
        page_params = params.model_copy(update={"page": page, "pagesize": pagesize})
        return _items(
            await client.make_api_call(
                api_call=api_call, params=page_params, tree_id=tree_id
            )
        )

    if has_local_data(client):
        # Reason: the local backends scan everything anyway, and their full-text
        # search ignores the page number.
        yield await fetch(1, 10**9)
        return
    pages = max(WEB_MAX_PAGES, -(-needed // WEB_PAGE_SIZE))
    for page in range(1, pages + 1):
        items = await fetch(page, WEB_PAGE_SIZE)
        # Reason: only an empty page is the end. The server can leave out single
        # hits after paging, so a short page may have others behind it.
        if not items:
            return
        yield items
    found.cut_off = bool(await fetch(pages + 1, WEB_PAGE_SIZE))

"""
Searches in privacy mode must not confirm hidden data (issue #73).

Living persons, their events and their notes are withheld from search results.
The answer says that something was withheld, but not what or how much.
"""

import json
import sqlite3

import pytest

from gramps_mcp import privacy
from gramps_mcp.models.api_calls import ApiCalls
from gramps_mcp.tools import _visible_hits
from gramps_mcp.tools import search_basic as basic
from gramps_mcp.tools import search_details as details

from .conftest_sqlite import _name
from .test_privacy_leaks import _clone, _update, leak_db  # noqa: F401 - fixture

NOTICE = _visible_hits.WITHHELD_NOTICE


async def _find(kind, gql, **extra):
    result = await basic.find_type_tool({"type": kind, "gql": gql, **extra})
    return result[0].text


async def _find_anything(query, **extra):
    return (await basic.find_anything_tool({"query": query, **extra}))[0].text


WITHHELD = [
    # The examples of the issue: birthplace, birth year, name of a known ID
    ("event", 'place="h_pl_secret"'),
    ("event", "date.dateval[2]=1952"),
    ("person", "primary_name.first_name=Jane"),
    ("person", 'gramps_id="I0002"'),
    # Marriage of a deceased and a living partner
    ("event", 'gramps_id="E0004"'),
    ("note", "text.string~hush"),
]


@pytest.mark.parametrize("kind,gql", WITHHELD)
async def test_only_the_notice_is_returned(leak_db, kind, gql):  # noqa: F811
    """The whole answer is fixed text, so it cannot carry an ID or a count."""
    assert await _find(kind, gql) == NOTICE


@pytest.mark.parametrize("kind,gql", WITHHELD)
async def test_privacy_off_returns_the_hits(leak_db, monkeypatch, kind, gql):  # noqa: F811
    monkeypatch.setenv("GRAMPS_PRIVACY_MODE", "false")
    text = await _find(kind, gql)
    assert text.startswith("Found ") and NOTICE not in text


async def test_nothing_found_is_distinguishable(leak_db):  # noqa: F811
    assert await _find("person", "primary_name.first_name=Nobody") == "No people found"
    assert "No records found" in await _find_anything("Nobody")


async def test_full_text_search_withholds_too(leak_db):  # noqa: F811
    for query in ("Jane", "hush"):
        assert await _find_anything(query) == NOTICE


async def test_visible_hits_are_counted_without_the_withheld_ones(leak_db):  # noqa: F811
    text = await _find("person", "gender>=0")
    assert text.startswith("Found 2 people:")
    assert "John Robert" in text and "Opa Uralt" in text
    assert "[Living]" not in text and "I0002" not in text
    assert text.endswith(NOTICE)


async def test_withheld_hits_do_not_use_up_the_page(leak_db):  # noqa: F811
    """Deceased persons listed after living ones must still be returned."""
    conn = sqlite3.connect(leak_db)
    with conn:
        _clone(conn, "person", "h_pe_old", "h_pe_zz", "I0099",
               primary_name=_name("Jane", "Uralt"))
    conn.close()
    gql = "primary_name.first_name=Jane"
    for text in (
        await _find("person", gql, max_results=1),
        await _find_anything("Jane", max_results=1),
    ):
        assert "I0099" in text and text.startswith("Found 1 ")
        assert text.endswith(NOTICE)


async def test_header_says_that_there_are_more(leak_db):  # noqa: F811
    text = await _find("person", "gender>=0", max_results=1)
    assert text.startswith("Found more than 1 people (showing 1):")


async def test_other_types_are_not_affected(leak_db):  # noqa: F811
    text = await _find("family", 'gramps_id="F0001"')
    assert text.startswith("Found 1 families") and NOTICE not in text


@pytest.mark.parametrize("args", [{"gramps_id": "I0002"}, {"handle": "h_pe_jane"}])
async def test_get_type_still_opens_a_living_person(leak_db, args):  # noqa: F811
    """A known ID can be looked up; get_type used to go through the search."""
    text = (await details.get_type_tool({"type": "person", **args}))[0].text
    assert "[Living]" in text and "I0002" in text


async def test_search_does_not_change_the_database(leak_db):  # noqa: F811
    await _find("person", "gender>=0")
    conn = sqlite3.connect(leak_db)
    row = conn.execute("SELECT json_data FROM person WHERE handle='h_pe_jane'")
    assert json.loads(row.fetchone()[0])["primary_name"]["first_name"] == "Jane"
    conn.close()


async def test_xml_backend_withholds_too(monkeypatch, gpkg_path):
    from gramps_mcp.direct_client import GrampsDirectClient
    from gramps_mcp.models.parameters.base_params import BaseGetMultipleParams

    monkeypatch.setenv("GRAMPS_PRIVACY_MODE", "true")
    client = GrampsDirectClient(gpkg_path)
    shown = privacy.PrivacyFilter(client, "t")
    people = list(client._db.all("person"))
    dead = [p["handle"] for p in people if not await shown.living(p)]
    assert len(dead) < len(people)
    found = await _visible_hits.visible_hits(
        client, ApiCalls.GET_PEOPLE, BaseGetMultipleParams(pagesize=1000), "t"
    )
    assert [p["handle"] for p in found.hits] == dead
    assert found.withheld


class _PagedWeb:
    """Gramps Web in which only some of the persons are deceased."""

    def __init__(self, count=250, dead=(), missing=()):
        self.count = count
        self.dead = set(dead)
        self.missing = set(missing)
        self.pages = []
        self.checks = 0

    async def make_api_call(self, api_call, params=None, tree_id="", **url_params):
        if api_call == ApiCalls.GET_LIVING:
            self.checks += 1
            return {"living": int(url_params["handle"]) not in self.dead}
        self.pages.append(params.page)
        start = (params.page - 1) * params.pagesize
        numbers = range(self.count)[start:start + params.pagesize]
        # Like the search endpoint, drop missing objects after paging
        return [{"handle": str(i)} for i in numbers if i not in self.missing]


@pytest.fixture
def web_search(monkeypatch):
    from gramps_mcp.models.parameters.base_params import BaseGetMultipleParams

    monkeypatch.setenv("GRAMPS_PRIVACY_MODE", "true")

    async def search(client, pagesize):
        params = BaseGetMultipleParams(pagesize=pagesize)
        return await _visible_hits.visible_hits(
            client, ApiCalls.GET_PEOPLE, params, "t"
        )

    return search


async def test_web_reads_further_pages_until_enough_are_visible(web_search):
    client = _PagedWeb(dead=range(240, 250))
    found = await web_search(client, 5)
    assert [p["handle"] for p in found.hits] == ["240", "241", "242", "243", "244"]
    assert client.pages == [1, 2, 3] and found.withheld


async def test_web_short_page_is_not_the_end(web_search):
    found = await web_search(_PagedWeb(dead=[249], missing=[7]), 5)
    assert [p["handle"] for p in found.hits] == ["249"]
    assert not found.cut_off


async def test_web_stops_checking_when_the_page_is_full(web_search):
    client = _PagedWeb(count=500, dead=[0])
    found = await web_search(client, 1)
    assert len(found.hits) == 1 and found.cut_off
    assert client.checks <= _visible_hits.WEB_PARALLEL_CHECKS


async def test_web_page_limit_follows_the_requested_number(web_search):
    found = await web_search(_PagedWeb(count=800, dead=range(800)), 1000)
    assert (len(found.hits), found.cut_off, found.withheld) == (800, False, False)


@pytest.mark.parametrize("count,cut_off", [(500, False), (501, True)])
async def test_web_search_that_is_cut_off_says_so(web_search, count, cut_off):
    found = await web_search(_PagedWeb(count=count), 5)
    assert found.hits == [] and found.cut_off is cut_off
    text = found.render("people")
    assert (_visible_hits.CUT_OFF_NOTICE in text) is cut_off

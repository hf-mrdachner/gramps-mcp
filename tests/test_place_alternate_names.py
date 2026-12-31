"""
Tests for reading the alternate names of a place.

Writing alt_names replaces the list, so the names have to be visible before.
"""

import xml.etree.ElementTree as ET

import pytest
from conftest_sqlite import _make_in_memory_db

from gramps_mcp._gramps_parsers_ext import _parse_place
from gramps_mcp._gramps_sqlite import GrampsSqliteDB
from gramps_mcp.handlers.place_handler import alternate_names_line, format_place
from gramps_mcp.sqlite_client import GrampsSqliteClient
from gramps_mcp.tools.search_details import get_place_tool


def _parse(content: str) -> dict:
    """Parse a place with the namespace that Gramps writes."""
    return _parse_place(
        ET.fromstring(
            '<placeobj xmlns="http://gramps-project.org/xml/1.7.2/" handle="h1" '
            f'id="P1" change="0" type="Town">{content}</placeobj>'
        )
    )


def test_xml_reads_all_names():
    """The first name is the place's own, all others are alternate names."""
    place = _parse(
        "<ptitle>A, County</ptitle>"
        '<pname value="A" lang="de"/><pname value="B"/>'
        '<pname value="C" lang="pl"><dateval val="1920" type="after"/></pname>'
        '<pname value="D"><datestr val="long ago"/></pname>'
    )
    assert (place["name"]["value"], place["name"]["lang"]) == ("A", "de")
    assert place["alt_names"][0] == {"value": "B", "lang": "", "date": {}}
    assert place["alt_names"][1]["date"]["dateval"] == [0, 0, 1920, False]
    expected = "Alternate names: B; C (pl, after 1920); D (long ago)"
    assert alternate_names_line(place) == expected


def test_xml_without_names():
    """The title replaces a missing name, and there are no alternate names."""
    place = _parse("<ptitle>A</ptitle>")
    assert place["name"]["value"] == "A"
    assert place["alt_names"] == []


@pytest.mark.parametrize(
    "names,expected",
    [
        (None, ""),
        ([], ""),
        ([None, {"value": ""}], ""),
        (["B", {"value": "C", "lang": None, "date": None}], "Alternate names: B; C"),
        # The form in which Gramps Web returns a date
        (
            [{"value": "B", "date": {"modifier": 6, "text": "once"}}],
            "Alternate names: B (once)",
        ),
        # Another calendar would be lost if the date were typed again without it
        (
            [{"value": "B", "date": {"dateval": [0, 0, 1700, False], "calendar": 1}}],
            "Alternate names: B (1700 [Julian])",
        ),
        (
            [{"value": "B", "date": {"dateval": [0, 0, 1700, False], "calendar": -1}}],
            "Alternate names: B (1700 [unknown calendar])",
        ),
    ],
)
def test_line(names, expected):
    """All forms that a backend returns are shown."""
    assert alternate_names_line({"alt_names": names}) == expected


@pytest.mark.parametrize(
    "date,shown",
    [
        ({"dateval": [0, 0, None, False]}, ""),
        ({"dateval": [None, None, 1900, None]}, " (1900)"),
        ({"dateval": [0, 0, "x", False]}, ""),
        ({"dateval": 7}, ""),
        ({"dateval": [0, 0, 1900], "modifier": [], "quality": None}, " (1900)"),
        ({"dateval": [0, 0, 1900], "calendar": None, "text": 5}, " (1900)"),
        ({"dateval": [0, 0, 1900, 0, 0, 0, None, 0], "modifier": 5}, " (from 1900)"),
        ("x", ""),
    ],
)
def test_damaged_dates(date, shown):
    """A date that cannot be read does not hide the name or the place."""
    names = [{"value": "B", "date": date}]
    assert alternate_names_line({"alt_names": names}) == f"Alternate names: B{shown}"


async def test_tools_show_the_names():
    """get_place and the search show them, so they can be repeated on a write."""
    db = GrampsSqliteDB(conn=_make_in_memory_db(), db_path=":memory:", read_only=False)
    client = object.__new__(GrampsSqliteClient)
    client._db, client._db_path, client._report_cache = db, ":memory:", {}
    date = {"dateval": [0, 0, 1900, False], "modifier": 1}
    names = [{"value": "Old", "lang": "de", "date": date}, "Older"]
    db.put("place", {"handle": "h_pl_berlin", "alt_names": names})

    line = "Alternate names: Old (de, before 1900); Older"
    text = (await get_place_tool.__wrapped__(client, {"gramps_id": "P0001"}))[0].text
    assert f"* {line}\n" in text
    assert f"\n{line}\n" in await format_place(client, "default", "h_pl_berlin")
    inline = await format_place(client, "default", "h_pl_berlin", inline=True)
    assert "Old" not in inline

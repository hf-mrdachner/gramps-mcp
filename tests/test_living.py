"""
Tests for the living rule in _living.py (issue #59, part 2).

All data is generated in the tests; nothing needs a database.
"""

import pytest

from gramps_mcp._living import _latest_year


@pytest.mark.parametrize("key", ["text", "string"])
@pytest.mark.parametrize(
    "text,year",
    [
        ("12 Dez 1850", 1850), ("ca. 1850", 1850), ("03.04.1850", 1850),
        # The later year counts, because it keeps more persons protected
        ("1850, laut Quelle 1931", 1931),
        ("nach 1850", 1900), ("after 1850", 1900), ("ab 1850", 1900),
        ("seit 1850", 1900), ("from 1850", 1900), ("Nach 1850", 1900),
        ("1850er", 1859), ("1850s", 1859),
        ("unbekannt", None), ("18500", None), ("", None),
    ],
)
def test_year_from_free_text(key, text, year):
    """SQLite keeps free-text dates under "text", the XML parser under "string"."""
    date = {"modifier": 6, "dateval": [0, 0, 0, False], key: text}
    assert _latest_year(date) == year


def test_structured_year_wins_over_text():
    assert _latest_year({"dateval": [1, 1, 1850, False], "text": "1931"}) == 1850


def test_structured_year_in_unknown_calendar_is_not_read_from_text():
    date = {"calendar": 99, "dateval": [1, 1, 1400, False], "text": "1400"}
    assert _latest_year(date) is None

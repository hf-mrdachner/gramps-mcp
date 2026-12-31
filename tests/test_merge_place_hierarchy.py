"""
Tests for merge_places with places that enclose the winner or the loser.
"""

# ruff: noqa: F811 - pytest passes the imported fixtures as arguments
import random

import pytest

from gramps_mcp.tools.search_details import merge_places_tool

from .test_merge_event_records import _load, conn, db_path  # noqa: F401 - fixtures
from .test_merge_place_records import _add_place, _merge, _ref, _refused


class TestHierarchy:
    """The enclosing places of the loser are not taken over, and no cycles."""

    async def test_enclosing_places_are_listed(self, conn):
        """The output names the places that enclose only the loser."""
        _add_place(conn, 1, placeref_list=[_ref("p3")])
        _add_place(conn, 2, placeref_list=[_ref("p3"), _ref("p4", 1900), _ref("p9")])
        _add_place(conn, 3)
        _add_place(conn, 4)
        text = await _merge(conn)
        assert _load(conn, "place", "p1")["placeref_list"] == [_ref("p3")]
        assert "Loser hatte 2 übergeordnete(n) Ort(e)" in text
        assert "wird NICHT übernommen" in text
        assert ": Town 4 (P4) 1900, ? (p9)" in text

    @pytest.mark.parametrize("between", [False, True])
    async def test_loser_in_the_winner(self, conn, between):
        """The loser disappears, and the places in it lie in the winner."""
        _add_place(conn, 1)
        _add_place(conn, 2, placeref_list=[_ref("p4" if between else "p1")])
        _add_place(conn, 3, placeref_list=[_ref("p2")])
        _add_place(conn, 4, placeref_list=[_ref("p1")])
        text = await _merge(conn)
        assert _load(conn, "place", "p1")["placeref_list"] == []
        for number in (3, 4):
            assert _load(conn, "place", f"p{number}")["placeref_list"] == [_ref("p1")]
        assert ("Loser lag im Winner" in text) == (not between)
        assert ("wird NICHT übernommen" in text) == between

    @pytest.mark.parametrize("between", [False, True])
    async def test_winner_in_the_loser(self, conn, between):
        """The winner would enclose itself, so the way out is explained."""
        _add_place(conn, 2)
        _add_place(conn, 3, placeref_list=[_ref("p2")])
        _add_place(
            conn, 1, placeref_list=[_ref("p8"), _ref("p3" if between else "p2", 1900)]
        )
        way = "Town 1 (P1) in Town 3 (P3) in Town 2 (P2)"
        text = await _refused(conn, way if between else "Town 1 (P1) in Town 2 (P2)")
        assert "swapping winner_id and loser_id" in text
        swapped = {"winner_id": "P2", "loser_id": "P1", "dry_run": False}
        text = (await merge_places_tool(swapped))[0].text
        assert "Fertig. P1 gelöscht." in text

    async def test_each_in_the_other(self, conn):
        """Swapping does not help here, so it is not suggested."""
        _add_place(conn, 1, placeref_list=[_ref("p2")])
        _add_place(conn, 2, placeref_list=[_ref("p1")])
        assert "swapping" not in await _refused(conn, "would enclose itself")

    async def test_existing_cycles_elsewhere(self, conn):
        """A cycle without the loser does not hang; one of the loser is gone."""
        _add_place(conn, 1, placeref_list=[_ref("p3")])
        _add_place(conn, 3, placeref_list=[_ref("p1")])
        _add_place(conn, 2, placeref_list=[_ref("p2"), _ref("p4")])
        _add_place(conn, 4, placeref_list=[_ref("p2")])
        await _merge(conn)
        assert _load(conn, "place", "p4")["placeref_list"] == [_ref("p1")]

    async def test_damaged_enclosing_place(self, conn):
        """Without its data nobody knows whether the winner lies in the loser."""
        _add_place(conn, 1, placeref_list=[_ref("p3")])
        _add_place(conn, 2)
        _add_place(conn, 3)
        conn.execute("UPDATE place SET json_data='{' WHERE handle='p3'")
        conn.commit()
        await _refused(conn, "Nothing was changed: the data of place P3 is damaged")


@pytest.mark.parametrize("seed", range(40))
async def test_random_hierarchies(conn, seed):
    """A merge never creates a cycle, and is refused only if it would."""
    rng = random.Random(seed)
    numbers = list(range(1, 8))
    rng.shuffle(numbers)
    links = {
        number: rng.sample(numbers[i + 1 :], min(rng.randint(0, 2), 6 - i))
        for i, number in enumerate(numbers)
    }
    for number, parents in links.items():
        _add_place(conn, number, placeref_list=[_ref(f"p{p}") for p in parents])

    def reachable(start):
        found, todo = set(), [start]
        while todo:
            place = _load(conn, "place", todo.pop())
            new = {ref["ref"] for ref in place["placeref_list"]} - found
            found |= new
            todo += new
        return found

    if "p2" in reachable("p1"):
        await _refused(conn, "would enclose itself")
        return
    await _merge(conn)
    for number in numbers:
        if number != 2:
            assert f"p{number}" not in reachable(f"p{number}")

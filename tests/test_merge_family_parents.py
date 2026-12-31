"""
Tests for merge_families: what happens to the fathers and mothers.

A parent takes an empty place or is reported as dropped, together with the
children this affects, because the merge cannot be undone.
"""

import pytest

from gramps_mcp.tools.search_details import merge_families_tool

from .test_merge_event_records import _load, conn, db_path  # noqa: F401 - fixtures
from .test_merge_family_records import (
    ADOPTED,
    IDS,
    _add_family,
    _add_person,
    _child_type,
    _merge,
)
from .test_merge_tools import _cref


class TestParents:
    """A parent is taken over or reported, and links agree on both sides."""

    async def test_empty_place_is_filled(self, conn):
        """The mother only the loser has is kept."""
        _add_family(conn, 1, father_handle="a", mother_handle="")
        _add_family(conn, 2, father_handle="a", mother_handle="b")
        _add_person(conn, "a", families=["f1", "f2"])
        _add_person(conn, "b", families=["f2"])
        text = await _merge(conn)
        family = _load(conn, "family", "f1")
        assert (family["father_handle"], family["mother_handle"]) == ("a", "b")
        assert _load(conn, "person", "b")["family_list"] == ["f1"]
        assert "mother taken over: Hans B (B)" in text

    async def test_different_parent_is_reported(self, conn):
        """The winner keeps its father; the other one is named and unlinked."""
        _add_family(conn, 1, father_handle="a", mother_handle="b")
        _add_family(conn, 2, father_handle="x", mother_handle="b")
        _add_person(conn, "a", families=["f1"])
        _add_person(conn, "b", families=["f1", "f2"])
        _add_person(conn, "x", families=["f2", "f1", "f3"])
        text = await _merge(conn)
        assert _load(conn, "family", "f1")["father_handle"] == "a"
        assert _load(conn, "person", "x")["family_list"] == ["f3"]
        assert "Different father: kept Hans A (A), dropped Hans X (X)" in text

    @pytest.mark.parametrize("winner_mother", ["b", None])
    async def test_swapped_parents(self, conn, winner_mother):
        """The same couple is no conflict, and frel/mrel follow their parent."""
        _add_family(conn, 1, father_handle="a", mother_handle=winner_mother)
        child = {**_cref("c"), "frel": _child_type(ADOPTED)}
        _add_family(
            conn, 2, father_handle="b", mother_handle="a", child_ref_list=[child]
        )
        text = await _merge(conn)
        family = _load(conn, "family", "f1")
        assert (family["father_handle"], family["mother_handle"]) == ("a", "b")
        kept = family["child_ref_list"][0]
        assert (kept["frel"], kept["mrel"]) == (_child_type(1), _child_type(ADOPTED))
        assert "Different" not in text

    @pytest.mark.parametrize("dry_run", [True, False])
    async def test_parent_and_child_of_one_family(self, conn, dry_run):
        """Families of two generations are refused."""
        _add_family(conn, 1, father_handle="a", child_ref_list=[_cref("c")])
        _add_family(conn, 2, mother_handle="c")
        _add_person(conn, "c", families=["f2"], parents=["f1"])
        before = list(conn.iterdump())
        text = (await merge_families_tool({**IDS, "dry_run": dry_run}))[0].text
        assert text.startswith("Error: Nothing was changed")
        assert "Hans C (C)" in text and "parent and child" in text
        assert list(conn.iterdump()) == before

    @pytest.mark.parametrize("dry_run", [True, False])
    @pytest.mark.parametrize("winner,loser", [(1, 2), (2, 1)])
    async def test_two_generations(self, conn, winner, loser, dry_run):
        """They are refused in both directions, also if the parent is dropped."""
        first = {"father_handle": "a", "mother_handle": "b"}
        second = {"father_handle": "x", "mother_handle": "y"}
        _add_family(conn, 1, **first, child_ref_list=[_cref("x")])
        _add_family(conn, 2, **second, child_ref_list=[_cref("z")])
        _add_person(conn, "x", families=["f2"], parents=["f1"])
        before = list(conn.iterdump())
        ids = {"winner_id": f"F{winner}", "loser_id": f"F{loser}"}
        text = (await merge_families_tool({**ids, "dry_run": dry_run}))[0].text
        assert text.startswith("Error: Nothing was changed: Hans X (X)")
        assert list(conn.iterdump()) == before

    @pytest.mark.parametrize("number", [1, 2])
    async def test_earlier_error_does_not_block(self, conn, number):
        """Somebody who already was parent and child of one family may stay so."""
        broken = {"father_handle": "a", "child_ref_list": [_cref("a")]}
        _add_family(conn, number, **broken)
        _add_family(conn, 3 - number, father_handle="b")
        await _merge(conn)

    async def test_children_who_lose_a_parent(self, conn):
        """Every child of the loser is named, with the old and new parent."""
        children = [_cref("c"), _cref("d"), _cref("c")]
        _add_family(conn, 1, father_handle="a", child_ref_list=[_cref("e")])
        _add_family(conn, 2, father_handle="x", child_ref_list=children)
        for handle in "acdex":
            _add_person(conn, handle)
        lines = (await _merge(conn)).splitlines()
        index = lines.index("Different father: kept Hans A (A), dropped Hans X (X)")
        assert lines[index + 1 : index + 3] == [
            "  Children who lose Hans X (X) and get Hans A (A) instead: "
            "Hans C (C), Hans D (D)",
            "  If both are the same person, merge them with merge_persons before "
            "merging the families.",
        ]

    @pytest.mark.parametrize(
        "loser,role,kept",
        [(("x", "a"), "mother", "B"), (("b", "x"), "father", "A")],
    )
    async def test_dropped_partner_of_a_swapped_parent(self, conn, loser, role, kept):
        """The other parent stays instead, not the one both families share."""
        _add_family(conn, 1, father_handle="a", mother_handle="b")
        _add_family(conn, 2, father_handle=loser[0], mother_handle=loser[1])
        for handle in "abx":
            _add_person(conn, handle)
        text = await _merge(conn)
        line = f"Different {role}: kept Hans {kept} ({kept}), dropped Hans X (X)"
        assert line in text
        assert text.count("Different") == 1
        assert "Children who lose" not in text

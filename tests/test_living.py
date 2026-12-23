"""
Tests for the living rule in _living.py (issue #59, part 2).

All data is generated in the tests; nothing needs a database.
"""

import pytest

from gramps_mcp._living import Evidence, _latest_year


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


# ---------------------------------------------------------------------------
# Evidence: limits for 2026 are 1906 (own events) and 1886 (relatives)
# ---------------------------------------------------------------------------

BIRTH, DEATH, OCCUPATION, MARRIAGE = 12, 13, 37, 1
PRIMARY, WITNESS, FAMILY = 1, 7, 8


def _cleared(persons, families=(), frel=1, mrel=1):
    """
    Return the persons cleared by evidence in 2026.

    Args:
        persons (dict): {handle: [(event type, role, year), ...]}.
        families (Iterable): (father, mother, [children], [event years]).
        frel (int): Relation of all children to their father.
        mrel (int): Relation of all children to their mother.
    """
    evidence = Evidence()

    def add_event(handle, event_type, year):
        evidence.add("event", {
            "handle": handle, "type": {"value": event_type, "string": ""},
            "date": {"dateval": [0, 0, year, False]},
        })

    def refs(owner, events):
        result = []
        for i, (event_type, role, year) in enumerate(events):
            add_event(f"{owner}_{i}", event_type, year)
            result.append({"ref": f"{owner}_{i}", "role": {"value": role}})
        return result

    for handle, events in persons.items():
        evidence.add("person", {
            "handle": handle, "event_ref_list": refs(handle, events),
        })
    for i, (father, mother, children, years) in enumerate(families):
        evidence.add("family", {
            "handle": f"f{i}", "father_handle": father, "mother_handle": mother,
            "child_ref_list": [
                {"ref": c, "frel": {"value": frel}, "mrel": {"value": mrel}}
                for c in children
            ],
            "event_ref_list": refs(f"f{i}", [(MARRIAGE, FAMILY, y) for y in years]),
        })
    return evidence.cleared(2026)


@pytest.mark.parametrize("year,cleared", [(1906, {"p"}), (1907, set())])
def test_own_event_uses_the_120_year_limit(year, cleared):
    assert _cleared({"p": [(OCCUPATION, PRIMARY, year)]}) == cleared


def test_marriage_counts_for_both_partners():
    assert _cleared({"m": [], "w": []}, [("m", "w", [], [1906])]) == {"m", "w"}


def test_event_as_witness_is_no_evidence():
    assert _cleared({"p": [(OCCUPATION, WITNESS, 1800)]}) == set()


@pytest.mark.parametrize("year,cleared", [(1898, {"p"}), (1899, set())])
def test_child_uses_the_140_year_limit(year, cleared):
    persons = {"p": [], "c": [(BIRTH, PRIMARY, year)]}
    assert _cleared(persons, [("p", None, ["c"], [])]) == cleared


@pytest.mark.parametrize("year,cleared", [(1910, {"g"}), (1911, set())])
def test_evidence_reaches_grandparents(year, cleared):
    persons = {"g": [], "p": [], "c": [(BIRTH, PRIMARY, year)]}
    families = [("g", None, ["p"], []), ("p", None, ["c"], [])]
    assert _cleared(persons, families) == cleared


@pytest.mark.parametrize(
    "event,as_father,year,cleared",
    [
        (BIRTH, False, 1826, True), (BIRTH, False, 1827, False),
        (BIRTH, True, 1796, True), (BIRTH, True, 1797, False),
        (DEATH, False, 1886, True), (DEATH, False, 1887, False),
        (DEATH, True, 1885, True), (DEATH, True, 1886, False),
    ],
)
def test_child_of_a_dated_parent(event, as_father, year, cleared):
    persons = {"p": [(event, PRIMARY, year)], "c": []}
    family = ("p", None, ["c"], []) if as_father else (None, "p", ["c"], [])
    assert ("c" in _cleared(persons, [family])) is cleared


def test_in_law_is_reached_through_the_shared_child():
    persons = {"f": [(BIRTH, PRIMARY, 1700)], "m": [], "c": []}
    assert _cleared(persons, [("f", "m", ["c"], [])]) == {"m", "c"}


@pytest.mark.parametrize("relation", [1, 2])
def test_recent_ancestor_protects(relation):
    """Also through adoption: a link that protects needs no proof."""
    persons = {
        "f": [(BIRTH, PRIMARY, 1950)], "c": [(OCCUPATION, PRIMARY, 1800)],
        "g": [(OCCUPATION, PRIMARY, 1800)],
    }
    families = [("f", None, ["c"], []), ("c", None, ["g"], [])]
    assert _cleared(persons, families, frel=relation, mrel=relation) == set()


def test_recent_ancestor_protects_inside_a_family_loop():
    persons = {
        "a": [(BIRTH, PRIMARY, 1950)], "b": [(OCCUPATION, PRIMARY, 1800)],
    }
    families = [("a", None, ["b"], []), ("b", None, ["a"], [])]
    assert _cleared(persons, families) == set()


def test_adopted_child_is_no_evidence():
    persons = {"p": [], "c": [(BIRTH, PRIMARY, 1700)]}
    families = [("p", None, ["c"], [])]
    assert _cleared(persons, families, frel=2) == set()
    assert _cleared(persons, families, mrel=2) == {"p"}


def test_recorded_birth_is_not_overridden():
    persons = {"p": [(BIRTH, PRIMARY, 1950)], "c": [(BIRTH, PRIMARY, 1700)]}
    assert _cleared(persons, [("p", None, ["c"], [])]) == set()


def test_family_loop_gives_no_evidence():
    persons = {"a": [], "b": [(OCCUPATION, PRIMARY, 1890)]}
    families = [("a", None, ["b"], []), ("b", None, ["a"], [])]
    assert _cleared(persons, families) == {"b"}


def test_relatives_outside_a_family_loop_still_count():
    persons = {"a": [], "b": [], "c": [(BIRTH, PRIMARY, 1700)]}
    families = [("a", None, ["b"], []), ("b", None, ["a", "c"], [])]
    assert _cleared(persons, families) == {"b"}


def test_person_without_events_stays_living():
    assert _cleared({"p": []}) == set()


def test_empty_tree_and_dangling_links():
    assert _cleared({}) == set()
    assert _cleared({}, [(None, None, ["gone"], [1800]), ("x", "y", ["z"], [])]) == set()


def test_attending_a_death_is_not_the_own_death():
    """With the role Family it is somebody else's death; the mother lived on."""
    persons = {"m": [(DEATH, FAMILY, 1880)], "c": []}
    assert _cleared(persons, [(None, "m", ["c"], [])]) == {"m"}

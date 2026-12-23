"""
Tests for the living rule in _living.py (issue #59, part 2).

All data is generated in the tests; nothing needs a database.
"""

import pytest

from gramps_mcp._living import Evidence, _extract_birth_year, _latest_year


@pytest.mark.parametrize("key", ["text", "string"])
@pytest.mark.parametrize(
    "text,year",
    [
        ("12 Dez 1850", 1850), ("ca. 1850", 1850), ("03.04.1850", 1850),
        ("März 1850", 1850), ("1. Mär 1850", 1850), ("March 12, 1850", 1850),
        ("1850-03-12", 1850), ("vor 1850", 1850), ("Sept. 1850", 1850),
        # The later year counts, because it keeps more persons protected
        ("1850-1931", 1931), ("zwischen 1850 und 1931", 1931),
        ("1850 / 1931", 1931),
        ("nach 1850", 1900), ("after 1850", 1900), ("ab 1850", 1900),
        ("seit 1850", 1900), ("from 1850", 1900), ("Nach 1850", 1900),
        ("1850er", 1859), ("1850s", 1859), ("1850's", 1859),
        ("in den 1850er Jahren", 1859), ("nach 1850er", 1909),
        # May mean the whole century, not only its first decade
        ("1800s", 1899), ("1800er", 1899), ("in den 1900er Jahren", 1999),
        ("Ma\u0308rz 1850", 1850),  # umlaut as two characters
        ("unbekannt", None), ("18500", None), ("", None),
    ],
)
def test_year_from_free_text(key, text, year):
    """SQLite keeps free-text dates under "text", the XML parser under "string"."""
    date = {"modifier": 6, "dateval": [0, 0, 0, False], key: text}
    assert _latest_year(date) == year


@pytest.mark.parametrize(
    "text",
    [
        "12.3.52 (Nr. 1234)", "1850, laut Quelle 1931", "1900-30", "1900/30",
        "zwischen 1900 und 30", "1370 AH", "1370", "nicht vor 1890",
        "not before 1890", "frühestens 1890", "1890 oder später", "1890+", ">1890",
        "nach1890", "1890?", "Nr. 1890", "1890 12",
        "between 1850", "zwischen 1890", "1890-19-30", "1890-12-32", "1890-00-10",
    ],
)
def test_free_text_that_is_not_clearly_a_date_is_no_evidence(text):
    """Reason: a wrong early year would expose somebody who may be living."""
    assert _latest_year({"text": text}) is None


@pytest.mark.parametrize("calendar", [2, 3, 4, 5, 99, -1])
def test_free_text_in_another_calendar_is_no_evidence(calendar):
    assert _latest_year({"calendar": calendar, "text": "1850"}) is None


@pytest.mark.parametrize("years", [(0, 1950), (1950, 0), (1850, 1950)])
def test_latest_of_several_recorded_births_counts(years):
    """An undated or older second birth event must not hide the recent one."""
    persons = {
        "p": [(BIRTH, PRIMARY, year) for year in years],
        "c": [(BIRTH, PRIMARY, 1880)],
    }
    assert _cleared(persons, [("p", None, ["c"], [])]) == set()


def test_recorded_birth_replaces_the_own_events_as_evidence():
    """An occupation wrongly dated 1800 says nothing about the parent."""
    persons = {"p": [], "c": [(BIRTH, PRIMARY, 1950), (OCCUPATION, PRIMARY, 1800)]}
    assert _cleared(persons, [("p", None, ["c"], [])]) == set()


def test_recorded_birth_stops_evidence_from_below():
    persons = {
        "g": [], "p": [(BIRTH, PRIMARY, 1950)], "c": [(BIRTH, PRIMARY, 1700)],
    }
    families = [("g", None, ["p"], []), ("p", None, ["c"], [])]
    assert _cleared(persons, families) == set()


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


def test_latest_recorded_birth_decides_the_living_status():
    events = {
        "a": {"type": "Birth", "date": {"dateval": [0, 0, 1850, False]}},
        "b": {"type": "Birth", "date": {"dateval": [0, 0, 1950, False]}},
    }
    person = {"event_ref_list": [{"ref": h, "role": "Primary"} for h in events]}
    assert _extract_birth_year(person, events.get) == 1950


def test_recorded_birth_stops_evidence_from_above():
    """Born 1905 is older than 120 years, but the child may still be living."""
    persons = {
        "g": [(BIRTH, PRIMARY, 1700)], "p": [(BIRTH, PRIMARY, 1905)], "c": [],
    }
    families = [("g", None, ["p"], []), ("p", None, ["c"], [])]
    assert _cleared(persons, families) == set()


def _birth_person(*dates):
    """Return a person with one own birth event per date, and an event lookup."""
    events = {f"e{i}": {"type": "Birth", "date": d} for i, d in enumerate(dates)}
    refs = [{"ref": handle, "role": "Primary"} for handle in events]
    return {"handle": "p", "event_ref_list": refs}, events


OLD_BIRTH = {"dateval": [0, 0, 1850, False]}


@pytest.mark.parametrize("key", ["text", "string"])
@pytest.mark.parametrize("text", ["1950?", "15.3.1950 (Urkunde)", "1850, Quelle 1950"])
@pytest.mark.parametrize("old_first", [True, False])
def test_recent_year_in_unclear_birth_text_protects(key, text, old_first):
    """Unclear texts must not clear anybody, but they may protect."""
    dates = [OLD_BIRTH, {key: text}] if old_first else [{key: text}, OLD_BIRTH]
    person, events = _birth_person(*dates)
    assert _extract_birth_year(person, events.get) == 1950


def test_old_year_in_unclear_birth_text_is_not_used():
    person, events = _birth_person({"text": "12.3.52 (Nr. 1834)"})
    assert _extract_birth_year(person, events.get) is None


def test_unclear_recent_birth_text_protects_from_relatives():
    """The person against a wrong child, and the descendants as well."""
    evidence = Evidence()
    person, events = _birth_person({"text": "1950 (Urkunde)"})
    evidence.add("person", person)
    for handle, event in events.items():
        evidence.add("event", {"handle": handle, **event})
    for handle, event_type in (("c", "Birth"), ("d", "Occupation")):
        evidence.add("event", {"handle": f"{handle}0", "type": event_type,
                               "date": {"dateval": [0, 0, 1800, False]}})
        evidence.add("person", {"handle": handle, "event_ref_list": [
            {"ref": f"{handle}0", "role": "Primary"}]})
    evidence.add("family", {"handle": "f", "father_handle": "p", "child_ref_list": [
        {"ref": "c"}, {"ref": "d"}]})
    assert evidence.cleared(2026) == set()


def test_mother_born_in_a_vague_century_clears_no_child():
    evidence = Evidence()
    evidence.add("event", {"handle": "e", "type": "Birth", "date": {"text": "1800s"}})
    evidence.add("person", {"handle": "m", "event_ref_list": [
        {"ref": "e", "role": "Primary"}]})
    evidence.add("person", {"handle": "c"})
    evidence.add("family", {"handle": "f", "mother_handle": "m", "child_ref_list": [
        {"ref": "c"}]})
    assert evidence.cleared(2026) == set()

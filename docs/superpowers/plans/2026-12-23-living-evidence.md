# Living Status from Family Evidence - Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Privacy mode stops hiding clearly historical persons by using their events and relatives as evidence.

**Architecture:** A new pure module `_living.py` holds the rule and computes, once per tree, the handles cleared by evidence. `_OwnerIndex` stores that set; `LocalPrivacy.person_living` combines it with the existing per-person check. The ancestor/descendant reports go through `LocalPrivacy` too.

**Tech Stack:** Python stdlib, pytest, uv.

**Spec:** `docs/superpowers/specs/2026-12-23-living-evidence-design.md`

## Global Constraints

- Limits: 120 years; 140 when relatives are involved. "At least N years ago" means `year <= current year - N`.
- Gaps: child minus 12; mother birth + 60 or death + 0; father birth + 90 or death + 1.
- A recorded birth year always decides; relatives never override it.
- Gramps Web backend behaviour stays unchanged.
- New files stay under 500 lines; Google-style docstrings; no emojis; `# Reason:` for non-obvious logic.
- Tests use generated data only, never the real tree. No mocks.
- Commit with `uv run git commit`, ending with the `Co-Authored-By` line given for the session.

## Review Focus

- XML free-text dates are stored under `string`, not `text`: they must be read too (Task 1).
- A free-text date with two years ("1850, laut Quelle 1931"): the later one counts (Task 1).
- Person not in the index (just deleted, or unreadable): must stay living, not raise (Task 3).
- XML backend: `is_living` creates a new `LocalPrivacy` per call, so the index must be kept on the database object or every search hit re-reads the tree (Task 3).
- Empty tree, and families without parents or with dangling handles: no crash (Task 2).

---

### Task 1: Move the rule to `_living.py` and read free-text years

**Files:**
- Create: `src/gramps_mcp/_living.py`, `tests/test_living.py`
- Modify: `src/gramps_mcp/_privacy_local.py`

**Interfaces:**
- Produces, moved unchanged from `_privacy_local.py`: `_PRINCIPAL_ROLES`, `_OTHER_ROLES`, `_OWN_ROLES`, `_CHILD_ROLES`, `_BIRTH_TYPES`, `_DEATH_TYPES`, `_type_value`, `_role`, `_is_birth`, `_own_events`, `_is_deceased`, `_TO_GREGORIAN`, `_OPEN_ENDED`, `_OPEN_ENDED_YEARS`, `_extract_birth_year`, `_is_living_local`.
- Produces, extended: `_latest_year(date: dict) -> Optional[int]`; new constant `MAX_AGE = 120`.
- `_privacy_local.py` imports what it uses and keeps re-exporting the names imported by `privacy.py` and the tests.

- [ ] **Step 1: Write the failing test** in `tests/test_living.py`

```python
@pytest.mark.parametrize("key", ["text", "string"])
@pytest.mark.parametrize(
    "text,year",
    [
        ("12 Dez 1850", 1850), ("ca. 1850", 1850), ("03.04.1850", 1850),
        ("1850, laut Quelle 1931", 1931),
        ("nach 1850", 1900), ("after 1850", 1900), ("ab 1850", 1900),
        ("seit 1850", 1900), ("from 1850", 1900),
        ("1850er", 1859), ("1850s", 1859),
        ("unbekannt", None), ("18500", None), ("", None),
    ],
)
def test_year_from_free_text(key, text, year):
    assert _latest_year({"modifier": 6, "dateval": [0, 0, 0, False], key: text}) == year


def test_structured_year_wins_over_text():
    assert _latest_year({"dateval": [1, 1, 1850, False], "text": "1931"}) == 1850
```

- [ ] **Step 2: Run** `uv run pytest tests/test_living.py -q`. Expected: import error for `gramps_mcp._living`.
- [ ] **Step 3: Move the names, then extend `_latest_year`.** Only without a usable structured year, search the text for standalone years 1000-2099, optionally followed by `s` or `er` (+9), and take the highest. Add `_OPEN_ENDED_YEARS` if the text contains one of the open-ended words as a whole word, ignoring case. An unknown calendar with a structured year still returns `None`.
- [ ] **Step 4: Run** `uv run pytest tests/test_living.py tests/test_privacy.py tests/test_privacy_leaks.py -q`. Expected: all pass.
- [ ] **Step 5: Commit** `refactor: move the living rule to its own module and read free-text years`

### Task 2: Compute who is cleared by evidence

**Files:**
- Modify: `src/gramps_mcp/_living.py`, `tests/test_living.py`

**Interfaces:**
- Produces: `class Evidence` with `add(self, table: str, obj: dict) -> None` (tables `person`, `family`, `event`, any order; keeps only the needed fields) and `cleared(self, today_year: Optional[int] = None) -> Set[str]`: handles of persons without a recorded birth year who are deceased by steps 3-5 of the spec.

- [ ] **Step 1: Write the failing tests.** Helper `_cleared(persons, families=())` builds an `Evidence` and calls `cleared(2026)`. Persons are given as `{handle: [(event_type, role, year), ...]}`; families as `(father, mother, [children], [event years])`, with optional `frel`/`mrel`. Cut-offs for 2026 are 1906 and 1886.

| Test | Data | Cleared |
|---|---|---|
| `test_own_event_uses_the_120_year_limit` | Occupation 1906 / 1907 | yes / no |
| `test_marriage_counts_for_both_partners` | family event 1906 | both |
| `test_event_as_witness_is_no_evidence` | role 7 (Witness), 1800 | no |
| `test_child_uses_the_140_year_limit` | child born 1898 / 1899 | yes / no |
| `test_evidence_reaches_grandparents` | grandchild born 1898 | grandparent yes |
| `test_mother_birth` | mother born 1826 / 1827 | child yes / no |
| `test_father_birth` | father born 1796 / 1797 | child yes / no |
| `test_mother_death` | mother died 1886 / 1887, no birth | child yes / no |
| `test_father_death` | father died 1885 / 1886, no birth | child yes / no |
| `test_in_law_is_reached_through_the_shared_child` | father born 1700, mother and child without data | mother and child yes |
| `test_recent_ancestor_protects` | father born 1950, child with event 1800 | child no |
| `test_recent_ancestor_protects_through_adoption` | as above, `frel` and `mrel` 2 | child no |
| `test_adopted_child_is_no_evidence` | adopted child born 1700 | parent no |
| `test_recorded_birth_is_not_listed` | own birth 1950, child born 1700 | parent no |
| `test_family_loop_gives_no_evidence` | A parent of B, B parent of A, B with event 1890 | A no; returns |
| `test_no_evidence` | person without events | no |
| `test_empty_and_dangling` | nothing; family with `None` parents and unknown child handle | empty set |

- [ ] **Step 2: Run** `uv run pytest tests/test_living.py -q`. Expected: import error for `Evidence`.
- [ ] **Step 3: Implement `Evidence`.** Own events are those with a role in `_PRINCIPAL_ROLES`; recorded birth comes from `_extract_birth_year`; death year is the earliest dated event in `_DEATH_TYPES` with an own role. Relation values are read with `_type_value`; 1, `"Birth"` or missing count as Birth. Algorithm:
  1. `fixed` = recorded birth years; `bound` = fixed, else the earliest own or own-family event year. Cleared by own evidence: not fixed and `bound <= today - 120`.
  2. Protected: everybody below a person whose `fixed` year is `> today - 120`, over all parent links, with a visited set.
  3. Birth links only: repeatedly remove persons without remaining children or without remaining parents. Links between persons left over are part of a loop (or lie between two loops) and are dropped. Sort the rest children-first.
  4. One pass up (child - 12), one down (parent estimates), one up. Only ever lower `bound`, never touch `fixed`.
  5. Cleared by relatives: not fixed and `bound <= today - 140`.
  6. Return both cleared sets minus protected.
- [ ] **Step 4: Run** `uv run pytest tests/test_living.py -q`. Expected: all pass.
- [ ] **Step 5: Commit** `feat: derive living status from events and relatives`

### Task 3: Use the result everywhere

**Files:**
- Modify: `src/gramps_mcp/_privacy_local.py` (`_OwnerIndex`, `LocalPrivacy`), `src/gramps_mcp/_gramps_db.py` (`_is_hidden`, `_person_summary`, `traverse_*`), `src/gramps_mcp/_gramps_sqlite.py` (`GrampsSqliteDB`), `src/gramps_mcp/privacy.py` (instructions text), `README.md` (Privacy Mode)
- Test: `tests/test_privacy_leaks.py`

**Interfaces:**
- Consumes: `Evidence` from Task 2.
- Produces: `_OwnerIndex.cleared: Set[str]`; `GrampsXmlDB.privacy() -> LocalPrivacy`, overridden in `GrampsSqliteDB` to use its connection; `_is_hidden(person: Dict, privacy: LocalPrivacy) -> bool` and `_person_summary(person, events, privacy)`.

- [ ] **Step 1: Write the failing tests.** They use `leak_db` and `_clone` for a person `h_pe_undated` / `I0030` ("Otto Undatiert") without events, as father in family `F0030` with the 1800-born `h_pe_old` as child (clear the child's other parent links).
  - `test_relative_evidence_clears_a_person`: `get_family` for F0030 shows "Otto Undatiert".
  - `test_reports_agree_with_get_person`: `get_descendants` from I0030 and `get_ancestors` from I0020 show "Otto Undatiert".
  - `test_status_follows_a_write`: `person_living` is `False`; after another connection empties the family's `child_ref_list` it is `True`.
  - `test_person_missing_from_the_index_stays_living`: `_local().person_living({"handle": "gone"}) is True`.
  - `test_xml_index_is_built_once`: for a `GrampsDirectClient`, `client._db.privacy()._index() is client._db.privacy()._index()`, and `_local_privacy(client)._index()` is the same object.
  - `test_xml_evidence_clears_a_person`: a small `GrampsXmlDB` with a person whose only own event is an occupation in 1800; `privacy().person_living(person) is False`.
- [ ] **Step 2: Run** `uv run pytest tests/test_privacy_leaks.py -q`. Expected: only the new tests fail; `test_person_missing_from_the_index_stays_living` may already pass.
- [ ] **Step 3: Wire it in.**
  - `_OwnerIndex.__init__` feeds each readable object to an `Evidence` and stores `cleared`.
  - `person_living` returns `_is_living_local(...) and person.get("handle") not in self._index().cleared`, in that order, so persons known to be dead never load the index.
  - Keep the XML index on the `GrampsXmlDB` object instead of the `LocalPrivacy` instance. Reason: the XML data never changes after loading.
  - The reports build one `self.privacy()` per call and pass it down.
- [ ] **Step 4: Update the texts.** README and the instructions in `privacy.py`: living means no death event and either a birth less than 120 years ago or no evidence from own events or relatives that the person is historical. README also names the 140-year limit for relatives and the free-text years. Adjust `TestPrivacyStatus` if it pins the old wording.
- [ ] **Step 5: Run the full suite** `uv run pytest -q`. Expected: no failures.
- [ ] **Step 6: Check on the real tree, read-only** (`mode=ro`, aggregates only, script outside the repo). Expected: about 1,715 living (4,576 before), and nobody with a recorded birth within 120 years and no death event cleared. Explain any deviation above 20 before going on.
- [ ] **Step 7: Commit** `feat: stop hiding clearly historical persons in privacy mode (#59)`

### After the tasks

Independent review of the branch, then a PR to `dev` of the fork that references #59 (part 2 only; the issue stays open for the rest).

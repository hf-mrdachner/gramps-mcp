# Living Status from Family Evidence - Design

**Date:** 2026-12-23
**Status:** Approved
**Issue:** #59, part 2 (false positives)

## Why

Privacy mode treats everyone without a death event or a structured birth year as
living. On the real tree that is 4,576 of 11,665 persons (39%), most of them
clearly historical. Research with privacy mode on suffers from it.

## Goals

- Clear historical persons using evidence already in the tree.
- Persons without usable evidence stay living.

Non-goals: Gramps Web backend (keeps its own estimate), #73, #74, #75, initials
setting, cleaning up family loops in the data.

Anti-goal: showing a person whose recorded birth year is less than 120 years ago
and who has no death event.

## Rule

Direct backends (SQLite and XML). The first match decides:

1. Own death, burial or cremation event: deceased (unchanged).
2. Recorded birth year, now also from free text: living if less than 120 years
   ago, otherwise deceased. Relatives never override it.
3. An ancestor has a recorded birth year less than 120 years ago: living.
4. Otherwise compute the latest possible birth year, the lowest of:
   - year of any own event or own family event (e.g. marriage)
   - latest birth year of any child, minus 12
   - estimate from parents: mother's birth + 60 or death year; father's birth + 90
     or death year + 1
5. Deceased if the person's own or own family events alone put that year at least
   120 years ago. If it depends on relatives (children or parents), at least 140
   years ago: one wrong link or date must not expose somebody.
6. No evidence: living.

Details:

- Evidence passes through the generations in one fixed order: up to ancestors,
  down to descendants, up again. More rounds cleared nobody else on the real tree.
- Step 4 uses only parent links of type Birth, not adopted, step or foster links,
  and ignores links between persons in a family loop (own ancestor). The real
  tree has 33 such persons.
- Step 3 protects, so it follows all links, including those excluded above.
- Several own birth events: the latest usable year counts.
- Free-text dates count only if the whole text is understood as a Western date
  from 1500 on (German or English, optionally a range); otherwise a record number
  or half a range could be taken for an early year. The later year counts. Words
  like "after", "from", "nach", "ab", "seit" add 50 years, as for structured
  dates; decades ("1850s", "1850er") add 9, and "1800s" adds 99 because it can mean
  the whole century. In a birth text that is not understood, a year less than 120
  years ago still protects the person. On the real tree 4,084 of 4,253
  free-text dates are understood.
- Unreadable persons stay living. Other unreadable records give no evidence. One
  of them could hide the recent ancestor needed for step 3; this is accepted.

## Approaches

| Approach | Trade-off |
|---|---|
| Own events and descendants only | Close to proof, but about 1,000 more historical persons stay hidden |
| **All evidence, including parents (chosen)** | Clears the most; parent step is an estimate, hence the margin for relatives |
| Look up relatives per person instead of the whole tree | No precomputation, but slow for searches and hard to follow through many generations |

The whole tree is computed once and kept in the existing index, which is already
rebuilt after every write. The prototype needed about 40 ms on top of loading.

## Structure

- New module `_living.py` with the rule. `_privacy_local.py` is at 481 lines and
  would pass the 500-line limit.
- `_OwnerIndex` holds the result; `LocalPrivacy.person_living` reads it.
- The ancestor and descendant reports in `_gramps_db.py` (`_is_hidden`) call
  `_is_living_local` directly. They must use the same result, otherwise tools
  would disagree about a person.
- README section "Privacy Mode" describes the new rule.

## Prototype results (real tree, read-only)

- Living: 4,576 -> about 1,715.
- Check: hide the own data of each of the 641 persons with a recent recorded birth
  and no death event, one at a time, and let relatives decide. None was wrongly
  cleared. With the margin on parents only, 2 were: a couple born in 1910 and
  1916 with a child recorded as born in 1908.
- The prototype followed the same links in step 3 as in step 4. Following all
  links can only keep more persons hidden.

## Tests

Written first, against generated SQLite and XML data: each rule step, precedence
of a recorded birth year, both cut-offs, adopted links, family loops, free-text
dates, unreadable records, updated status after a write, and the ancestor and
descendant reports agreeing with `get_person`.

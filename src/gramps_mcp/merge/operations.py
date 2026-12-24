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
Merge and split operations for Gramps SQLite persons.

merge_persons  — absorb a loser person into a winner, deduplicating events.
split_person   — undo a prior merge using a sidecar backup file.

All functions operate on a raw sqlite3.Connection so they can be used
both from MCP tools and standalone scripts.
"""

import json
import sqlite3
import time
from copy import deepcopy
from typing import Dict, List, Optional, Set, Tuple, Union

from ..privacy import LocalPrivacy
from .backup import load_backups, remove_backup, save_backup
from .details import (
    REFERENCE_FIELDS,
    append_to_list,
    get_list,
    merge_event_indices,
    merge_references,
)
from .events import (
    EventMerge,
    apply_event_merge,
    plan_event_merge,
    restore_events,
    with_replaced_events,
)
from .names import name_is_covered
from .references import rebuild_person_references


class SelfMergeError(ValueError):
    """Raised when winner and loser of a merge are the same person."""


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _primary_surname(primary_name: dict) -> str:
    """
    Extract the first surname from a Gramps primary_name dict.

    Args:
        primary_name: Gramps Name dict with surname_list.

    Returns:
        Surname string, or empty string if absent.
    """
    surname_list = primary_name.get("surname_list", [])
    return surname_list[0].get("surname", "") if surname_list else ""


def _item_key(item: Union[dict, str]) -> str:
    """
    Return the key that identifies a list entry when merging two persons.

    Args:
        item: Plain handle or embedded object (URL, attribute, address, LDS
            ordinance).

    Returns:
        The handle, or the canonical JSON of an embedded object.
    """
    if not isinstance(item, dict):
        return item
    # Reason: embedded objects have no identity of their own, so only entries
    # that are equal in every property count as duplicates.
    return json.dumps(item, sort_keys=True)


# ---------------------------------------------------------------------------
# Core merge
# ---------------------------------------------------------------------------

def merge_persons(
    conn: sqlite3.Connection,
    winner_handle: str,
    loser_handle: str,
    dry_run: bool = True,
    backup_file: Optional[str] = None,
) -> List[str]:
    """
    Merge the loser person into the winner.

    In dry_run mode the changes are computed and returned but nothing is
    written to the database.  When dry_run=False a full transaction is
    executed and (if backup_file is given) the loser JSON and the deleted events
    are persisted so split_person can undo the merge later.  The backup is
    written before the commit; if that fails, the whole open transaction on the
    connection is rolled back, including the caller's own uncommitted changes.

    Args:
        conn: SQLite connection to a Gramps database.
        winner_handle: DB handle of the person to keep.
        loser_handle: DB handle of the person to absorb.
        dry_run: If True, compute changes without writing.
        backup_file: Path to the sidecar backup JSON file.

    Returns:
        Human-readable list of changes made (or that would be made).

    Raises:
        SelfMergeError: If both handles refer to the same person.
        MergeBackupError: If the backup cannot be written; nothing is changed.
    """
    wp_row = conn.execute(
        "SELECT gramps_id, json_data FROM person WHERE handle=?", (winner_handle,)
    ).fetchone()
    # Reason: the merge deletes the loser row after updating the winner, so a
    # self-merge would delete the person.
    if winner_handle == loser_handle:
        person_id = wp_row["gramps_id"] if wp_row is not None else winner_handle
        raise SelfMergeError(
            f"Cannot merge person {person_id} into themselves: "
            "winner and loser are the same person."
        )
    lp_row = conn.execute(
        "SELECT gramps_id, json_data FROM person WHERE handle=?", (loser_handle,)
    ).fetchone()
    wp = json.loads(wp_row["json_data"])
    lp = json.loads(lp_row["json_data"])
    winner_id = wp_row["gramps_id"]
    loser_id = lp_row["gramps_id"]

    changes: List[str] = []

    event_merge = plan_event_merge(conn, wp, lp)
    changes.extend(event_merge.changes)
    # Reason: lp itself goes to the backup and must stay as it is.
    absorbed = with_replaced_events(lp, event_merge)

    # Handles embedded objects and plain handles; see merge_references for the rest
    def _merge_field(f: str) -> None:
        w_keys = {_item_key(x) for x in get_list(wp, f)}
        added = []
        for item in get_list(lp, f):
            key = _item_key(item)
            if key not in w_keys:
                append_to_list(wp, f, item)
                w_keys.add(key)
                added.append(key)
        if added:
            changes.append(f"+{len(added)} {f}")

    event_positions: Dict[int, int] = {}
    for f in ("event_ref_list", "citation_list", "note_list", "media_list",
              "attribute_list", "address_list", "urls", "lds_ord_list",
              "person_ref_list", "tag_list", "family_list", "parent_family_list"):
        if f not in REFERENCE_FIELDS:
            _merge_field(f)
            continue
        ref_changes, positions = merge_references(wp, absorbed, f)
        changes.extend(ref_changes)
        if f == "event_ref_list":
            event_positions = positions

    loser_name = lp["primary_name"]
    winner_name = wp["primary_name"]
    loser_first = loser_name["first_name"].strip().lower()
    winner_first = winner_name["first_name"].strip().lower()
    loser_surname = _primary_surname(loser_name).strip().lower()
    winner_surname = _primary_surname(winner_name).strip().lower()
    names_differ = loser_first != winner_first or loser_surname != winner_surname
    # Reason: the winner may already have the name, e.g. from an earlier merge
    # that was undone with split_person, which leaves the winner unchanged.
    already_stored = any(
        name_is_covered(loser_name, n) for n in get_list(wp, "alternate_names")
    )
    if names_differ and not already_stored:
        alt = deepcopy(loser_name)
        alt["type"] = {"_class": "NameType", "value": 2, "string": ""}
        append_to_list(wp, "alternate_names", alt)
        changes.append("added alternate name")

    changes.extend(merge_event_indices(wp, lp, event_positions))

    wp["change"] = int(time.time())

    if dry_run:
        return changes

    loser_family_handles = set(
        get_list(lp, "family_list") + get_list(lp, "parent_family_list")
    )
    backup_record: Optional[dict] = None
    try:
        with conn:
            _commit_merge(
                conn, wp, winner_handle, loser_handle,
                event_merge, loser_family_handles,
            )
            # Reason: written last inside the transaction, so that a failed
            # write rolls the merge back and a failed statement writes nothing.
            if backup_file:
                backup_record = save_backup(
                    backup_file, loser_handle, lp, winner_handle, winner_id, loser_id,
                    events=list(event_merge.deleted.values()),
                )
    except sqlite3.Error:
        if backup_file and backup_record is not None:
            remove_backup(backup_file, backup_record)
        raise

    return changes


def _commit_merge(
    conn: sqlite3.Connection,
    wp: dict,
    winner_handle: str,
    loser_handle: str,
    event_merge: EventMerge,
    loser_family_handles: Set[str],
) -> None:
    """
    Execute all merge writes inside an open transaction.

    Args:
        conn: SQLite connection (transaction managed by caller via ``with conn``).
        wp: Updated winner person JSON.
        winner_handle: Winner handle.
        loser_handle: Loser handle (will be deleted).
        event_merge: Events to update, delete and replace in families.
        loser_family_handles: Family handles from loser's family/parent_family lists;
            used for a targeted fetch instead of a full table scan.
    """
    conn.execute(
        "UPDATE person SET json_data=?, given_name=?, surname=? WHERE handle=?",
        (json.dumps(wp, ensure_ascii=False),
         wp["primary_name"]["first_name"],
         _primary_surname(wp["primary_name"]),
         winner_handle),
    )

    # Only fetch families that actually reference the loser — O(k) not O(N)
    if loser_family_handles:
        placeholders = ",".join("?" * len(loser_family_handles))
        fam_rows = conn.execute(
            f"SELECT handle, json_data FROM family WHERE handle IN ({placeholders})",
            list(loser_family_handles),
        ).fetchall()
        for row in fam_rows:
            fam = json.loads(row["json_data"])
            changed = False
            if fam.get("father_handle") == loser_handle:
                fam["father_handle"] = winner_handle
                changed = True
            if fam.get("mother_handle") == loser_handle:
                fam["mother_handle"] = winner_handle
                changed = True
            child_refs = get_list(fam, "child_ref_list")
            for c in child_refs:
                if c["ref"] == loser_handle:
                    c["ref"] = winner_handle
                    changed = True
            if child_refs:
                # Two ChildRef entries can end up pointing at the same ref
                # (winner already listed + loser's rewritten entry). Keep the
                # first entry's frel/mrel, but union citation_list/note_list
                # from the discarded duplicate(s) so nothing is silently lost.
                kept_by_ref: Dict[str, dict] = {}
                order: List[str] = []
                for c in child_refs:
                    ref = c["ref"]
                    if ref not in kept_by_ref:
                        kept_by_ref[ref] = c
                        order.append(ref)
                        continue
                    kept = kept_by_ref[ref]
                    for field in ("citation_list", "note_list"):
                        for item in get_list(c, field):
                            if item not in get_list(kept, field):
                                append_to_list(kept, field, item)
                deduped_refs = [kept_by_ref[ref] for ref in order]
                if len(deduped_refs) != len(child_refs):
                    fam["child_ref_list"] = deduped_refs
                    changed = True
            if changed:
                conn.execute(
                    "UPDATE family SET json_data=? WHERE handle=?",
                    (json.dumps(fam, ensure_ascii=False), row["handle"]),
                )

    apply_event_merge(conn, event_merge)

    conn.execute(
        "UPDATE reference SET obj_handle=? WHERE obj_handle=?",
        (winner_handle, loser_handle),
    )
    conn.execute(
        "UPDATE reference SET ref_handle=? WHERE ref_handle=?",
        (winner_handle, loser_handle),
    )
    conn.execute("DELETE FROM reference WHERE obj_handle=ref_handle")
    conn.execute("""
        DELETE FROM reference WHERE rowid NOT IN (
            SELECT MIN(rowid) FROM reference
            GROUP BY obj_handle, obj_class, ref_handle, ref_class
        )
    """)
    # Reason: the moved rows include those of loser data that was not merged.
    rebuild_person_references(conn, winner_handle, wp)

    conn.execute("DELETE FROM person WHERE handle=?", (loser_handle,))


# ---------------------------------------------------------------------------
# Split / undo
# ---------------------------------------------------------------------------

def _restore_person(conn: sqlite3.Connection, backup: dict) -> Tuple[bool, str]:
    """
    Re-insert a backed-up person and its outgoing reference rows.

    Does not restore family links (too risky to automate — user should
    review in Gramps afterwards).

    Args:
        conn: SQLite connection (transaction managed by caller).
        backup: Backup record as written by save_backup().

    Returns:
        Tuple of (success, message).
    """
    lp = backup["loser_json"]
    loser_handle = backup["loser_handle"]
    loser_id = backup["loser_id"]

    if conn.execute(
        "SELECT 1 FROM person WHERE handle=?", (loser_handle,)
    ).fetchone() is not None:
        return False, f"Handle {loser_handle!r} already taken — {loser_id} skipped."

    given = lp.get("primary_name", {}).get("first_name", "")
    surname = _primary_surname(lp.get("primary_name", {}))

    conn.execute(
        "INSERT INTO person (handle, gramps_id, given_name, surname, gender, json_data) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (loser_handle, loser_id, given, surname,
         lp.get("gender", 2), json.dumps(lp, ensure_ascii=False)),
    )
    rebuild_person_references(conn, loser_handle, lp)
    return True, f"Restored: {loser_id} ({LocalPrivacy(conn).name(lp)})"


def split_person(
    conn: sqlite3.Connection,
    gramps_id: str,
    backup_file: str,
) -> List[str]:
    """
    Undo a prior merge by recreating all persons merged into gramps_id.

    Events the merge deleted as duplicates are recreated, too.

    Reads the sidecar backup file written by merge_persons.  The winner
    person is NOT modified — its merged data must be cleaned up manually
    in Gramps afterwards.  Only its rows in the reference table are rebuilt,
    because the merge moved the loser's rows to it.

    Args:
        conn: SQLite connection.
        gramps_id: Gramps ID of the merged winner (e.g. "I0001").
        backup_file: Path to the sidecar backup JSON file.

    Returns:
        List of human-readable result messages.
    """
    messages: List[str] = []
    records = load_backups(backup_file)
    matching = [r for r in records if r["winner_id"] == gramps_id]

    if not matching:
        messages.append(f"No merge backup found for {gramps_id}.")
        row = conn.execute(
            "SELECT json_data FROM person WHERE gramps_id=?", (gramps_id,)
        ).fetchone()
        if row is None:
            messages.append(f"Person {gramps_id} not found in database.")
            return messages
        wp = json.loads(row["json_data"])
        alt_names = [
            n for n in wp.get("alternate_names", [])
            if n.get("type", {}).get("value") == 2
        ]
        if alt_names:
            messages.append(
                f"Found {len(alt_names)} alternate name(s) — no full restore possible."
            )
            messages.append("Please review and split manually in Gramps.")
        else:
            messages.append("No alternate names found — nothing to split.")
        return messages

    messages.append(f"Splitting {len(matching)} person(s) from {gramps_id}...")
    restored = 0
    winner_handles: Set[str] = set()
    with conn:
        for rec in matching:
            ok, msg = _restore_person(conn, rec)
            messages.append(msg)
            if ok:
                messages.extend(restore_events(conn, rec))
                restored += 1
                winner_handles.add(rec["winner_handle"])
        # Reason: the winner may have been edited since the merge, so its
        # current JSON decides which of the moved rows it keeps.
        for handle in winner_handles:
            row = conn.execute(
                "SELECT json_data FROM person WHERE handle=?", (handle,)
            ).fetchone()
            if row is not None:
                rebuild_person_references(conn, handle, json.loads(row["json_data"]))

    messages.append(f"Restored: {restored}/{len(matching)} person(s)")
    messages.append(
        "NOTE: Family links and event assignments need manual review in Gramps."
    )
    messages.append(
        "The winner record still contains all merged data — remove duplicates there."
    )
    return messages

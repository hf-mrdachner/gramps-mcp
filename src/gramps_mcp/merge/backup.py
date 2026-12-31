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
Sidecar backup file with the undo records of merge_persons.

The file is a JSON list with one record per merge, read by split_person. Records
are appended and stay in the file after a split, so the last record of a person
is the valid one.
"""

import json
import os
import shutil
import stat
import time
import uuid
from contextlib import suppress
from typing import Dict, List, Sequence

from .locking import CLOSE_OTHER_PROGRAM, is_locked


class MergeBackupError(Exception):
    """Raised when the merge backup file cannot be used as needed."""


def load_backups(backup_file: str) -> List[dict]:
    """
    Load merge backup records from a sidecar JSON file.

    Args:
        backup_file: Absolute path to the backup JSON file.

    Returns:
        List of backup dicts (empty list if file does not exist).

    Raises:
        OSError: If the file cannot be read.
        ValueError: If the file is not a JSON list in UTF-8.
    """
    if not os.path.exists(backup_file):
        return []
    with open(backup_file, "r", encoding="utf-8") as f:
        records = json.load(f)
    if not isinstance(records, list):
        raise ValueError("expected a JSON list")
    return records


def _is_complete(record: object) -> bool:
    """
    Check whether a record has everything split_person relies on.

    Args:
        record: Entry of the backup file.

    Returns:
        False if a part is missing or has the wrong type.
    """
    if not isinstance(record, dict) or not {"winner_id", "loser_id"} <= record.keys():
        return False
    # Reason: records of earlier versions contain no events.
    events = record.get("events") or []
    return (
        isinstance(record.get("winner_handle"), str)
        and isinstance(record.get("loser_handle"), str)
        and isinstance(record.get("loser_json"), dict)
        and isinstance(events, list)
        and all(
            isinstance(e, dict) and isinstance(e.get("handle"), str) for e in events
        )
    )


def load_backups_for_split(backup_file: str) -> List[dict]:
    """
    Load the merge backup records and make sure that they can be used.

    Args:
        backup_file: Absolute path to the backup JSON file.

    Returns:
        List of backup dicts (empty list if file does not exist).

    Raises:
        MergeBackupError: If the file cannot be read or a record is incomplete.
    """
    try:
        records = load_backups(backup_file)
        for number, record in enumerate(records, start=1):
            if not _is_complete(record):
                raise ValueError(f"record {number} is incomplete")
    except (OSError, ValueError) as e:
        raise MergeBackupError(
            f"Nothing was changed: the merge backup file {backup_file} cannot be "
            f"read ({e}). Repair it or replace it with an intact copy, then split "
            "again."
        ) from e
    return records


def newest_positions(records: List[dict]) -> Dict[str, int]:
    """
    Return where the last record of each deleted person is in the list.

    Args:
        records: All records of the backup file, oldest first.

    Returns:
        Handle of each loser -> index of its newest record, whoever the winner was.
    """
    # Reason: the order in the file counts, timestamps only have full seconds.
    return {record["loser_handle"]: i for i, record in enumerate(records)}


def newest_events(records: List[dict]) -> Dict[str, dict]:
    """
    Return the last stored version of each deleted event.

    Args:
        records: Records to search, oldest first.

    Returns:
        Event handle -> newest event JSON.
    """
    # Reason: records of earlier versions contain no events.
    return {
        event["handle"]: event
        for record in records
        for event in record.get("events") or []
    }


def _write_records(backup_file: str, records: List[dict]) -> None:
    """
    Replace the backup file atomically.

    Args:
        backup_file: Absolute path to the backup JSON file.
        records: All records the file should contain.

    Raises:
        OSError: If the file cannot be written.
        ValueError: If a record cannot be encoded.
    """
    # Reason: os.replace on a symbolic link would replace the link itself.
    target = os.path.realpath(backup_file)
    temp_file = f"{target}.{uuid.uuid4().hex}.tmp"
    try:
        with open(temp_file, "x", encoding="utf-8") as f:
            json.dump(records, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        if os.path.exists(target):
            shutil.copymode(target, temp_file)
        os.replace(temp_file, target)
    except BaseException:
        with suppress(OSError):
            # Reason: Windows cannot delete a read-only file, and copymode may
            # have made this one read-only.
            os.chmod(temp_file, stat.S_IREAD | stat.S_IWRITE)
            os.remove(temp_file)
        raise


def save_backup(
    backup_file: str,
    loser_handle: str,
    loser_json: dict,
    winner_handle: str,
    winner_id: str,
    loser_id: str,
    events: Sequence[dict] = (),
    winner_person_refs: Sequence[dict] = (),
) -> dict:
    """
    Append one merge record to the sidecar backup file.

    An existing file that cannot be read is left untouched.

    Args:
        backup_file: Absolute path to the backup JSON file.
        loser_handle: DB handle of the deleted loser.
        loser_json: Full Gramps JSON of the loser before deletion.
        winner_handle: DB handle of the surviving winner.
        winner_id: Gramps ID of the winner.
        loser_id: Gramps ID of the loser.
        events: Full Gramps JSON of the events the merge deletes.
        winner_person_refs: The winner's references to the loser, which the
            merge removes.

    Returns:
        The stored record, for remove_backup().

    Raises:
        MergeBackupError: If the existing file cannot be read or the new one
            cannot be written.
    """
    # Reason: ValueError covers invalid JSON as well as encoding errors.
    try:
        records = load_backups(backup_file)
    except (OSError, ValueError) as e:
        raise MergeBackupError(
            f"Nothing was changed: the existing merge backup file {backup_file} "
            f"cannot be read ({e}). Repair it or move it away, then merge again."
        ) from e

    record = {
        "timestamp": int(time.time()),
        "winner_id": winner_id,
        "loser_id": loser_id,
        "winner_handle": winner_handle,
        "loser_handle": loser_handle,
        "loser_json": loser_json,
        "events": list(events),
        "winner_person_refs": list(winner_person_refs),
    }
    try:
        _write_records(backup_file, records + [record])
    except (OSError, ValueError) as e:
        raise MergeBackupError(
            f"Nothing was changed: the merge backup file {backup_file} "
            f"cannot be written ({e})."
        ) from e
    return record


def remove_backup(backup_file: str, record: dict, cause: Exception) -> None:
    """
    Remove the record of a merge that was not committed.

    Args:
        backup_file: Absolute path to the backup JSON file.
        record: Record returned by save_backup().
        cause: Database error that prevented the merge.

    Raises:
        MergeBackupError: If the file cannot be changed; also names the cause.
    """
    try:
        records = load_backups(backup_file)
        # Reason: search from the end, an equal earlier record is not ours.
        for i in range(len(records) - 1, -1, -1):
            if records[i] == record:
                del records[i]
                _write_records(backup_file, records)
                return
    except (OSError, ValueError) as e:
        advice = f" {CLOSE_OTHER_PROGRAM}" if is_locked(cause) else ""
        # Reason: split_person skips a record whose loser still exists.
        raise MergeBackupError(
            f"The merge failed ({cause}) and the database was not changed, but the "
            f"unused record of this merge could not be removed from {backup_file} "
            f"({e}). It does no harm as long as the person still exists.{advice}"
        ) from cause

# gramps-mcp - AI-Powered Genealogy Research & Management
# Copyright (C) 2025 cabout.me
# Modified 2026-12-26: preserve date metadata during SQLite normalization.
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
Gramps SQLite database access layer.

Reads and writes the Gramps SQLite database (grampsdb/*/sqlite.db) directly
using only Python's standard library.  No GTK, no gramps Python package needed.

The Gramps SQLite backend stores each object as JSON in a ``json_data`` column
plus indexed secondary columns.  Typed sub-objects use ``_class`` keys
(e.g. ``{"_class": "EventType", "value": 12, "string": ""}``).

This module normalises that format to the flat-string dict our handlers expect,
and denormalises on write.
"""

import json
import logging
import sqlite3
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

from ._gramps_db import GrampsXmlDB
from ._gramps_objects import complete_field, complete_object, new_object
from ._gramps_references import delete_references, write_references
from ._gramps_schema import ANY, LISTS_BY_NAME, OBJECT_CLASS, SCHEMAS, Field
from ._gramps_types import EVENT_TYPE, TYPE_MAPS, type_name
from ._privacy_local import LocalPrivacy
from .client import GrampsAPIError

logger = logging.getLogger(__name__)

# Table name and ID prefix per object type
_TABLE: Dict[str, str] = {
    "person": "person", "family": "family", "event": "event",
    "place": "place", "source": "source", "citation": "citation",
    "note": "note", "media": "media", "repository": "repository",
    "tag": "tag",
}
_ID_PREFIX: Dict[str, str] = {
    "person": "I", "family": "F", "event": "E", "place": "P",
    "source": "S", "citation": "C", "note": "N", "media": "O",
    "repository": "R", "tag": "T",
}

# ---------------------------------------------------------------------------
# Normalisation  (Gramps JSON → our dict format)
# ---------------------------------------------------------------------------


def _normalize(obj: Any) -> Any:
    """
    Recursively convert Gramps internal JSON to our flat dict format.

    - Typed sub-objects (EventType, etc.) become plain strings.
    - Date objects retain their metadata, with ``text`` renamed to ``string``.
    - ``_class`` keys are removed from all other dicts.

    Args:
        obj: Any JSON value from the Gramps sqlite json_data column.

    Returns:
        Normalised value compatible with the Gramps Web API dict shape.
    """
    if isinstance(obj, list):
        return [_normalize(item) for item in obj]
    if not isinstance(obj, dict):
        return obj

    cls = obj.get("_class", "")

    if isinstance(cls, str) and cls in TYPE_MAPS:
        return type_name(obj)

    if cls == "Date":
        return {
            "dateval": obj.get("dateval", []),
            "modifier": obj.get("modifier", 0),
            "quality": obj.get("quality", 0),
            "string": obj.get("text", ""),
            # Reason: needed to compare years, and lost on write if left out.
            "calendar": obj.get("calendar", 0),
            "sortval": obj.get("sortval", 0),
            "newyear": obj.get("newyear", 0),
            "format": obj.get("format"),
        }

    return {k: _normalize(v) for k, v in obj.items() if k != "_class"}


def _normalize_person(raw: Dict) -> Dict:
    """Normalise a raw Gramps person JSON dict."""
    obj = _normalize(raw)
    # birth_ref_index / death_ref_index are already ints in JSON
    return obj


def _normalize_family(raw: Dict) -> Dict:
    """Normalise a raw Gramps family JSON dict (renames type → relationship)."""
    obj = _normalize(raw)
    obj["relationship"] = obj.pop("type", "Married")
    return obj


def _normalize_place(raw: Dict) -> Dict:
    """Normalise a raw Gramps place JSON dict."""
    obj = _normalize(raw)
    # Gramps stores place_type as typed obj; after _normalize it's a string.
    # Re-key to match XML parser output.
    obj["place_type"] = obj.pop("place_type", obj.pop("type", ""))
    return obj


# Generic normaliser for types that need no special treatment
def _normalize_generic(raw: Dict) -> Dict:
    """Normalise a raw Gramps JSON dict."""
    return _normalize(raw)


_NORMALISE: Dict[str, Any] = {
    "person": _normalize_person,
    "family": _normalize_family,
    "place": _normalize_place,
}

# ---------------------------------------------------------------------------
# LazyDict — on-demand SQLite proxy replacing the full in-memory dicts
# ---------------------------------------------------------------------------


def _ci_contains(text: Optional[str], query: str) -> bool:
    """
    Unicode-aware case-insensitive substring test, registered as the SQL
    UDF ``ci_contains(text, query)`` (see :func:`_load_sqlite`).

    SQLite's built-in ``LIKE`` only case-folds ASCII, which would silently
    drop matches for names with accented characters. This mirrors Python's
    ``str.lower()`` instead, matching the semantics ``_text_match`` already
    relies on.

    Args:
        text:  Raw column text (``None`` never matches).
        query: Already-lowercased search term.

    Returns:
        True if *query* is a substring of *text* (case-insensitive).
    """
    return bool(text) and query in text.lower()


class LazyDict:
    """
    Dict-like proxy that queries SQLite on every access.

    Implements the subset of the dict interface used by
    :class:`GrampsXmlDB` and its subclasses:
    ``get``, ``__getitem__``, ``__contains__``, ``__len__``,
    ``values``, ``__iter__``, ``__setitem__`` (no-op — data lives in DB).

    Every read goes directly to SQLite so the agent always sees the
    current state of the database without needing a reload.
    """

    def __init__(self, conn: sqlite3.Connection, table: str, normalise):
        """
        Args:
            conn:      Open SQLite connection (row_factory must be sqlite3.Row).
            table:     Table name (e.g. ``"person"``).
            normalise: Callable that converts a raw Gramps JSON dict to our
                       normalised format.
        """
        self._conn = conn
        self._table = table
        self._normalise = normalise

    def _fetch_one(self, handle: str) -> Optional[Dict]:
        """Fetch and normalise a single row by handle, or None."""
        try:
            row = self._conn.execute(  # noqa: S608
                f"SELECT json_data FROM {self._table} WHERE handle=?",
                (handle,),
            ).fetchone()
        except sqlite3.OperationalError:
            return None
        if row is None:
            return None
        try:
            return self._normalise(json.loads(row["json_data"]))
        except Exception:
            return None

    def get(self, handle: Optional[str], default=None):
        """Return the normalised object for *handle*, or *default*."""
        if not handle:
            return default
        result = self._fetch_one(handle)
        return result if result is not None else default

    def __getitem__(self, handle: str) -> Dict:
        result = self._fetch_one(handle)
        if result is None:
            raise KeyError(handle)
        return result

    def __contains__(self, handle: object) -> bool:
        if not isinstance(handle, str):
            return False
        try:
            row = self._conn.execute(  # noqa: S608
                f"SELECT 1 FROM {self._table} WHERE handle=?", (handle,)
            ).fetchone()
            return row is not None
        except sqlite3.OperationalError:
            return False

    def __len__(self) -> int:
        try:
            row = self._conn.execute(  # noqa: S608
                f"SELECT COUNT(*) FROM {self._table}"
            ).fetchone()
            return row[0] if row else 0
        except sqlite3.OperationalError:
            return 0

    def values(self) -> List[Dict]:
        """Return all normalised objects from this table."""
        try:
            rows = self._conn.execute(  # noqa: S608
                f"SELECT json_data FROM {self._table}"
            ).fetchall()
        except sqlite3.OperationalError:
            return []
        result = []
        for row in rows:
            try:
                result.append(self._normalise(json.loads(row["json_data"])))
            except Exception:
                pass
        return result

    def __iter__(self):
        try:
            rows = self._conn.execute(  # noqa: S608
                f"SELECT handle FROM {self._table}"
            ).fetchall()
            return iter(row["handle"] for row in rows)
        except sqlite3.OperationalError:
            return iter([])

    def __setitem__(self, handle: str, value: Dict) -> None:
        """No-op — data is persisted to SQLite by put(), not via dict assignment."""

    def search(
        self,
        query_lower: str,
        extra_where: str = "",
        extra_params: Optional[List[Any]] = None,
    ) -> List[Dict]:
        """
        Return normalised objects that are candidates for *query_lower*.

        A fast SQL-level prefilter (see issue #38) run in SQLite avoids
        paying the JSON-parse + normalise cost for every row of a large
        table: rows are only fetched if the raw ``json_data`` text contains
        *query_lower* (via the ``ci_contains`` UDF), or if *extra_where*
        matches. This is a strict superset of any per-type text match a
        caller might apply afterwards, since every value a caller could
        compare against is itself literal text somewhere in ``json_data``
        — except values resolved from a numeric code during normalisation
        (e.g. standard EventType names), which callers must cover via
        *extra_where* instead.

        Args:
            query_lower:  Already-lowercased search term.
            extra_where:  Optional additional SQL boolean expression,
                OR-ed with the ``ci_contains`` check.
            extra_params: Parameters for the placeholders in *extra_where*.

        Returns:
            List of normalised candidate objects (may include false
            positives the caller still needs to filter with an exact
            per-type text match).
        """
        sql = f"SELECT json_data FROM {self._table} WHERE ci_contains(json_data, ?)"  # noqa: S608
        params: List[Any] = [query_lower]
        if extra_where:
            sql += f" OR ({extra_where})"
            params += list(extra_params or [])
        try:
            rows = self._conn.execute(sql, params).fetchall()
        except sqlite3.OperationalError:
            return []
        result = []
        for row in rows:
            try:
                result.append(self._normalise(json.loads(row["json_data"])))
            except Exception:
                pass
        return result


# ---------------------------------------------------------------------------
# Database loader
# ---------------------------------------------------------------------------


def _load_sqlite(db_path: str, read_only: bool = False) -> "GrampsSqliteDB":
    """
    Open a Gramps SQLite database and return a lazy-loading DB instance.

    No data is loaded eagerly — every read goes directly to SQLite so
    the agent always sees the current state without a reload.

    Args:
        db_path:   Absolute path to the Gramps ``sqlite.db`` file.
        read_only: If True, open in read-only mode (``PRAGMA query_only``).
                   Write attempts will raise :class:`GrampsAPIError`.

    Returns:
        A :class:`GrampsSqliteDB` instance ready for lazy reads and writes.

    Raises:
        GrampsAPIError: If the file cannot be opened or is not a Gramps DB.
    """
    try:
        conn = sqlite3.connect(db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        if read_only:
            conn.execute("PRAGMA query_only=ON")
        else:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA foreign_keys=ON")
    except Exception as exc:
        raise GrampsAPIError(
            f"Cannot open Gramps SQLite DB '{db_path}': {exc}"
        ) from exc

    logger.info("Opened Gramps SQLite '%s' (read_only=%s)", db_path, read_only)
    return GrampsSqliteDB(conn=conn, db_path=db_path, read_only=read_only)


# ---------------------------------------------------------------------------
# GrampsSqliteDB
# ---------------------------------------------------------------------------


class GrampsSqliteDB(GrampsXmlDB):
    """
    Lazy-loading Gramps database backed by a live SQLite file.

    Inherits all read / traversal / timeline methods from
    :class:`GrampsXmlDB` — they all use ``self.people``,
    ``self.families``, etc. which are now :class:`LazyDict` instances
    that query SQLite on every access.

    This means:
    - No startup delay — nothing is loaded eagerly.
    - Always fresh data — changes made by Gramps Desktop are visible
      immediately on the next read without reopening the database.
    - Write-through — :meth:`put` writes to SQLite; the next read
      returns the updated data from the DB.
    """

    def __init__(
        self,
        conn: sqlite3.Connection,
        db_path: str,
        read_only: bool = False,
        source_name: str = "",
    ):
        """
        Initialise with an open SQLite connection.

        No data is loaded at construction time — all reads go to SQLite
        on demand via :class:`LazyDict` proxies.

        Args:
            conn:        Open ``sqlite3.Connection`` (row_factory=sqlite3.Row).
            db_path:     Path to the SQLite file (used for logging).
            read_only:   If True, :meth:`put` raises :class:`GrampsAPIError`.
            source_name: Display name shown in log messages.
        """
        # Initialise parent with empty dicts; we replace them immediately.
        super().__init__(
            source_name=source_name or db_path,
            people={}, families={}, events={}, places={},
            sources={}, citations={}, notes={}, media={}, repositories={},
        )
        self._conn = conn
        self._db_path = db_path
        self._read_only = read_only
        conn.create_function("ci_contains", 2, _ci_contains)
        self._normalise_map = {
            "person":     _normalize_person,
            "family":     _normalize_family,
            "event":      _normalize_generic,
            "place":      _normalize_place,
            "source":     _normalize_generic,
            "citation":   _normalize_generic,
            "note":       _normalize_generic,
            "media":      _normalize_generic,
            "repository": _normalize_generic,
        }
        # Replace static dicts with live SQLite proxies.
        self.people       = LazyDict(conn, "person",     _normalize_person)
        self.families     = LazyDict(conn, "family",     _normalize_family)
        self.events       = LazyDict(conn, "event",      _normalize_generic)
        self.places       = LazyDict(conn, "place",      _normalize_place)
        self.sources      = LazyDict(conn, "source",     _normalize_generic)
        self.citations    = LazyDict(conn, "citation",   _normalize_generic)
        self.notes        = LazyDict(conn, "note",       _normalize_generic)
        self.media        = LazyDict(conn, "media",      _normalize_generic)
        self.repositories = LazyDict(conn, "repository", _normalize_generic)

    def privacy(self) -> LocalPrivacy:
        """Return the living checks for this database."""
        return LocalPrivacy(conn=self._conn)

    def search_candidates(self, obj_type: str, query_lower: str) -> List[Dict]:
        """
        Fast candidate set for full-text search (issue #38).

        Delegates to the matching :class:`LazyDict`'s SQL-level prefilter
        instead of ``self.all(obj_type)``, so large tables avoid parsing
        every row in Python just to discard most of them.

        For ``event``, standard (non-custom) type codes resolve to display
        strings like "Birth"/"Death" only during normalisation and are
        never literal text in ``json_data`` — those are matched separately
        via ``type.value`` so a search for "birth" still finds them.

        Args:
            obj_type:    One of ``person``, ``family``, ``event``, etc.
            query_lower: Already-lowercased search term.

        Returns:
            List of normalised candidate objects. Callers must still apply
            the exact per-type text match — this may over-match.
        """
        store = self._store(obj_type)
        if obj_type == "event":
            type_ids = [
                v for v, name in EVENT_TYPE.items() if query_lower in name.lower()
            ]
            if type_ids:
                placeholders = ",".join("?" * len(type_ids))
                extra_where = (
                    f"json_extract(json_data, '$.type.value') IN ({placeholders})"
                )
                return store.search(
                    query_lower, extra_where=extra_where, extra_params=type_ids
                )
        return store.search(query_lower)

    def get_by_id(self, obj_type: str, gramps_id: str) -> Optional[Dict]:
        """
        Look up an object by Gramps ID using the indexed SQL column.

        Faster than the parent's linear scan through ``values()``.

        Args:
            obj_type:  One of ``person``, ``family``, ``event``, etc.
            gramps_id: Gramps ID string, e.g. ``"I0001"``.

        Returns:
            Normalised dict or ``None`` if not found.
        """
        table = _TABLE.get(obj_type)
        normalise = self._normalise_map.get(obj_type)
        if not table or not normalise:
            return None
        try:
            row = self._conn.execute(  # noqa: S608
                f"SELECT json_data FROM {table} WHERE gramps_id=?",
                (gramps_id,),
            ).fetchone()
        except sqlite3.OperationalError:
            return None
        if row is None:
            return None
        try:
            return normalise(json.loads(row["json_data"]))
        except Exception:
            return None

    # ------------------------------------------------------------------
    # Handle / ID generation
    # ------------------------------------------------------------------

    def new_handle(self) -> str:
        """Generate a unique Gramps object handle."""
        return uuid.uuid4().hex

    def _next_id(self, obj_type: str) -> str:
        """
        Return the next available Gramps ID for an object type.

        Args:
            obj_type: One of ``person``, ``family``, ``event``, etc.

        Returns:
            Next ID string, e.g. ``"I0043"``.
        """
        prefix = _ID_PREFIX[obj_type]
        table = _TABLE[obj_type]
        cur = self._conn.execute(
            f"SELECT gramps_id FROM {table} WHERE gramps_id LIKE ?",  # noqa: S608
            (f"{prefix}%",),
        )
        max_num = 0
        for row in cur.fetchall():
            gid = row[0] or ""
            try:
                max_num = max(max_num, int(gid[len(prefix):]))
            except ValueError:
                pass
        return f"{prefix}{max_num + 1:04d}"

    # ------------------------------------------------------------------
    # Write  (INSERT / UPDATE)
    # ------------------------------------------------------------------

    def require_writable(self) -> None:
        """
        Refuse to write to a database that is open in read-only mode.

        Raises:
            GrampsAPIError: If the database is read-only.
        """
        if self._read_only:
            raise GrampsAPIError(
                "Cannot write: database is open in read-only mode because "
                "another process (Gramps Desktop?) holds the lock file. "
                "Close Gramps Desktop first, then call open_database with the "
                f"path {self._db_path}."
            )

    def put(self, obj_type: str, obj: Dict) -> Dict:
        """
        Persist an object to SQLite.

        If ``obj`` has no ``handle``, a new one is generated.
        If ``obj`` has no ``gramps_id``, the next sequential ID is assigned.
        The ``change`` timestamp is always set to now.

        For updates, the existing Gramps JSON is read from the DB, the
        supplied fields are merged in, and the result is written back so
        that fields we do not explicitly touch are preserved.

        Args:
            obj_type: One of ``person``, ``family``, ``event``, etc.
            obj:      Our normalised dict (Gramps Web API shape).

        Returns:
            The stored dict (with handle and gramps_id filled in).

        Raises:
            GrampsAPIError: If the database is read-only or on write errors.
        """
        self.require_writable()
        handle = obj.get("handle") or self.new_handle()
        obj = {**obj, "handle": handle}

        table = _TABLE[obj_type]
        existing_raw: Optional[Dict] = None

        cur = self._conn.execute(
            f"SELECT json_data FROM {table} WHERE handle = ?",  # noqa: S608
            (handle,),
        )
        row = cur.fetchone()
        if row:
            try:
                existing_raw = json.loads(row[0])
            except Exception:
                pass
        else:
            self._refuse_used_handle(obj_type, handle)

        if not obj.get("gramps_id"):
            known_id = existing_raw.get("gramps_id") if existing_raw else None
            if row and not known_id:
                # Reason: if the JSON has lost the ID, the column still knows it.
                known_id = self._conn.execute(
                    f"SELECT gramps_id FROM {table} WHERE handle = ?",  # noqa: S608
                    (handle,),
                ).fetchone()[0]
            obj["gramps_id"] = known_id or self._next_id(obj_type)

        obj["change"] = int(time.time())

        gramps_json = _build_gramps_json(obj_type, obj, existing_raw)

        # Fix A: auto-update birth/death ref indices so they always match event_ref_list
        if obj_type == "person":
            birth_idx, death_idx = _compute_birth_death_indices(
                self._conn, gramps_json.get("event_ref_list", [])
            )
            gramps_json["birth_ref_index"] = birth_idx
            gramps_json["death_ref_index"] = death_idx
            obj = {**obj, "birth_ref_index": birth_idx, "death_ref_index": death_idx}

        json_str = json.dumps(gramps_json, ensure_ascii=False)

        try:
            with self._conn:
                secondaries = _secondaries(obj_type, gramps_json)
                if existing_raw is None:
                    cols = ["handle", "json_data"] + list(secondaries.keys())
                    placeholders = ",".join("?" * len(cols))
                    vals: List = [handle, json_str] + list(secondaries.values())
                    col_str = ",".join(cols)
                    sql = (  # noqa: S608
                        f"INSERT INTO {table} ({col_str}) VALUES ({placeholders})"
                    )
                    self._conn.execute(sql, vals)
                else:
                    update_cols = ["json_data"] + list(secondaries.keys())
                    set_clause = ", ".join(f"{c}=?" for c in update_cols)
                    vals = [json_str] + list(secondaries.values()) + [handle]
                    self._conn.execute(
                        f"UPDATE {table} SET {set_clause} WHERE handle=?",  # noqa: S608
                        vals,
                    )
                write_references(self._conn, obj_type, handle, gramps_json)
                # Fix B: update parent_family_list of children when family written with child data
                if obj_type == "family" and (
                    "child_handles" in obj or "child_ref_list" in obj
                ):
                    child_handles = [
                        cr["ref"]
                        for cr in gramps_json.get("child_ref_list", [])
                        if isinstance(cr, dict) and cr.get("ref")
                    ]
                    _update_parent_family_list(self._conn, handle, child_handles)
                # Fix C: update family_list of father/mother when family written with parent handles
                if obj_type == "family":
                    # Two passes (all removals, then all additions) rather than
                    # remove-then-add per key: a father/mother swap in a single
                    # write (father: A->B, mother: B->A) would otherwise have
                    # mother's "remove B" run after father's "add B" and wipe
                    # out the family_list entry that was just correctly added.
                    changes = []
                    for parent_key in ("father_handle", "mother_handle"):
                        if parent_key not in obj:
                            continue
                        new_parent_handle = gramps_json.get(parent_key)
                        old_parent_handle = (existing_raw or {}).get(parent_key)
                        changes.append((old_parent_handle, new_parent_handle))
                    for old_parent_handle, new_parent_handle in changes:
                        if old_parent_handle and old_parent_handle != new_parent_handle:
                            _remove_person_family_list(self._conn, handle, old_parent_handle)
                    for old_parent_handle, new_parent_handle in changes:
                        if new_parent_handle:
                            _update_person_family_list(self._conn, handle, new_parent_handle)
                # Fix D: update child_ref_list of families when person written with parent_family_list
                if obj_type == "person" and "parent_family_list" in obj:
                    parent_family_handles = gramps_json.get("parent_family_list", [])
                    _update_family_child_ref_list(self._conn, handle, parent_family_handles)
        except sqlite3.Error as exc:
            raise GrampsAPIError(
                f"SQLite write error for {obj_type}/{handle}: {exc}"
            ) from exc

        # No cache to update — next read fetches fresh from SQLite.
        return obj

    def _refuse_used_handle(self, obj_type: str, handle: str) -> None:
        """
        Refuse to create an object with the handle of an object of another type.

        An update with the handle of another type would do so. Gramps mixes up
        the backlinks of two objects with the same handle.

        Args:
            obj_type: Type of the object to create.
            handle: Its handle.

        Raises:
            GrampsAPIError: If the handle is in use.
        """
        for other, table in _TABLE.items():
            if self._conn.execute(
                f"SELECT 1 FROM {table} WHERE handle = ?", (handle,)  # noqa: S608
            ).fetchone():
                raise GrampsAPIError(
                    f"No {obj_type} was written: the handle '{handle}' belongs to "
                    f"{'an' if other == 'event' else 'a'} {other}."
                )

    def delete(self, obj_type: str, handle: str) -> None:
        """
        Delete an object and its outgoing reference rows from SQLite by handle.

        Like the remove methods of Gramps, this does not unlink the objects that
        still refer to it, and keeps their reference rows. The tool
        delete_object does unlink them.

        Args:
            obj_type: One of ``person``, ``family``, ``event``, etc.
            handle:   Handle of the object.

        Raises:
            GrampsAPIError: If the database is read-only, the object does not
                exist, or on write errors.
        """
        if self._read_only:
            raise GrampsAPIError(
                "Cannot write: database is open in read-only mode."
            )
        table = _TABLE.get(obj_type)
        if table is None:
            raise GrampsAPIError(f"Unknown object type for delete: {obj_type}")
        try:
            with self._conn:
                cursor = self._conn.execute(
                    f"DELETE FROM {table} WHERE handle = ?",  # noqa: S608
                    (handle,),
                )
                delete_references(self._conn, table, handle)
        except sqlite3.Error as exc:
            raise GrampsAPIError(
                f"SQLite delete error for {obj_type}/{handle}: {exc}"
            ) from exc
        if cursor.rowcount == 0:
            raise GrampsAPIError(f"No {obj_type} found with handle {handle!r}")

    def close(self):
        """Close the SQLite connection."""
        self._conn.close()


# ---------------------------------------------------------------------------
# JSON builder  (our dict → Gramps internal JSON)
# ---------------------------------------------------------------------------


def _build_gramps_json(obj_type: str, obj: Dict, existing: Optional[Dict]) -> Dict:
    """
    Build the Gramps-format JSON dict for storage.

    Merges *obj* into *existing* (if present) so that fields we don't
    touch are preserved.  Typed fields are denormalised back to ``_class``
    objects.

    Args:
        obj_type: One of ``person``, ``family``, ``event``, etc.
        obj:      Our normalised dict.
        existing: Current Gramps JSON from the database (may be None).

    Returns:
        Gramps-format JSON dict ready for ``json.dumps``.
    """
    base = existing.copy() if existing else new_object(obj_type)
    _merge_into(base, obj, obj_type)
    if obj_type in OBJECT_CLASS:
        # Reason: one incomplete object makes Gramps fail for the whole table, so
        # a record stored by an earlier version is completed with every write.
        base = complete_object(OBJECT_CLASS[obj_type], base, strict=False)
    base["handle"] = obj["handle"]
    base["gramps_id"] = obj.get("gramps_id", base.get("gramps_id", ""))
    base["change"] = obj.get("change", int(time.time()))
    private = obj.get("private")
    # Reason: a caller that does not mention privacy must not publish a record.
    base["private"] = bool(base.get("private") if private is None else private)
    return base


def _compute_birth_death_indices(conn: Any, event_ref_list: List[Dict]) -> Tuple[int, int]:
    """
    Scan event_ref_list and return the first Birth (12) and Death (13) indices.

    Queries the event table for each ref handle to determine event type.
    Returns -1 for types not found. Only references with the role Primary count,
    as in Gramps: an informant of a death has not died.

    Args:
        conn: Open sqlite3.Connection.
        event_ref_list: List of EventRef dicts in Gramps JSON format.

    Returns:
        Tuple (birth_ref_index, death_ref_index).
    """
    birth_idx = -1
    death_idx = -1
    for i, eref in enumerate(event_ref_list):
        if not isinstance(eref, dict):
            continue
        handle = eref.get("ref")
        role = eref.get("role", 1)
        role = role.get("value", 1) if isinstance(role, dict) else role
        if not handle or role not in (1, "Primary"):
            continue
        row = conn.execute(
            "SELECT json_data FROM event WHERE handle = ?",  # noqa: S608
            (handle,),
        ).fetchone()
        if not row:
            continue
        try:
            event_data = json.loads(row[0])
        except Exception:
            continue
        etype = event_data.get("type", {})
        val = etype.get("value") if isinstance(etype, dict) else None
        if val == 12 and birth_idx == -1:
            birth_idx = i
        if val == 13 and death_idx == -1:
            death_idx = i
    return birth_idx, death_idx


def _write_linked(conn: Any, table: str, handle: str, data: Dict) -> None:
    """
    Write an object that changed together with the object linked to it.

    Args:
        conn: Open sqlite3.Connection within an active transaction.
        table: Table of the object, "person" or "family".
        handle: Handle of the existing row.
        data: Complete new Gramps JSON; its change time is set.
    """
    data["change"] = int(time.time())
    conn.execute(
        f"UPDATE {table} SET json_data = ?, change = ? WHERE handle = ?",  # noqa: S608
        (json.dumps(data, ensure_ascii=False), data["change"], handle),
    )
    write_references(conn, table, handle, data)


def _update_parent_family_list(conn: Any, family_handle: str, child_handles: List[str]) -> None:
    """
    Add family_handle to parent_family_list of each child person in the DB.

    Called within the same SQLite transaction as the family write. Only adds;
    never removes (removal is handled by the remove_child_from_family tool).

    Args:
        conn: Open sqlite3.Connection within an active transaction.
        family_handle: The family handle to add to each child's parent_family_list.
        child_handles: List of child person handles to update.
    """
    for child_handle in child_handles:
        row = conn.execute(
            "SELECT json_data FROM person WHERE handle = ?",  # noqa: S608
            (child_handle,),
        ).fetchone()
        if not row:
            continue
        try:
            person_data = json.loads(row[0])
        except Exception:
            continue
        pfl = person_data.get("parent_family_list", [])
        if family_handle not in pfl:
            pfl.append(family_handle)
            person_data["parent_family_list"] = pfl
            _write_linked(conn, "person", child_handle, person_data)


def _update_person_family_list(conn: Any, family_handle: str, person_handle: str) -> None:
    """
    Add family_handle to family_list of a spouse/parent person in the DB.

    Called within the same SQLite transaction as the family write. Only adds;
    removal of a stale entry (e.g. on parent reassignment) is handled by the
    sibling function _remove_person_family_list, in the same transaction.

    Args:
        conn: Open sqlite3.Connection within an active transaction.
        family_handle: The family handle to add to the person's family_list.
        person_handle: Handle of the father or mother to update.
    """
    row = conn.execute(
        "SELECT json_data FROM person WHERE handle = ?",  # noqa: S608
        (person_handle,),
    ).fetchone()
    if not row:
        return
    try:
        person_data = json.loads(row[0])
    except Exception:
        return
    fl = person_data.get("family_list", [])
    if family_handle not in fl:
        fl.append(family_handle)
        person_data["family_list"] = fl
        _write_linked(conn, "person", person_handle, person_data)


def _remove_person_family_list(conn: Any, family_handle: str, person_handle: str) -> None:
    """
    Remove family_handle from family_list of a person no longer a parent in it.

    Called within the same SQLite transaction as the family write, when a
    father_handle/mother_handle is reassigned to a different person (or
    cleared) — without this, the old parent keeps a stale family_list entry
    even though the family no longer points back to them.

    Args:
        conn: Open sqlite3.Connection within an active transaction.
        family_handle: The family handle to remove from the person's family_list.
        person_handle: Handle of the person who is no longer father/mother.
    """
    row = conn.execute(
        "SELECT json_data FROM person WHERE handle = ?",  # noqa: S608
        (person_handle,),
    ).fetchone()
    if not row:
        return
    try:
        person_data = json.loads(row[0])
    except Exception:
        return
    fl = person_data.get("family_list", [])
    if family_handle in fl:
        fl.remove(family_handle)
        person_data["family_list"] = fl
        _write_linked(conn, "person", person_handle, person_data)


def _update_family_child_ref_list(
    conn: Any, person_handle: str, family_handles: List[str]
) -> None:
    """
    Add person_handle to child_ref_list of each family in family_handles.

    Called within the same SQLite transaction as the person write. Only adds;
    never removes. Default relationship type is Birth (ChildRefType value 1).

    Args:
        conn: Open sqlite3.Connection within an active transaction.
        person_handle: The person handle to add as a child.
        family_handles: Family handles from the person's parent_family_list.
    """
    for family_handle in family_handles:
        row = conn.execute(
            "SELECT json_data FROM family WHERE handle = ?",  # noqa: S608
            (family_handle,),
        ).fetchone()
        if not row:
            continue
        try:
            family_data = json.loads(row[0])
        except Exception:
            continue
        child_ref_list = family_data.get("child_ref_list", [])
        existing = [
            cr["ref"] if isinstance(cr, dict) else cr
            for cr in child_ref_list
        ]
        if person_handle not in existing:
            child_ref_list.append({
                "_class": "ChildRef",
                "ref": person_handle,
                "frel": {"_class": "ChildRefType", "value": 1, "string": ""},
                "mrel": {"_class": "ChildRefType", "value": 1, "string": ""},
                "private": False,
                "citation_list": [],
                "note_list": [],
            })
            family_data["child_ref_list"] = child_ref_list
            _write_linked(conn, "family", family_handle, family_data)


def _convert_known(field: Field, value: Any, stored: Any, path: str) -> Any:
    """
    Convert a value from a caller, and keep what already is in the database.

    Args:
        field: Description of the key.
        value: The value in the normalised form a caller reads.
        stored: Gramps JSON stored under this key, or None.
        path: Where the value belongs, for the error message.

    Returns:
        Gramps JSON. An object that equals a stored one after normalisation is
        taken from there, because the normalised form does not tell everything.

    Raises:
        GrampsAPIError: If the value cannot be stored.
    """
    if stored is not None and _normalize(stored) == value:
        return complete_field(field, stored, path, strict=False)
    if field.kind != "objects" or not isinstance(value, (list, tuple)):
        return complete_field(field, value, path, strict=True)
    known = [
        (_normalize(entry), entry)
        for entry in (stored if isinstance(stored, list) else [])
    ]
    result = []
    for index, entry in enumerate(value):
        own = next((raw for normalised, raw in known if normalised == entry), None)
        if own is None and entry is not None:
            own = complete_object(field.cls, entry, f"{path}[{index}]")
        result.append(own)
    return result


def _children(handles: List[str], stored: Any) -> List[Dict]:
    """
    Return the child references of a family for a plain list of handles.

    Args:
        handles: Handles of all children.
        stored: Child references the family has already, or None.

    Returns:
        One reference per handle. A child that already belongs to the family
        keeps its reference with relationships, citations and notes.
    """
    known = {
        ref.get("ref"): ref
        for ref in (stored if isinstance(stored, list) else [])
        if isinstance(ref, dict)
    }
    return [
        known.get(handle) or complete_object("ChildRef", handle, "child_handles")
        for handle in handles
    ]


# Keys that are set separately, or that a read adds without being part of the object
_SKIPPED_KEYS = {
    "_class", "handle", "gramps_id", "change", "private",
    "extended", "profile", "backlinks",
}


def _merge_into(base: Dict, patch: Dict, obj_type: str) -> None:
    """
    Apply normalised patch fields onto an existing Gramps JSON base.

    Args:
        base: Gramps JSON of the object, changed in place.
        patch: Fields in the normalised form a caller reads and writes.
        obj_type: One of ``person``, ``family``, ``event``, etc.

    Raises:
        GrampsAPIError: If a field holds something Gramps cannot store.
    """
    renamed = _FIELD_PATCH_MAP.get(obj_type, {})
    fields = SCHEMAS.get(OBJECT_CLASS.get(obj_type, ""), {})
    old_name = _place_name(base) if obj_type == "place" else ""
    for key, val in patch.items():
        if key in _SKIPPED_KEYS or (val is None and key != "date"):
            continue
        if key == "child_handles" and isinstance(val, list):
            # FamilySaveParams convenience: flat handle list -> child_ref_list
            base["child_ref_list"] = _children(val, base.get("child_ref_list"))
            continue
        gramps_key = renamed.get(key, key)
        field = fields.get(gramps_key) or LISTS_BY_NAME.get(gramps_key) or ANY
        path = f"{obj_type}.{key}"
        base[gramps_key] = _convert_known(field, val, base.get(gramps_key), path)
    if obj_type == "place" and patch.get("title") is None:
        _rename_title(base, old_name)


def _place_name(place: Dict) -> Any:
    """Return the text of the name of a place, whose JSON may be incomplete."""
    name = place.get("name")
    return name.get("value") if isinstance(name, dict) else name


def _rename_title(place: Dict, old_name: Any) -> None:
    """Carry a changed name of a place over to a title made from it, in place."""
    name, title = _place_name(place), place.get("title") or ""
    if not name or name == old_name:
        return
    if not title or title == old_name:
        place["title"] = name
    elif old_name and title.startswith(f"{old_name},"):
        # Reason: any other title was chosen on purpose.
        place["title"] = name + title[len(old_name) :]


# Field renames: our key → Gramps JSON key (only where they differ)
_FIELD_PATCH_MAP: Dict[str, Dict[str, str]] = {
    "family": {"relationship": "type"},
}


# ---------------------------------------------------------------------------
# Secondary column builders
# ---------------------------------------------------------------------------


def _first_object(items: Any) -> Dict:
    """Return the first dict of a JSON list, or an empty one if there is none."""
    entries = items if isinstance(items, list) else []
    return next((entry for entry in entries if isinstance(entry, dict)), {})


def _secondaries(obj_type: str, obj: Dict) -> Dict[str, Any]:
    """
    Build the secondary (indexed) column values for a SQLite row.

    Args:
        obj_type: Object type string.
        obj:      The full merged Gramps JSON dict (``gramps_json`` from
                  ``_build_gramps_json``), not the raw partial patch — a
                  partial ``put()`` must not blank out columns for fields
                  it didn't touch.

    Returns:
        Dict of column name → value for all secondary columns.
    """
    gid = obj.get("gramps_id", "")
    change = obj.get("change", int(time.time()))
    private = 1 if obj.get("private") else 0

    if obj_type == "person":
        pn = obj.get("primary_name") or {}
        return {
            "gramps_id": gid, "gender": obj.get("gender", 2),
            "given_name": pn.get("first_name") or "",
            "surname": _first_object(pn.get("surname_list")).get("surname") or "",
            "birth_ref_index": obj.get("birth_ref_index", -1),
            "death_ref_index": obj.get("death_ref_index", -1),
            "change": change, "private": private,
        }
    if obj_type == "family":
        return {
            "gramps_id": gid,
            "father_handle": obj.get("father_handle") or None,
            "mother_handle": obj.get("mother_handle") or None,
            "change": change, "private": private,
        }
    if obj_type == "event":
        return {
            "gramps_id": gid, "description": obj.get("description", ""),
            # Reason: Gramps stores an empty string for an event without a place.
            "place": obj.get("place"),
            "change": change, "private": private,
        }
    if obj_type == "place":
        return {
            "gramps_id": gid, "title": obj.get("title", ""),
            "long": obj.get("long", ""), "lat": obj.get("lat", ""),
            "code": obj.get("code", ""),
            # Reason: Gramps finds the top-level places by the empty string.
            "enclosed_by": _first_object(obj.get("placeref_list")).get("ref") or "",
            "change": change, "private": private,
        }
    if obj_type == "source":
        return {
            "gramps_id": gid, "title": obj.get("title", ""),
            "author": obj.get("author", ""), "pubinfo": obj.get("pubinfo", ""),
            "abbrev": obj.get("abbrev", ""),
            "change": change, "private": private,
        }
    if obj_type == "citation":
        return {
            "gramps_id": gid, "page": obj.get("page", ""),
            "confidence": obj.get("confidence", 2),
            "source_handle": obj.get("source_handle") or None,
            "change": change, "private": private,
        }
    if obj_type == "note":
        return {
            "gramps_id": gid,
            "format": 1 if obj.get("format") else 0,
            "change": change, "private": private,
        }
    if obj_type == "media":
        return {
            "gramps_id": gid, "path": obj.get("path", ""),
            "mime": obj.get("mime", ""), "desc": obj.get("desc", ""),
            "checksum": obj.get("checksum", ""),
            "change": change, "private": private,
        }
    if obj_type == "repository":
        return {
            "gramps_id": gid, "name": obj.get("name", ""),
            "change": change, "private": private,
        }
    return {"gramps_id": gid, "change": change}

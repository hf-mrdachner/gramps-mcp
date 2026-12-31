"""
Tests for scripts/repair_missing_fields.py.

Fix: repair_family_secondary_columns backfills stale family.father_handle /
family.mother_handle secondary columns from json_data (the source of truth),
mirroring repair_person_secondary_columns for person.surname/given_name.

repair_event_secondary_columns / repair_citation_secondary_columns extend the
same fix to event.place and citation.source_handle, which turned out to have
the identical divergence at much larger scale on a real database
(event.place: ~63% of rows) — same root cause (_secondaries() previously read
the raw patch instead of the merged JSON), just triggered far more often by
merge/citation-linking tools that only touch one field at a time.
"""

import json
import sqlite3
import sys
from pathlib import Path

import pytest
from gramps_schema import SCHEMA as _SCHEMA

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from repair_missing_fields import (  # noqa: E402
    main,
    repair_citation_secondary_columns,
    repair_event_secondary_columns,
    repair_family_secondary_columns,
    repair_person_secondary_columns,
    repair_place_secondary_columns,
)


@pytest.fixture()
def conn():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.executescript(_SCHEMA)
    c.commit()
    return c


def _insert_family(conn, handle, gramps_id, father_handle_col, mother_handle_col,
                    json_father_handle, json_mother_handle):
    data = {
        "_class": "Family", "handle": handle, "gramps_id": gramps_id,
        "father_handle": json_father_handle, "mother_handle": json_mother_handle,
        "child_ref_list": [], "event_ref_list": [], "media_list": [],
        "attribute_list": [], "lds_ord_list": [], "citation_list": [],
        "note_list": [], "tag_list": [],
        "type": {"_class": "FamilyRelType", "value": 0, "string": ""},
        "change": 0, "private": False,
    }
    conn.execute(
        "INSERT INTO family "
        "(handle,gramps_id,json_data,father_handle,mother_handle,change,private) "
        "VALUES (?,?,?,?,?,0,0)",
        (handle, gramps_id, json.dumps(data), father_handle_col, mother_handle_col),
    )
    conn.commit()


class TestRepairFamilySecondaryColumns:
    def test_stale_father_handle_column_fixed_from_json(self, conn):
        _insert_family(
            conn, "h_fam1", "F0001",
            father_handle_col="h_stale_father", mother_handle_col=None,
            json_father_handle="h_real_father", json_mother_handle=None,
        )

        scanned, fixed = repair_family_secondary_columns(conn, dry_run=False)

        row = conn.execute(
            "SELECT father_handle FROM family WHERE handle = 'h_fam1'"
        ).fetchone()
        assert row["father_handle"] == "h_real_father"
        assert scanned == 1
        assert fixed == 1

    def test_native_empty_string_column_not_reported_as_fixed(self, conn):
        # Defense in depth: normalize the column side too, matching
        # _repair_single_ref_column's event/citation normalization, in case
        # any writer ever stores "" instead of NULL for an unset parent.
        _insert_family(
            conn, "h_fam1", "F0001",
            father_handle_col="", mother_handle_col=None,
            json_father_handle="", json_mother_handle=None,
        )

        scanned, fixed = repair_family_secondary_columns(conn, dry_run=False)

        assert fixed == 0

    def test_stale_mother_handle_column_fixed_from_json(self, conn):
        _insert_family(
            conn, "h_fam1", "F0001",
            father_handle_col=None, mother_handle_col="h_stale_mother",
            json_father_handle=None, json_mother_handle="h_real_mother",
        )

        repair_family_secondary_columns(conn, dry_run=False)

        row = conn.execute(
            "SELECT mother_handle FROM family WHERE handle = 'h_fam1'"
        ).fetchone()
        assert row["mother_handle"] == "h_real_mother"

    def test_matching_columns_are_not_reported_as_fixed(self, conn):
        _insert_family(
            conn, "h_fam1", "F0001",
            father_handle_col="h_father", mother_handle_col="h_mother",
            json_father_handle="h_father", json_mother_handle="h_mother",
        )

        scanned, fixed = repair_family_secondary_columns(conn, dry_run=False)

        assert scanned == 1
        assert fixed == 0

    def test_dry_run_does_not_write(self, conn):
        _insert_family(
            conn, "h_fam1", "F0001",
            father_handle_col="h_stale_father", mother_handle_col=None,
            json_father_handle="h_real_father", json_mother_handle=None,
        )

        scanned, fixed = repair_family_secondary_columns(conn, dry_run=True)

        row = conn.execute(
            "SELECT father_handle FROM family WHERE handle = 'h_fam1'"
        ).fetchone()
        assert row["father_handle"] == "h_stale_father"
        assert fixed == 1


def _insert_event(conn, handle, gramps_id, place_col, json_place):
    data = {
        "_class": "Event", "handle": handle, "gramps_id": gramps_id,
        "type": {"_class": "EventType", "value": 12, "string": ""},
        "date": {"_class": "Date", "calendar": 0, "modifier": 0, "quality": 0,
                 "dateval": [0, 0, 0, False], "text": "", "sortval": 0,
                 "newyear": 0, "format": None},
        "description": "", "place": json_place,
        "citation_list": [], "note_list": [], "media_list": [],
        "attribute_list": [], "tag_list": [], "change": 0, "private": False,
    }
    conn.execute(
        "INSERT INTO event (handle,gramps_id,json_data,place,change,private) "
        "VALUES (?,?,?,?,0,0)",
        (handle, gramps_id, json.dumps(data), place_col),
    )
    conn.commit()


class TestRepairEventSecondaryColumns:
    def test_stale_place_column_fixed_from_json(self, conn):
        _insert_event(
            conn, "h_ev1", "E0001",
            place_col="h_stale_place", json_place="h_real_place",
        )

        scanned, fixed = repair_event_secondary_columns(conn, dry_run=False)

        row = conn.execute(
            "SELECT place FROM event WHERE handle = 'h_ev1'"
        ).fetchone()
        assert row["place"] == "h_real_place"
        assert scanned == 1
        assert fixed == 1

    def test_matching_place_column_not_reported_as_fixed(self, conn):
        _insert_event(
            conn, "h_ev1", "E0001",
            place_col="h_place", json_place="h_place",
        )

        scanned, fixed = repair_event_secondary_columns(conn, dry_run=False)

        assert fixed == 0

    def test_native_empty_string_column_not_reported_as_fixed(self, conn):
        # Gramps Desktop's own native writes use "" for "no place", never
        # touched by our tool — must not be flagged as divergence.
        _insert_event(
            conn, "h_ev1", "E0001",
            place_col="", json_place="",
        )

        scanned, fixed = repair_event_secondary_columns(conn, dry_run=False)

        assert fixed == 0


def _insert_citation(conn, handle, gramps_id, source_handle_col, json_source_handle):
    data = {
        "_class": "Citation", "handle": handle, "gramps_id": gramps_id,
        "page": "", "confidence": 2, "source_handle": json_source_handle,
        "date": {"_class": "Date", "calendar": 0, "modifier": 0, "quality": 0,
                 "dateval": [0, 0, 0, False], "text": "", "sortval": 0,
                 "newyear": 0, "format": None},
        "note_list": [], "media_list": [], "attribute_list": [], "tag_list": [],
        "change": 0, "private": False,
    }
    conn.execute(
        "INSERT INTO citation "
        "(handle,gramps_id,json_data,source_handle,change,private) "
        "VALUES (?,?,?,?,0,0)",
        (handle, gramps_id, json.dumps(data), source_handle_col),
    )
    conn.commit()


class TestRepairCitationSecondaryColumns:
    def test_stale_source_handle_column_fixed_from_json(self, conn):
        _insert_citation(
            conn, "h_cit1", "C0001",
            source_handle_col="h_stale_source", json_source_handle="h_real_source",
        )

        scanned, fixed = repair_citation_secondary_columns(conn, dry_run=False)

        row = conn.execute(
            "SELECT source_handle FROM citation WHERE handle = 'h_cit1'"
        ).fetchone()
        assert row["source_handle"] == "h_real_source"
        assert scanned == 1
        assert fixed == 1

    def test_dry_run_does_not_write(self, conn):
        _insert_citation(
            conn, "h_cit1", "C0001",
            source_handle_col="h_stale_source", json_source_handle="h_real_source",
        )

        scanned, fixed = repair_citation_secondary_columns(conn, dry_run=True)

        row = conn.execute(
            "SELECT source_handle FROM citation WHERE handle = 'h_cit1'"
        ).fetchone()
        assert row["source_handle"] == "h_stale_source"
        assert fixed == 1


class TestRepairPlaceSecondaryColumns:
    """enclosed_by names the first parent place, or is empty, but never NULL."""

    @pytest.mark.parametrize(
        "column, parents, expected",
        [
            (None, [], ""),
            ("h_deleted", [], ""),
            (None, ["h_parent"], "h_parent"),
            ("", ["h_parent"], "h_parent"),
            ("h_other", ["h_parent", "h_other"], "h_parent"),
        ],
    )
    @pytest.mark.parametrize("dry_run", [False, True])
    def test_wrong_column_fixed_from_json(
        self, conn, column, parents, expected, dry_run
    ):
        _insert_place(conn, column, parents)

        assert repair_place_secondary_columns(conn, dry_run=dry_run) == (1, 1)

        row = conn.execute("SELECT enclosed_by FROM place").fetchone()
        assert row["enclosed_by"] == (column if dry_run else expected)

    @pytest.mark.parametrize("column, parents", [("", []), ("h_parent", ["h_parent"])])
    def test_matching_column_not_reported_as_fixed(self, conn, column, parents):
        _insert_place(conn, column, parents)

        assert repair_place_secondary_columns(conn, dry_run=False) == (1, 0)

    def test_place_without_a_list_and_broken_json(self, conn):
        _insert_place(conn, None, None)
        conn.execute("INSERT INTO place (handle, json_data) VALUES ('h_bad', '{')")

        assert repair_place_secondary_columns(conn, dry_run=False) == (2, 1)

    def test_script_repairs_places(self, tmp_path, monkeypatch, capsys):
        path = tmp_path / "test.db"
        with sqlite3.connect(path) as file_conn:
            file_conn.executescript(_SCHEMA)
            _insert_place(file_conn, None, [])
        file_conn.close()
        monkeypatch.setattr(sys, "argv", ["repair_missing_fields.py", str(path)])

        main()

        assert "place.cols" in capsys.readouterr().out
        file_conn = sqlite3.connect(path)
        assert file_conn.execute("SELECT enclosed_by FROM place").fetchone() == ("",)
        file_conn.close()


def _insert_place(conn, enclosed_by, parents):
    data = {"_class": "Place", "handle": "h_place", "gramps_id": "P0001"}
    if parents is not None:
        data["placeref_list"] = [{"_class": "PlaceRef", "ref": ref} for ref in parents]
    conn.execute(
        "INSERT INTO place (handle,gramps_id,json_data,enclosed_by,change,private) "
        "VALUES ('h_place','P0001',?,?,0,0)",
        (json.dumps(data), enclosed_by),
    )
    conn.commit()


class TestDamagedRows:
    """One damaged row must not undo the repair of all others."""

    def test_event_without_place_gets_the_empty_string(self, conn):
        _insert_event(conn, "h_ev1", "E0001", place_col="h_deleted", json_place="")

        assert repair_event_secondary_columns(conn, dry_run=False) == (1, 1)

        assert conn.execute("SELECT place FROM event").fetchone()["place"] == ""

    def test_null_column_of_event_without_place_not_reported(self, conn):
        _insert_event(conn, "h_ev1", "E0001", place_col=None, json_place="")

        assert repair_event_secondary_columns(conn, dry_run=False) == (1, 0)

    @pytest.mark.parametrize("damaged", ["null", "[]", "{", "1", None])
    def test_script_skips_rows_without_an_object(
        self, tmp_path, monkeypatch, capsys, damaged
    ):
        path = tmp_path / "test.db"
        file_conn = sqlite3.connect(path)
        file_conn.executescript(_SCHEMA)
        tables = "person family event citation source media place note repository"
        for table in tables.split():
            file_conn.execute(
                f"INSERT INTO {table} (handle, json_data) VALUES ('a_bad', ?)",
                (damaged,),
            )
        _insert_place(file_conn, None, ["h_parent"])
        monkeypatch.setattr(sys, "argv", ["repair_missing_fields.py", str(path)])

        main()

        assert "WARN: place/a_bad" in capsys.readouterr().out
        rows = file_conn.execute("SELECT handle, json_data, enclosed_by FROM place")
        found = {handle: rest for handle, *rest in rows}
        assert found["a_bad"] == [damaged, None]
        assert found["h_place"][1] == "h_parent"
        file_conn.close()

    @pytest.mark.parametrize("refs", ['[null, {"ref": "h_parent"}]', "5"])
    def test_damaged_parent_list_does_not_stop_the_repair(self, conn, refs):
        _insert_place(conn, None, ["h_parent"])
        conn.execute(
            "INSERT INTO place (handle, json_data) VALUES ('a_bad', ?)",
            (f'{{"placeref_list": {refs}}}',),
        )

        repair_place_secondary_columns(conn, dry_run=False)

        rows = dict(conn.execute("SELECT handle, enclosed_by FROM place").fetchall())
        assert rows["h_place"] == "h_parent"
        assert rows["a_bad"] == ("" if refs == "5" else "h_parent")

    @pytest.mark.parametrize("name", ["null", '{"surname_list": [null]}'])
    def test_damaged_name_does_not_stop_the_repair(self, conn, name):
        conn.execute(
            "INSERT INTO person (handle, json_data) VALUES ('a_bad', ?)",
            (f'{{"primary_name": {name}}}',),
        )

        assert repair_person_secondary_columns(conn, dry_run=False) == (1, 1)

        row = conn.execute("SELECT surname, given_name FROM person").fetchone()
        assert tuple(row) == ("", "")

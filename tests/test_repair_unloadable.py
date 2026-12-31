"""Tests that repair_missing_fields.py completes records Gramps cannot load."""

import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from gramps_object_examples import FULL
from gramps_object_schema import problems
from gramps_schema import SCHEMA as _SCHEMA

from gramps_mcp._gramps_schema import OBJECT_CLASS
from gramps_mcp._gramps_sqlite import _build_gramps_json

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from repair_missing_fields import main  # noqa: E402

_TYPELESS = {"_class": "AttributeType"}
_OLD_ATTRIBUTE = {"_class": "Attribute", "value": "x", "type": _TYPELESS}
_OLD_NESTED = {"type": {"string": "Nickname"}, "value": "x"}
# Records in the forms earlier versions of the tools have stored
_UNLOADABLE = {
    "source": {
        "reporef_list": [
            {
                "_class": "RepoRef",
                "ref": "r1",
                "call_number": 12,
                "media_type": {"_class": "SourceMediaType"},
            },
            {
                "_class": "RepoRef",
                "ref": "r1",
                "media_type": {"_class": "SourceMediaType", "string": "Film"},
            },
        ],
        "attribute_list": [
            {
                "_class": "Attribute",
                "value": "x",
                "citation_list": [],
                "note_list": [],
                "private": False,
                "type": {"_class": "AttributeType", "value": 0, "string": "Origin"},
            },
        ],
    },
    "citation": {
        "media_list": [
            {"_class": "MediaRef", "ref": "m1", "attribute_list": [_OLD_NESTED]}
        ],
        "attribute_list": [{**_OLD_ATTRIBUTE, "note_list": ["n1"]}],
    },
    "person": {
        "event_ref_list": [
            {"_class": "EventRef", "ref": "e1", "attribute_list": [_OLD_NESTED]}
        ],
        "attribute_list": [
            _OLD_ATTRIBUTE,
            {**_OLD_ATTRIBUTE, "type": {"_class": "AttributeType", "value": 0}},
        ],
        "alternate_names": [{"first_name": "A", "surname_list": [{"surname": "B"}]}],
        "lds_ord_list": [
            {
                "_class": "LdsOrd",
                "family_handle": "f1",
                "place": None,
                "status": {"_class": "LdsOrdStatus", "value": 0, "string": ""},
            },
            {"_class": "LdsOrd", "famc": "f2", "family_handle": None, "status": 5},
        ],
    },
    "family": {"event_ref_list": [{"_class": "EventRef", "ref": "e1"}]},
    "place": {
        "alt_loc": [{"city": "Town"}],
        "media_list": ["m1"],
        "alt_names": ["Old"],
    },
    "note": {"type": "Research", "text": {"string": "x"}},
    "repository": {"type": {"_class": "RepositoryType", "value": 11, "string": ""}},
    "event": {"date": {"_class": "Date", "dateval": [0, 0, 1850]}},
    "media": {"attribute_list": [_OLD_NESTED]},
}


class TestUnloadableObjects:
    """Records Gramps cannot load are completed at every nesting level."""

    @pytest.fixture
    def path(self, tmp_path):
        path = tmp_path / "test.db"
        file_conn = sqlite3.connect(path)
        file_conn.executescript(_SCHEMA)
        file_conn.close()
        return path

    def _fill(self, path, records):
        file_conn = sqlite3.connect(path)
        for table, fields in records.items():
            row = {"handle": "h1", "gramps_id": "X1", "change": 5, **fields}
            file_conn.execute(
                f"INSERT INTO {table} (handle, gramps_id, json_data) VALUES (?,?,?)",
                ("h1", "X1", json.dumps(row)),
            )
        file_conn.commit()
        file_conn.close()

    def _run(self, path, monkeypatch, capsys, *options):
        """Run the script; return the count per table, its output and all JSON."""
        monkeypatch.setattr(sys, "argv", ["repair", str(path), *options])
        main()
        output = capsys.readouterr().out
        lines = [line.split() for line in output.splitlines() if "scanned" in line]
        file_conn = sqlite3.connect(path)
        texts = {
            table: file_conn.execute(f"SELECT json_data FROM {table}").fetchone()[0]
            for table in _UNLOADABLE
        }
        file_conn.close()
        return {line[0].rstrip(":"): int(line[-1]) for line in lines}, output, texts

    def test_all_forms_are_repaired_once(self, path, monkeypatch, capsys):
        self._fill(path, _UNLOADABLE)

        dry_counts, _, before = self._run(path, monkeypatch, capsys, "--dry-run")
        counts, _, after = self._run(path, monkeypatch, capsys)
        again, _, last = self._run(path, monkeypatch, capsys)

        assert before == {
            table: json.dumps(
                {"handle": "h1", "gramps_id": "X1", "change": 5, **fields}
            )
            for table, fields in _UNLOADABLE.items()
        }
        for table, cls in OBJECT_CLASS.items():
            assert dry_counts[table] == counts[table] == 1
            assert again[table] == 0
            assert problems(json.loads(after[table]), cls) == []
        assert last == after

    def test_nothing_recoverable_is_lost(self, path, monkeypatch, capsys):
        self._fill(path, _UNLOADABLE)

        _, _, texts = self._run(path, monkeypatch, capsys)

        obj = {table: json.loads(text) for table, text in texts.items()}
        media_types = [r["media_type"] for r in obj["source"]["reporef_list"]]
        assert [t["value"] for t in media_types] == [2, 6]
        assert obj["source"]["reporef_list"][0]["call_number"] == "12"
        attribute = obj["source"]["attribute_list"][0]
        assert attribute["_class"] == "SrcAttribute"
        assert attribute["type"] == {
            "_class": "SrcAttributeType",
            "value": 0,
            "string": "Origin",
        }
        assert "note_list" not in attribute
        assert obj["citation"]["attribute_list"][0]["note_list"] == ["n1"]
        person = obj["person"]
        nested = person["event_ref_list"][0]["attribute_list"][0]
        assert nested["type"]["value"] == 7
        assert [a["type"]["value"] for a in person["attribute_list"]] == [3, -1]
        assert [o["famc"] for o in person["lds_ord_list"]] == ["f1", "f2"]
        assert person["lds_ord_list"][1]["status"] == 5
        assert obj["family"]["event_ref_list"][0]["role"]["value"] == 8
        assert obj["place"]["media_list"][0]["ref"] == "m1"
        assert obj["place"]["alt_loc"][0]["city"] == "Town"
        assert obj["note"]["type"]["value"] == 2
        assert obj["repository"]["type"]["string"] == "Audio/Video"

    def test_complete_records_are_not_touched(self, path, monkeypatch, capsys):
        records = {}
        for table in OBJECT_CLASS:
            built = {"handle": "h1", "gramps_id": "X1", "change": 5, **FULL[table]}
            records[table] = _build_gramps_json(table, built, None)
        # Reason: Gramps itself writes null here, and keeps a custom type without text.
        records["event"].update(
            place=None, type={"_class": "EventType", "value": 0, "string": ""}
        )
        self._fill(path, records)

        counts, output, texts = self._run(path, monkeypatch, capsys)

        assert [counts[table] for table in OBJECT_CLASS] == [0] * 9
        assert "WARN:" not in output
        assert {t: json.loads(text) for t, text in texts.items()} == records

    def test_what_cannot_be_repaired_is_reported(self, path, monkeypatch, capsys):
        self._fill(path, {**_UNLOADABLE, "event": {"geo": {"lat": 1}}})

        _, output, texts = self._run(path, monkeypatch, capsys)

        assert (
            "WARN: event/h1 (X1): cannot repair: geo is an object of no class" in output
        )
        assert json.loads(texts["event"])["geo"] == {"lat": 1}

    def _repair_events(self, path, monkeypatch, capsys, *changes):
        """Store one event per change, run the script, return events and output."""
        file_conn = sqlite3.connect(path)
        for index, change in enumerate(changes):
            row = {
                **_build_gramps_json("event", {"handle": f"h{index}"}, None),
                "gramps_id": f"E{index}",
                **change,
            }
            file_conn.execute(
                "INSERT INTO event (handle, gramps_id, json_data) VALUES (?,?,?)",
                (f"h{index}", f"E{index}", json.dumps(row)),
            )
        file_conn.commit()
        monkeypatch.setattr(sys, "argv", ["repair", str(path)])
        main()
        rows = file_conn.execute("SELECT json_data FROM event ORDER BY handle")
        events = [json.loads(row[0]) for row in rows.fetchall()]
        file_conn.close()
        return events, capsys.readouterr().out

    def test_recognisable_values_are_converted(self, path, monkeypatch, capsys):
        date = {"_class": "Date", "modifier": "about", "quality": "calculated"}
        events, output = self._repair_events(
            path,
            monkeypatch,
            capsys,
            {"date": {**date, "dateval": ["1", "2", "1850", False]}},
            {"media_list": [{"_class": "MediaRef", "media_handle": "m1"}]},
            {"type": {"_class": "EventType", "value": "13"}},
            {"note_list": [{"ref": "n1"}]},
            {"media_list": [{"ref": "m1", "rect": [10, 20, None, None]}]},
        )

        assert events[0]["date"]["dateval"] == [1, 2, 1850, False]
        assert (events[0]["date"]["modifier"], events[0]["date"]["quality"]) == (3, 2)
        assert events[1]["media_list"][0]["ref"] == "m1"
        assert events[2]["type"]["value"] == 13
        assert events[3]["note_list"] == ["n1"]
        assert events[4]["media_list"][0]["rect"] == [10, 20, 100, 100]
        assert "WARN" not in output

    @pytest.mark.parametrize(
        "change, place",
        [
            ({"attribute_list": ["x"]}, "attribute_list[0]"),
            ({"attribute_list": "x"}, "attribute_list"),
            ({"attribute_list": [None]}, "attribute_list[0]"),
            ({"media_list": [{"_class": "MediaRef"}]}, "media_list[0].ref"),
            ({"media_list": [{"ref": "m", "rect": [1]}]}, "media_list[0].rect"),
            ({"date": {"_class": "Date", "modifier": "perhaps"}}, "date.modifier"),
            ({"date": {"_class": "Date", "dateval": ["x", 1, 2]}}, "date.dateval"),
            ({"date": {"_class": "Date", "calendar": 1850}}, "date.calendar"),
            ({"note_list": [5]}, "note_list[0]"),
            ({"description": ["x"]}, "description"),
            ({"place": 5}, "place"),
            ({"private": "maybe"}, "private"),
            ({"type": ["x"]}, "type"),
            ({"note_list": [["n"]], "extra": {"_class": ["x"]}}, "extra"),
        ],
    )
    def test_unclear_values_stay_and_are_reported(
        self, path, monkeypatch, capsys, change, place
    ):
        events, output = self._repair_events(path, monkeypatch, capsys, change)

        assert f"WARN: event/h0 (E0): cannot repair: {place} is " in output
        name = place.split("[")[0].split(".")[0]
        if name in ("attribute_list", "note_list", "description", "extra", "type"):
            assert events[0][name] == change[name]

    @pytest.mark.parametrize("change", [{"_class": ["x"]}, {"text": {"_class": ["y"]}}])
    def test_a_damaged_row_does_not_stop_the_others(
        self, path, monkeypatch, capsys, change
    ):
        broken = {"attribute_list": [{"_class": ["x"], "value": {"_class": []}}]}
        events, output = self._repair_events(
            path, monkeypatch, capsys, {**broken, **change}, {"media_list": ["m1"]}
        )

        assert "WARN: event/h0 (E0)" in output
        assert events[1]["media_list"][0]["ref"] == "m1"

    def test_a_row_that_fails_is_skipped(self, path, monkeypatch, capsys):
        # Reason: SQLite cannot store a lone surrogate, so writing this row fails.
        _, output = self._repair_events(
            path,
            monkeypatch,
            capsys,
            {"description": "\ud800", "media_list": ["m1"]},
            {"media_list": ["m2"]},
        )

        assert "WARN: event/h0 (E0): skipped, UnicodeEncodeError" in output
        assert "event       : scanned     2  fixed 1" in output

    def test_columns_of_damaged_json_are_left_alone(self, path, monkeypatch, capsys):
        self._fill(
            path,
            {
                **_UNLOADABLE,
                "family": {"father_handle": ["x"]},
                "person": {
                    "primary_name": {"first_name": {"a": 1}},
                },
            },
        )

        _, output, _ = self._run(path, monkeypatch, capsys)

        assert "WARN: family/h1: columns not checked" in output
        assert "WARN: person/h1: columns not checked" in output

    @pytest.mark.parametrize("option", [["--dry-run"], []])
    def test_doubtful_types_are_listed(self, path, monkeypatch, capsys, option):
        ours, other = "0123456789abcdef" * 2, "a1b2c3d4e5f6"
        cases = [
            ("note", ours, "N1", 12),
            ("note", ours[::-1], "N2", 14),
            ("note", other, "N3", 12),
            ("note", "f" * 32, "N4", 21),
            ("repository", ours, "R1", 7),
            ("repository", other, "R2", 7),
        ]
        file_conn = sqlite3.connect(path)
        for table, handle, gramps_id, number in cases:
            built = {"handle": handle, "gramps_id": gramps_id, "change": 1}
            data = _build_gramps_json(table, built, None)
            data["type"]["value"] = number
            if table == "note":
                data["text"]["string"] = "secret"
            file_conn.execute(
                f"INSERT INTO {table} (handle, gramps_id, json_data) VALUES (?,?,?)",
                (handle, gramps_id, json.dumps(data)),
            )
        file_conn.commit()
        before = list(file_conn.iterdump())
        monkeypatch.setattr(sys, "argv", ["repair", str(path), *option])

        main()

        output = capsys.readouterr().out
        listed = output.split("Type possibly wrong, please check (3")[1]
        lines = [line.strip() for line in listed.splitlines() if "Gramps shows" in line]
        assert lines == [
            "note N1: Gramps shows 'Source Note', may have been meant as 'Event Note'",
            "note N4: Gramps shows 'Source text', may have been meant as 'HTML code'",
            "repository R1: Gramps shows 'Bookstore', may have been meant as "
            "'Specialty Archive'",
        ]
        assert "are right, but are listed too" in listed
        assert "secret" not in output
        assert list(file_conn.iterdump()) == before
        file_conn.close()

    def test_link_without_text_is_reported(self, path, monkeypatch, capsys):
        tag = {"name": {"value": 8}, "value": 5, "ranges": [[0, 1]]}
        text = {"_class": "StyledText", "string": "a", "tags": [tag]}

        self._fill(path, {**_UNLOADABLE, "note": {"text": text}})
        _, output, _ = self._run(path, monkeypatch, capsys)

        assert "cannot repair: text.tags[0].value is not a text" in output

    def test_output_that_cannot_show_an_id_does_not_stop_the_run(self, path):
        broken = {"gramps_id": "\u01411", "attribute_list": ["x"]}
        self._fill(path, {**_UNLOADABLE, "event": broken})
        script = Path(__file__).resolve().parent.parent / "scripts"
        conn = sqlite3.connect(path)
        with conn:
            conn.execute("UPDATE event SET gramps_id=?", (broken["gramps_id"],))

        result = subprocess.run(
            [sys.executable, str(script / "repair_missing_fields.py"), str(path)],
            env={**os.environ, "PYTHONIOENCODING": "cp1252", "PYTHONUTF8": "0"},
            capture_output=True,
        )

        assert result.returncode == 0, result.stderr
        assert b"WARN: event/h1 (\\u01411): cannot repair" in result.stdout
        source = conn.execute("SELECT json_data FROM source").fetchone()[0]
        conn.close()
        assert problems(json.loads(source), "Source") == []

    @pytest.mark.parametrize("option", [["--dry-run"], []])
    @pytest.mark.parametrize(
        "table, field",
        [
            ("family", "father_handle"),
            ("event", "place"),
            ("citation", "source_handle"),
            ("place", "placeref_list"),
            ("person", "primary_name"),
        ],
    )
    def test_handle_sqlite_cannot_store(
        self, path, monkeypatch, capsys, table, field, option
    ):
        value = {
            "placeref_list": [{"_class": "PlaceRef", "ref": "\ud800"}],
            "primary_name": {"_class": "Name", "first_name": "\ud800"},
        }.get(field, "\ud800")
        built = {"handle": "h2", "gramps_id": "X2", "change": 1}
        data = {**_build_gramps_json(table, built, None), field: value}
        self._fill(path, _UNLOADABLE)
        conn = sqlite3.connect(path)
        with conn:
            conn.execute(
                f"INSERT INTO {table} (handle, gramps_id, json_data) VALUES (?,?,?)",
                ("h2", "X2", json.dumps(data)),
            )
        monkeypatch.setattr(sys, "argv", ["repair", str(path), *option])

        main()

        assert f"WARN: {table}/h2 (X2): skipped" in capsys.readouterr().out
        source = json.loads(conn.execute("SELECT json_data FROM source").fetchone()[0])
        conn.close()
        assert (problems(source, "Source") == []) is not bool(option)

"""Tests that repair_missing_fields.py completes records Gramps cannot load."""

import json
import sqlite3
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
        assert "WARN" not in output
        assert {t: json.loads(text) for t, text in texts.items()} == records

    def test_what_cannot_be_repaired_is_reported(self, path, monkeypatch, capsys):
        self._fill(path, {**_UNLOADABLE, "event": {"geo": {"lat": 1}}})

        _, output, texts = self._run(path, monkeypatch, capsys)

        assert "WARN: event/h1: Gramps cannot load geo" in output
        assert json.loads(texts["event"])["geo"] == {"lat": 1}

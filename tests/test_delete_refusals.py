"""
Tests that delete_object refuses to leave references it cannot remove.
"""

import json

import pytest

from gramps_mcp.merge.records import RecordMergeError

from .test_delete_nested_references import (
    GONE,
    KEPT,
    _add,
    _delete,
    _dump,
    _load,
    _patch,
)
from .test_delete_nested_references import db as empty_db  # noqa: F401 - fixture


@pytest.fixture(name="db")
def _db(empty_db):  # noqa: F811
    """Return an empty database."""
    return empty_db


def _tags(tags):
    """Return the fields of a note with these text tags."""
    return {"text": {"string": "a", "tags": tags}}


def _link(obj_class, handle=GONE):
    """Return a text tag that links to an object."""
    value = f"gramps://{obj_class}/handle/{handle}"
    return {"name": {"value": 8}, "value": value, "ranges": [[0, 1]]}


# Type of the target, table of the other object, its damaged fields, named path
DAMAGED = [
    ("note", "person", {"address_list": [{"note_list": GONE}]}, "address_list[0]."),
    ("note", "person", {"note_list": f"{KEPT},{GONE}"}, "note_list"),
    ("event", "person", {"event_ref_list": {"ref": GONE}}, "event_ref_list.ref"),
    ("event", "person", {"event_ref_list": [[{"ref": GONE}]]}, "event_ref_list[0][0]"),
    (
        "event",
        "person",
        {"event_ref_list": [{"ref": KEPT, "event_handle": GONE}]},
        "event_ref_list[0].event_handle",
    ),
    ("citation", "person", {"citation_list": [[GONE]]}, "citation_list[0][0]"),
    ("note", "person", {"note_list": [{"note_handle": GONE}]}, "note_list[0].note_h"),
    ("note", "person", {"note_list": [{"value": GONE}]}, "note_list[0].value"),
    ("person", "family", {"father_handle": [GONE]}, "father_handle[0]"),
    ("place", "event", {"place": {"ref": GONE}}, "place.ref"),
    ("person", "note", _tags(_link("Person")), "text.tags.value"),
    ("person", "note", _tags([_link("person")]), "text.tags[0].value"),
    ("media", "note", _tags([_link("MediaObject")]), "text.tags[0].value"),
    ("media", "source", {"pictures": [{"object": GONE}]}, "pictures[0].object"),
    ("note", "person", {"attribute_list": [GONE]}, "attribute_list[0]"),
]


@pytest.mark.parametrize("target, table, fields, path", DAMAGED)
def test_reference_in_a_damaged_field(db, target, table, fields, path):
    """Record and field are named, and nothing is changed."""
    _add(db, target, GONE)
    _add(db, "event", "h_good", citation_list=[GONE], note_list=[GONE])
    _add(db, table, "h_owner", "X77")
    _patch(db, table, "h_owner", **fields)
    before = _dump(db)
    for confirmed in (False, True):
        with pytest.raises(RecordMergeError) as error:
            _delete(db, target, confirmed=confirmed)
        assert f"{table} X77" in str(error.value)
        assert path in str(error.value)
        assert str(error.value).startswith("Nothing was changed")
    assert _dump(db) == before


@pytest.mark.parametrize("fields", [DAMAGED[i][2] for i in (2, 5, 6)])
def test_damaged_field_of_another_type(db, fields):
    """An object of another type with the same handle can be deleted."""
    _add(db, "media", GONE)
    _add(db, "person", "h_owner")
    _patch(db, "person", "h_owner", **fields)
    before = _load(db, "person", "h_owner")
    assert _delete(db, "media")["unlinked"] == []
    assert _load(db, "person", "h_owner") == before


@pytest.mark.parametrize("target", ["person", "note", "media", "place"])
def test_handle_in_plain_text(db, target):
    """A text that is or contains the handle is no reference."""
    link = f"gramps://{target.capitalize()}/handle/{GONE}"
    texts = [
        {"type": {"value": 0, "string": GONE}, "value": text} for text in (GONE, link)
    ]
    event = {"type": GONE, "description": GONE, "attribute_list": texts}
    _add(db, target, GONE)
    _add(db, "event", "h_event", GONE, date={"text": GONE, "modifier": 6}, **event)
    _add(db, "note", "h_note", text={"string": GONE})
    name = {"first_name": GONE, "surname_list": [{"surname": GONE}]}
    _add(db, "person", "h_person", primary_name=name, urls=[{"path": link}])
    _add(db, "place", "h_place", title=GONE, name={"value": GONE})
    _patch(db, "place", "h_place", alt_names=[GONE], urls=[{"href": GONE}])
    _patch(db, "note", "h_note", text=GONE)
    before = {t: _load(db, t, f"h_{t}") for t in ("event", "note", "person", "place")}

    assert _delete(db, target)["unlinked"] == []

    assert before == {t: _load(db, t, f"h_{t}") for t in before}


def test_event_in_a_damaged_field_of_another_person_is_kept(db):
    """An event is not deleted along if it may belong to others."""
    _add(db, "event", "h_event")
    _add(db, "person", GONE, event_ref_list=[{"ref": "h_event"}])
    _add(db, "person", "h_other")
    _patch(db, "person", "h_other", event_ref_list=[["h_event"]])
    assert [e["handle"] for e in _delete(db, "person")["deleted"]] == [GONE]


@pytest.mark.parametrize("table", ["citation", "source", "place"])
@pytest.mark.parametrize("private", [True, False])
def test_privacy_mode_hides_what_other_objects_lose(db, monkeypatch, table, private):
    """Their details can be about a living person who uses them."""
    monkeypatch.setenv("GRAMPS_PRIVACY_MODE", str(private).lower())
    age = {"type": "Age", "value": "secret"}
    _add(db, "media", GONE)
    media = [{"ref": GONE, "private": True, "attribute_list": [age]}]
    _add(db, table, "h_owner", media_list=media)
    answer = _delete(db, "media")
    shown = ["1 x attribute"] if private else ["attribute (type: Age; value: secret)"]
    assert sorted(answer["unlinked"][0]["lost"]) == sorted([*shown, "private"])
    assert ("secret" in json.dumps(answer)) is not private

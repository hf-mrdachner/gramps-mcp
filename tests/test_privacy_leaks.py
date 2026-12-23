"""
End-to-end leak tests for privacy mode (issue #70).

Every tool runs against a real SQLite file in which Jane (I0002) and James
(I0003) are living and John (I0001) is deceased. With privacy mode on, no
output may contain any of SECRETS; with it off, each tool must show at least
one of them, which proves that the check is able to detect a leak.
"""

import json
import re
import sqlite3

import pytest

from gramps_mcp import privacy
from gramps_mcp.models.api_calls import ApiCalls
from gramps_mcp.tools import analysis, dna, link_edit, merge_persons
from gramps_mcp.tools import search_basic as basic
from gramps_mcp.tools import search_details as details
from gramps_mcp.tools.delete import delete_object_tool
from gramps_mcp.tools.wikitree_export import prepare_biography_tool

from .conftest import _reset_client_singletons
from .conftest_sqlite import _cref, _eref, _name, write_fixture_db

SECRETS = [
    "Jane", "Doe", "James", "Geheim", "1952", "1975", "Apr", "April",
    "Secretville", "hush",
]

# John is deceased and Jane living: of their marriage (20 April 1975) these
# cases may show the year, and nothing else.
YEAR_SHOWN = {
    "get_person_deceased", "get_family", "get_event_family", "find_family",
    "find_event_family", "biography_spouse",
}


def _update(conn, table, handle, **changes):
    """Merge changes into the JSON of one object."""
    row = conn.execute(
        f"SELECT json_data FROM {table} WHERE handle=?", (handle,)
    ).fetchone()
    data = {**json.loads(row[0]), **changes}
    conn.execute(
        f"UPDATE {table} SET json_data=? WHERE handle=?", (json.dumps(data), handle)
    )


def _clone(conn, table, source, handle, gramps_id, **changes):
    """Insert a copy of an object under a new handle and Gramps ID."""
    cur = conn.execute(f"SELECT * FROM {table} WHERE handle=?", (source,))
    row = dict(zip([c[0] for c in cur.description], cur.fetchone()))
    data = {
        **json.loads(row["json_data"]),
        "handle": handle,
        "gramps_id": gramps_id,
        **changes,
    }
    row.update(handle=handle, gramps_id=gramps_id, json_data=json.dumps(data))
    if table == "person":
        row["given_name"] = data["primary_name"]["first_name"]
        row["surname"] = data["primary_name"]["surname_list"][0]["surname"]
    conn.execute(
        f"INSERT INTO {table} ({','.join(row)}) VALUES ({','.join('?' * len(row))})",
        list(row.values()),
    )


@pytest.fixture
def leak_db(tmp_path, monkeypatch):
    """Real SQLite file whose living persons carry data in every leaky field."""
    path = tmp_path / "sqlite.db"
    write_fixture_db(path)
    conn = sqlite3.connect(path)
    with conn:
        _clone(conn, "place", "h_pl_berlin", "h_pl_secret", "P0009",
               title="Secretville", urls=[],
               name={"_class": "PlaceName", "value": "Secretville", "lang": ""})
        _update(conn, "event", "h_ev_birth_jane",
                place="h_pl_secret", citation_list=["h_ci_birth"])
        _clone(conn, "event", "h_ev_birth_jane", "h_ev_birth_jane2", "E0013")
        _clone(conn, "note", "h_no_john", "h_no_jane", "N0009",
               text={"_class": "StyledText", "string": "hush hush", "tags": []})
        _update(conn, "person", "h_pe_jane",
                alternate_names=[_name("Jane", "Geheim")],
                note_list=["h_no_jane"], citation_list=["h_ci_birth"],
                event_ref_list=[_eref("h_ev_birth_jane"), _eref("h_ev_birth_jane2")],
                urls=[{"_class": "Url", "path": "https://x.test/Jane",
                       "description": "", "type": {"value": 0, "string": ""}}])
        # Free text is outside the filter's scope and must not trip the check
        _update(conn, "media", "h_me_photo", desc="Portrait")
        # Duplicate of Jane, for find_duplicate_persons
        _clone(conn, "person", "h_pe_jane", "h_pe_jane2", "I0012",
               event_ref_list=[], birth_ref_index=-1, family_list=[],
               note_list=[], citation_list=[], urls=[])
        _update(conn, "person", "h_pe_john", person_ref_list=[
            {"_class": "PersonRef", "ref": "h_pe_jane", "rel": "DNA",
             "note_list": [], "citation_list": [], "private": False}])
        _clone(conn, "citation", "h_ci_birth", "h_ci_two", "C0002")
        _clone(conn, "family", "h_fa_smith", "h_fa_two", "F0002")
        # Born 1800 without a death event: not living, must stay readable
        _clone(conn, "event", "h_ev_birth_john", "h_ev_birth_old", "E0020",
               date={"_class": "Date", "modifier": 0, "quality": 0, "text": "",
                     "dateval": [1, 1, 1800, False]})
        _clone(conn, "person", "h_pe_john", "h_pe_old", "I0020",
               primary_name=_name("Opa", "Uralt"), death_ref_index=-1,
               event_ref_list=[_eref("h_ev_birth_old")], person_ref_list=[],
               family_list=["h_fa_old"], note_list=[], citation_list=[])
        _clone(conn, "family", "h_fa_smith", "h_fa_old", "F0020",
               father_handle="h_pe_old", mother_handle=None, event_ref_list=[],
               note_list=[], child_ref_list=[])
    conn.close()
    _reset_client_singletons()
    monkeypatch.setenv("GRAMPS_DB_PATH", str(path))
    monkeypatch.setenv("GRAMPS_PRIVACY_MODE", "true")
    yield str(path)
    _reset_client_singletons()


async def _remove_alternate_name(args):
    from gramps_mcp.client import get_client

    get_client()
    return await link_edit.remove_alternate_name_from_person_tool(**args)


CASES = {
    "get_person_living": (details.get_person_tool, {"gramps_id": "I0002"}),
    "get_person_deceased": (details.get_person_tool, {"gramps_id": "I0001"}),
    "get_family": (details.get_family_tool, {"gramps_id": "F0001"}),
    "get_event": (details.get_event_tool, {"gramps_id": "E0003"}),
    "get_event_family": (details.get_event_tool, {"gramps_id": "E0004"}),
    "get_place": (details.get_place_tool, {"gramps_id": "P0001"}),
    "get_note": (details.get_note_tool, {"gramps_id": "N0009"}),
    "get_citation": (details.get_citation_tool, {"gramps_id": "C0001"}),
    "find_person": (basic.find_type_tool, {"type": "person", "gql": 'gramps_id="I0002"'}),
    "find_family": (basic.find_type_tool, {"type": "family", "gql": 'gramps_id="F0001"'}),
    "find_event": (basic.find_type_tool, {"type": "event", "gql": 'gramps_id="E0003"'}),
    "find_event_family": (basic.find_type_tool, {"type": "event", "gql": 'gramps_id="E0004"'}),
    "find_note": (basic.find_type_tool, {"type": "note", "gql": 'gramps_id="N0009"'}),
    "ancestors": (analysis.get_ancestors_tool, {"gramps_id": "I0003"}),
    "descendants": (analysis.get_descendants_tool, {"gramps_id": "I0001"}),
    "dna": (dna.get_dna_matches_tool, {"person_id": "I0001"}),
    "biography_living": (prepare_biography_tool, {"gramps_id": "I0002"}),
    "biography_spouse": (prepare_biography_tool, {"gramps_id": "I0001"}),
    "delete_person": (delete_object_tool, {"obj_type": "person", "gramps_id": "I0002"}),
    "delete_family": (delete_object_tool, {"obj_type": "family", "gramps_id": "F0001"}),
    "merge_places": (details.merge_places_tool, {"winner_id": "P0002", "loser_id": "P0001"}),
    "merge_events": (details.merge_events_tool, {"winner_id": "E0003", "loser_id": "E0013"}),
    "merge_citations": (details.merge_citations_tool, {"winner_id": "C0002", "loser_id": "C0001"}),
    "merge_families": (details.merge_families_tool, {"winner_id": "F0002", "loser_id": "F0001"}),
    "duplicate_events": (details.find_duplicate_events_tool, {}),
    "duplicate_persons": (merge_persons.find_duplicate_persons_tool, {"min_score": 1}),
    "remove_alternate_name": (_remove_alternate_name, {"person_gramps_id": "I0002", "index": 0}),
}


def _leaks(text):
    # Reason: the synthetic handles contain names; real handles are opaque IDs.
    text = re.sub(r"h_[a-z]{2}_\w+", "", text)
    return [s for s in SECRETS if re.search(rf"\b{s}\b", text, re.IGNORECASE)]


@pytest.mark.parametrize("case", CASES)
async def test_no_living_data_with_privacy_on(leak_db, case):
    tool, args = CASES[case]
    text = (await tool(dict(args)))[0].text
    assert not text.startswith(("Error", "Unexpected")), text
    allowed = ["1975"] if case in YEAR_SHOWN else []
    assert _leaks(text) == allowed, text


@pytest.mark.parametrize("case", CASES)
async def test_privacy_off_shows_the_data(leak_db, monkeypatch, case):
    """Control: proves the case would notice a leak."""
    monkeypatch.setenv("GRAMPS_PRIVACY_MODE", "false")
    tool, args = CASES[case]
    text = (await tool(dict(args)))[0].text
    assert _leaks(text), text


@pytest.mark.parametrize(
    "case,expected",
    [
        ("get_person_deceased", ["John Robert", "15 June 1950", "01 March 2020"]),
        ("get_family", ["John Robert", "15 June 1950"]),
        ("get_place", ["John Robert", "15 June 1950"]),
        ("descendants", ["John Robert"]),
        ("biography_spouse", ["John Robert", "1950"]),
        ("dna", ["I0002"]),
        ("duplicate_persons", ["I0002", "I0012"]),
    ],
)
async def test_deceased_data_and_ids_stay_visible(leak_db, case, expected):
    tool, args = CASES[case]
    text = (await tool(dict(args)))[0].text
    for value in expected:
        assert value in text, text


async def test_shared_event_hides_the_place(leak_db):
    """Only the year is shown, on the event as well as on its place."""
    event = await details.get_event_tool({"gramps_id": "E0004"})
    assert "* Datum: 1975\n" in event[0].text
    assert "Berlin" not in event[0].text
    place = await details.get_place_tool({"gramps_id": "P0001"})
    assert "E0004" not in place[0].text
    assert "[Living]" in place[0].text
    # The birthplace of a living person must not be recognisable either
    secret = await details.get_place_tool({"gramps_id": "P0009"})
    assert "E0003" not in secret[0].text and "I0002" not in secret[0].text
    merge = CASES["merge_places"]
    assert "E0004" not in (await merge[0](dict(merge[1])))[0].text


async def test_couple_without_deceased_partner_shows_no_year(leak_db):
    conn = sqlite3.connect(leak_db)
    with conn:
        _update(conn, "family", "h_fa_smith", father_handle="h_pe_child")
        _update(conn, "family", "h_fa_two", father_handle=None)
    conn.close()
    for case in ("get_family", "get_event_family", "find_family"):
        tool, args = CASES[case]
        text = (await tool(dict(args)))[0].text
        assert not _leaks(text), text


@pytest.mark.parametrize(
    "date,shown",
    [
        ({"dateval": [20, 4, 1975, False], "modifier": 3}, "about 1975"),
        ({"dateval": [1, 4, 1975, False, 2, 5, 1976, False], "modifier": 4},
         "between 1975 and 1976"),
        ({"dateval": [20, 4, 1975, False], "text": "20 April 1975"}, "1975"),
        ({"dateval": [0, 0, 0, False], "text": "Ostern in Kassel"}, "[Living]"),
        ({"dateval": [20, 4, 0, False]}, "[Living]"),
        ({}, "[Living]"),
    ],
)
def test_year_only_date(date, shown):
    from gramps_mcp.handlers.date_handler import format_date

    assert format_date(privacy.year_only_date(date)) == shown


async def test_old_person_without_death_event_is_not_redacted(leak_db):
    """The birth year must be found even when the person arrives unextended."""
    family = await details.get_family_tool({"gramps_id": "F0020"})
    assert "Opa Uralt" in family[0].text
    listed = await basic.find_type_tool({"type": "family", "gql": 'gramps_id="F0020"'})
    assert "Opa Uralt" in listed[0].text


async def test_split_person_does_not_print_restored_name(leak_db):
    ids = {"winner_id": "I0012", "loser_id": "I0003"}
    merged = await merge_persons.merge_persons_tool({**ids, "dry_run": False})
    assert not _leaks(merged[0].text), merged[0].text
    text = (await merge_persons.split_person_tool({"gramps_id": "I0012"}))[0].text
    assert "Restored: I0003" in text
    assert not _leaks(text), text


async def test_merge_events_keeps_stored_data_intact(leak_db):
    """Redaction is display-only: writes must never store redacted values."""
    args = {"winner_id": "E0003", "loser_id": "E0013", "dry_run": False}
    await details.merge_events_tool(args)
    conn = sqlite3.connect(leak_db)
    event = conn.execute(
        "SELECT json_data FROM event WHERE handle='h_ev_birth_jane'"
    ).fetchone()[0]
    person = conn.execute(
        "SELECT json_data FROM person WHERE handle='h_pe_jane'"
    ).fetchone()[0]
    conn.close()
    assert json.loads(event)["date"]["dateval"][2] == 1952
    assert json.loads(person)["primary_name"]["first_name"] == "Jane"


async def test_owner_index_follows_database_writes(leak_db):
    """The cached index must notice own writes and those of other processes."""
    from gramps_mcp.client import get_client

    local = privacy.LocalPrivacy(get_client()._db._conn)
    assert local.event_private("h_ev_birth_jane") is True
    assert local.event_private("h_ev_birth_john") is False
    other = sqlite3.connect(leak_db)
    with other:
        _update(other, "person", "h_pe_child",
                event_ref_list=[_eref("h_ev_birth_john")], birth_ref_index=-1)
    other.close()
    assert local.event_private("h_ev_birth_john") is True
    with local._conn:
        _update(local._conn, "person", "h_pe_child", event_ref_list=[])
    assert local.event_private("h_ev_birth_john") is False


class _WebStub:
    """Answers like Gramps Web: records requests and returns canned responses."""

    def __init__(self, responses):
        self.responses = responses
        self.calls = []

    async def make_api_call(self, api_call, params=None, tree_id="", **url_params):
        self.calls.append((api_call, params))
        result = self.responses[api_call]
        if isinstance(result, Exception):
            raise result
        return result

    async def close(self):
        """Nothing to release."""


@pytest.mark.parametrize("living", [True, False])
async def test_web_living_endpoint_response_is_understood(living):
    """Gramps Web answers {"living": bool} on /api/living/<handle>."""
    client = _WebStub({ApiCalls.GET_LIVING: {"living": living}})
    assert await privacy.is_living({"handle": "x"}, client, "t") is living


async def test_web_event_lookup_failure_hides_the_event(monkeypatch):
    monkeypatch.setenv("GRAMPS_PRIVACY_MODE", "true")
    client = _WebStub({ApiCalls.GET_EVENT: RuntimeError("offline")})
    event = {"handle": "e", "date": {"dateval": [1, 1, 1980, False]}}
    shown = await privacy.PrivacyFilter(client, "t").event(event)
    assert "1980" not in str(shown)


class _WebPeopleStub(_WebStub):
    """Web stub in which only the persons in ALIVE are living."""

    ALIVE = ("alive", "Jane")

    async def make_api_call(self, api_call, params=None, tree_id="", **url_params):
        if api_call == ApiCalls.GET_LIVING:
            return {"living": url_params["handle"] in self.ALIVE}
        if api_call == ApiCalls.GET_PEOPLE:
            return [{"handle": params["gramps_id"]}]
        return await super().make_api_call(api_call, params, tree_id, **url_params)


@pytest.mark.parametrize(
    "roles,hidden",
    [
        ({"alive": "Primary"}, True),
        ({"alive": "Witness", "dead": "Primary"}, False),
        # Nobody has a principal role: any living participant counts
        ({"alive": "Kind", "dead": "Zeuge"}, True),
        ({"dead": "Kind"}, False),
    ],
)
async def test_web_event_is_private_only_for_its_principals(monkeypatch, roles, hidden):
    monkeypatch.setenv("GRAMPS_PRIVACY_MODE", "true")
    people = [
        {"handle": handle, "event_ref_list": [{"ref": "e", "role": role}]}
        for handle, role in roles.items()
    ]
    client = _WebPeopleStub(
        {ApiCalls.GET_EVENT: {"extended": {"backlinks": {"person": people}}}}
    )
    event = {"handle": "e", "date": {"dateval": [1, 1, 1980, False]}}
    shown = await privacy.PrivacyFilter(client, "t").event(event)
    assert ("1980" not in str(shown)) is hidden


async def test_web_family_timeline_marks_every_member_as_self(monkeypatch):
    """Gramps Web sets relationship 'self' for all members of a family."""
    monkeypatch.setenv("GRAMPS_PRIVACY_MODE", "true")
    client = _WebPeopleStub({ApiCalls.GET_EVENT: {}})
    items = [
        {"handle": "e", "role": role, "date": "1952", "gramps_id": "E1",
         "person": {"relationship": "self", "gramps_id": who, "name_given": who}}
        for who in ("Jane", "John")
        for role in ("Primary", "Family")
    ]
    family = await privacy.PrivacyFilter(client, "t").timeline(items)
    assert "Jane" not in {i["person"]["name_given"] for i in family}
    assert [i["person"]["name_given"] for i in family].count("John") == 2
    own = await privacy.PrivacyFilter(client, "t").timeline(items[2:], "John")
    assert len(own) == 2


async def test_web_family_event_and_note_of_living_couple(monkeypatch):
    monkeypatch.setenv("GRAMPS_PRIVACY_MODE", "true")
    family = {"father_handle": "f", "event_ref_list": [{"ref": "e", "role": "Family"}]}
    backlinks = {"extended": {"backlinks": {"family": [family]}}}
    client = _WebStub({
        ApiCalls.GET_EVENT: backlinks,
        ApiCalls.GET_NOTE: backlinks,
        ApiCalls.GET_LIVING: {"living": True},
    })
    shown = privacy.PrivacyFilter(client, "t")
    assert (await shown.event({"handle": "e", "place": "x"}))["place"] == ""
    assert await shown.note_hidden("n") is True


async def test_web_shared_event_shows_only_the_year(monkeypatch):
    monkeypatch.setenv("GRAMPS_PRIVACY_MODE", "true")
    family = {
        "father_handle": "dead", "mother_handle": "alive",
        "event_ref_list": [{"ref": "e", "role": "Family"}],
    }
    event = {
        "handle": "e", "place": "x",
        "date": {"dateval": [20, 4, 1975, False], "sortval": 2442523},
        "extended": {"backlinks": {"family": [family]}},
    }

    class _Couple(_WebStub):
        async def make_api_call(self, api_call, params=None, tree_id="", **url):
            if api_call == ApiCalls.GET_LIVING:
                return {"living": url["handle"] == "alive"}
            return await super().make_api_call(api_call, params, tree_id, **url)

    shown = privacy.PrivacyFilter(_Couple({ApiCalls.GET_EVENT: event}), "t")
    result = await shown.event(event)
    assert result["date"]["dateval"] == [0, 0, 1975, False]
    assert "sortval" not in result["date"]
    assert result["place"] == ""
    item = {"handle": "e", "role": "Family", "date": "1975-04-20", "place": {"a": 1}}
    timeline = await shown.timeline([item])
    assert (timeline[0]["date"], timeline[0]["place"]) == ("1975", {})


async def test_xml_backend_redacts_too(tmp_path, monkeypatch, gpkg_path):
    """The read-only XML backend takes a separate lookup path."""
    from gramps_mcp.direct_client import GrampsDirectClient

    monkeypatch.setenv("GRAMPS_PRIVACY_MODE", "true")
    client = GrampsDirectClient(gpkg_path)
    shown = privacy.PrivacyFilter(client, "t")
    checked = 0
    for person in client._db.all("person"):
        if not await shown.living(person):
            continue
        for ref in person["event_ref_list"]:
            event = client._db.get("event", ref["ref"])
            assert (await shown.event(event))["date"] == {"text": privacy.LIVING}
            checked += 1
    assert checked


@pytest.mark.parametrize("mode,expected", [("true", "3"), ("false", None)])
def test_web_report_options_replace_living_names(monkeypatch, mode, expected):
    monkeypatch.setenv("GRAMPS_PRIVACY_MODE", mode)
    assert privacy.report_privacy_options().get("living_people") == expected


async def test_living_persons_birth_with_custom_role_is_hidden(leak_db):
    role = {"value": 0, "string": "Kind"}
    conn = sqlite3.connect(leak_db)
    with conn:
        ref = {**_eref("h_ev_birth_jane"), "role": {"_class": "EventRoleType", **role}}
        _update(conn, "person", "h_pe_jane", event_ref_list=[ref])
        # Deceased mother as the main person of her living child's birth
        _update(conn, "person", "h_pe_old",
                event_ref_list=[_eref("h_ev_birth_old"), _eref("h_ev_birth_jane")])
    conn.close()
    text = (await details.get_event_tool({"gramps_id": "E0003"}))[0].text
    assert not _leaks(text), text


@pytest.mark.parametrize(
    "field,item",
    [
        ("address_list", {"_class": "Address"}),
        ("alternate_names", _name("Jane", "Geheim")),
        ("attribute_list", {"_class": "Attribute"}),
        ("media_list", {"_class": "MediaRef", "ref": "h_me_photo"}),
    ],
)
async def test_note_on_nested_data_of_living_person_is_hidden(leak_db, field, item):
    conn = sqlite3.connect(leak_db)
    with conn:
        _update(conn, "person", "h_pe_jane", note_list=[],
                **{field: [{**item, "note_list": ["h_no_jane"]}]})
    conn.close()
    text = (await details.get_note_tool({"gramps_id": "N0009"}))[0].text
    assert "[Living]" in text and not _leaks(text), text


async def test_unreadable_row_does_not_hide_everything(leak_db):
    conn = sqlite3.connect(leak_db)
    with conn:
        conn.execute("UPDATE person SET json_data='{broken' WHERE handle='h_pe_child'")
    conn.close()
    from gramps_mcp.client import get_client

    local = privacy.LocalPrivacy(get_client()._db._conn)
    assert local.event_private("h_ev_death_john") is False
    assert local.event_private("h_ev_birth_jane") is True
    # Without a readable owner the event or note may be a living person's
    assert local.event_private("h_ev_birth_child") is True
    # A partner who cannot be read may be living
    assert local.family_living({"father_handle": "h_pe_child"}) is True


async def test_note_of_unreadable_person_is_hidden(leak_db):
    conn = sqlite3.connect(leak_db)
    with conn:
        conn.execute("UPDATE person SET json_data='{broken' WHERE handle='h_pe_jane'")
    conn.close()
    from gramps_mcp.client import get_client

    local = privacy.LocalPrivacy(get_client()._db._conn)
    assert local.note_private("h_no_jane") is True
    assert local.event_private("h_ev_birth_jane") is True
    assert local.note_private("h_no_john") is False


async def test_living_father_does_not_hide_birth_of_deceased_child(leak_db):
    """Old data: birth_ref_index can point to a birth with the role Father."""
    father = {**_eref("h_ev_birth_john", role_val=11)}
    conn = sqlite3.connect(leak_db)
    with conn:
        _update(conn, "person", "h_pe_child",
                event_ref_list=[father], birth_ref_index=0)
    conn.close()
    text = (await details.get_event_tool({"gramps_id": "E0001"}))[0].text
    assert "15 June 1950" in text


async def test_informant_of_a_death_stays_living(leak_db):
    """A linked death counts only for the person who died."""
    conn = sqlite3.connect(leak_db)
    refs = [_eref("h_ev_birth_jane"), _eref("h_ev_death_john", role_val=9)]
    with conn:
        _update(conn, "person", "h_pe_jane", event_ref_list=refs, death_ref_index=1)
    conn.close()
    for case in ("get_person_living", "find_person", "ancestors", "get_event"):
        tool, args = CASES[case]
        text = (await tool(dict(args)))[0].text
        assert not _leaks(text), text


async def test_add_event_with_other_role_does_not_set_the_indices(leak_db):
    from gramps_mcp.client import get_client

    get_client()
    await link_edit.add_event_to_person_tool(
        person_handle="h_pe_jane", event_handle="h_ev_death_john", role="Informant"
    )
    conn = sqlite3.connect(leak_db)
    data = json.loads(conn.execute(
        "SELECT json_data FROM person WHERE handle='h_pe_jane'"
    ).fetchone()[0])
    conn.close()
    assert "h_ev_death_john" in [r["ref"] for r in data["event_ref_list"]]
    assert (data["birth_ref_index"], data["death_ref_index"]) == (0, -1)


async def test_wrong_death_index_does_not_change_the_living_status(leak_db):
    """The stored positions can be stale; the events themselves decide."""
    conn = sqlite3.connect(leak_db)
    with conn:
        _update(conn, "person", "h_pe_jane", death_ref_index=7)
        _update(conn, "person", "h_pe_john", death_ref_index=-1)
    conn.close()
    from gramps_mcp.client import get_client

    local = privacy.LocalPrivacy(get_client()._db._conn)
    assert local.person_living(local.get("person", "h_pe_jane")) is True
    assert local.person_living(local.get("person", "h_pe_john")) is False


@pytest.mark.parametrize("twice", [True, False])
@pytest.mark.parametrize("cited,unsourced", [(True, False), (False, True)])
async def test_hidden_citations_do_not_make_a_biography_unsourced(
    leak_db, cited, unsourced, twice
):
    conn = sqlite3.connect(leak_db)
    with conn:
        if twice:
            _update(conn, "person", "h_pe_john", family_list=["h_fa_smith", "h_fa_two"])
        for handle in ("h_ev_birth_john", "h_ev_death_john"):
            _update(conn, "event", handle, citation_list=["h_ci_birth"])
        _update(conn, "event", "h_ev_marriage",
                citation_list=["h_ci_birth"] if cited else [])
    conn.close()
    text = (await prepare_biography_tool({"gramps_id": "I0001"}))[0].text
    assert "He married [Living] in 1975." in text
    assert ("{{Unsourced}}" in text) is unsourced, text


@pytest.mark.parametrize("role", [{"value": 14, "string": ""}, {"value": 0, "string": "Kind"}])
@pytest.mark.parametrize("index", [0, -1])
async def test_birth_counts_as_own_without_the_stored_index(leak_db, role, index):
    """Writes set birth_ref_index only for the role Primary."""
    ref = {**_eref("h_ev_birth_jane"), "role": {"_class": "EventRoleType", **role}}
    conn = sqlite3.connect(leak_db)
    with conn:
        _update(conn, "person", "h_pe_jane",
                event_ref_list=[ref], birth_ref_index=index)
        _update(conn, "person", "h_pe_old",
                event_ref_list=[_eref("h_ev_birth_old"), _eref("h_ev_birth_jane")])
    conn.close()
    text = (await details.get_event_tool({"gramps_id": "E0003"}))[0].text
    assert not _leaks(text), text


async def test_web_birth_with_child_role_is_hidden(monkeypatch):
    monkeypatch.setenv("GRAMPS_PRIVACY_MODE", "true")
    people = [
        {"handle": handle, "event_ref_list": [{"ref": "e", "role": role}]}
        for handle, role in (("alive", "Child"), ("dead", "Primary"))
    ]
    event = {"handle": "e", "type": "Birth", "place": "x",
             "extended": {"backlinks": {"person": people}}}
    client = _WebPeopleStub({ApiCalls.GET_EVENT: event})
    shown = privacy.PrivacyFilter(client, "t")
    assert (await shown.event(event))["place"] == ""


async def test_damaged_record_hides_only_what_may_be_private(leak_db):
    """Notes of sources stay visible, shared events with the damaged one do not."""
    conn = sqlite3.connect(leak_db)
    with conn:
        _clone(conn, "note", "h_no_john", "h_no_source", "N0010")
        _update(conn, "source", "h_so_civil", note_list=["h_no_source"])
        # Jane shares John's death event, then her record gets damaged
        _update(conn, "person", "h_pe_jane", event_ref_list=[_eref("h_ev_birth_john")])
        conn.execute(
            "UPDATE person SET json_data=json_data || '}' WHERE handle='h_pe_jane'"
        )
    conn.close()
    from gramps_mcp.client import get_client

    local = privacy.LocalPrivacy(get_client()._db._conn)
    assert local.note_private("h_no_source") is False
    assert local.note_private("h_no_jane") is True
    assert local.event_private("h_ev_birth_john") is True
    assert local.event_private("h_ev_death_john") is False


def _birth(handle, role, year):
    event = {"type": "Birth", "date": {"dateval": [0, 0, year, False]}}
    return {"ref": handle, "role": role}, event


@pytest.mark.parametrize(
    "births,year",
    [
        ([("Child", 1800)], 1800),
        # A custom role may mean midwife: no proof of the person's own age
        ([("Hebamme", 1800)], None),
        ([("Hebamme", 1800), ("Child", 1960)], 1960),
        ([("Hebamme", 1915), ("Primary", 1890)], 1890),
        ([("Father", 1800)], None),
    ],
)
def test_birth_year_comes_from_the_own_birth(births, year):
    pairs = [_birth(f"e{i}", *birth) for i, birth in enumerate(births)]
    events = {ref["ref"]: event for ref, event in pairs}
    person = {"birth_ref_index": -1, "event_ref_list": [ref for ref, _ in pairs]}
    assert privacy._extract_birth_year(person, events.get) == year


def test_stale_birth_index_is_ignored():
    events = {"e": {"type": "Residence", "date": {"dateval": [0, 0, 1890, False]}}}
    person = {"birth_ref_index": 0, "event_ref_list": [{"ref": "e", "role": "Primary"}]}
    assert privacy._extract_birth_year(person, events.get) is None
    assert privacy._is_living_local(person, events.get) is True


def _local():
    """LocalPrivacy on the database that the current test has prepared."""
    from gramps_mcp.client import get_client

    return privacy.LocalPrivacy(get_client()._db._conn)


async def test_damaged_record_keeps_shared_note_of_living_person_hidden(leak_db):
    """A source with the same note must not make the note visible."""
    conn = sqlite3.connect(leak_db)
    with conn:
        _update(conn, "source", "h_so_civil", note_list=["h_no_jane"])
        conn.execute("UPDATE person SET json_data='{broken' WHERE handle='h_pe_child'")
    assert _local().note_private("h_no_jane") is True
    _reset_client_singletons()
    # The same if Jane's own record is the damaged one
    with conn:
        conn.execute(
            "UPDATE person SET json_data=json_data || '}' WHERE handle='h_pe_jane'"
        )
    conn.close()
    assert _local().note_private("h_no_jane") is True


async def test_living_midwife_does_not_hide_a_birth(leak_db):
    midwife = {**_eref("h_ev_birth_john"),
               "role": {"_class": "EventRoleType", "value": 0, "string": "Hebamme"}}
    conn = sqlite3.connect(leak_db)
    with conn:
        _update(conn, "person", "h_pe_jane",
                event_ref_list=[_eref("h_ev_birth_jane"), midwife])
    conn.close()
    assert _local().event_private("h_ev_birth_john") is False
    assert _local().event_private("h_ev_birth_jane") is True


@pytest.mark.parametrize("content", ["null", "[]", "5", None])
async def test_record_without_an_object_does_not_break_the_checks(leak_db, content):
    conn = sqlite3.connect(leak_db)
    with conn:
        try:
            conn.execute(
                "UPDATE person SET json_data=? WHERE handle='h_pe_child'", (content,)
            )
        except sqlite3.IntegrityError:
            pytest.skip("column does not allow NULL")
    conn.close()
    local = _local()
    assert local.event_private("h_ev_death_john") is False
    assert local.event_private("h_ev_birth_jane") is True
    assert local.note_private("h_no_john") is False
    assert local.family_living({"father_handle": "h_pe_child"}) is True


@pytest.mark.parametrize("answer", [{}, {"extended": {}}, None, {"extended": None}])
async def test_web_answer_without_backlinks_hides_event_and_note(monkeypatch, answer):
    monkeypatch.setenv("GRAMPS_PRIVACY_MODE", "true")
    client = _WebStub({ApiCalls.GET_EVENT: answer, ApiCalls.GET_NOTE: answer})
    shown = privacy.PrivacyFilter(client, "t")
    assert (await shown.event({"handle": "e", "place": "x"}))["place"] == ""
    assert await shown.note_hidden("n") is True


async def test_web_object_without_references_stays_visible(monkeypatch):
    monkeypatch.setenv("GRAMPS_PRIVACY_MODE", "true")
    answer = {"extended": {"backlinks": {}}}
    client = _WebStub({ApiCalls.GET_EVENT: answer, ApiCalls.GET_NOTE: answer})
    shown = privacy.PrivacyFilter(client, "t")
    assert (await shown.event({"handle": "e", "place": "x"}))["place"] == "x"
    assert await shown.note_hidden("n") is False


# ---------------------------------------------------------------------------
# Living status from family evidence (issue #59, part 2)
# ---------------------------------------------------------------------------


@pytest.fixture
def undated_father(leak_db):
    """Otto (I0030) has no events; his child Opa Uralt was born in 1800."""
    conn = sqlite3.connect(leak_db)
    with conn:
        _clone(conn, "person", "h_pe_old", "h_pe_undated", "I0030",
               primary_name=_name("Otto", "Undatiert"), event_ref_list=[],
               birth_ref_index=-1, family_list=["h_fa_undated"],
               parent_family_list=[])
        _clone(conn, "family", "h_fa_old", "h_fa_undated", "F0030",
               father_handle="h_pe_undated", child_ref_list=[_cref("h_pe_old")])
        _update(conn, "person", "h_pe_old", parent_family_list=["h_fa_undated"])
    conn.close()
    return leak_db


async def test_relative_evidence_clears_a_person(undated_father):
    text = (await details.get_family_tool({"gramps_id": "F0030"}))[0].text
    assert "Otto Undatiert" in text


async def test_reports_agree_with_get_person(undated_father):
    """The reports used to run a living check of their own."""
    down = await analysis.get_descendants_tool({"gramps_id": "I0030"})
    up = await analysis.get_ancestors_tool({"gramps_id": "I0020"})
    assert "Otto Undatiert" in down[0].text
    assert "Otto Undatiert" in up[0].text


async def test_status_follows_a_write(undated_father):
    local = _local()
    otto = {"handle": "h_pe_undated", "event_ref_list": []}
    assert local.person_living(otto) is False
    other = sqlite3.connect(undated_father)
    with other:
        _update(other, "family", "h_fa_undated", child_ref_list=[])
    other.close()
    assert local.person_living(otto) is True


async def test_person_missing_from_the_index_stays_living(leak_db):
    assert _local().person_living({"handle": "gone"}) is True


def test_xml_index_is_built_once(gpkg_path):
    """is_living asks for a new LocalPrivacy per person."""
    from gramps_mcp.direct_client import GrampsDirectClient

    client = GrampsDirectClient(gpkg_path)
    index = privacy._local_privacy(client)._index()
    assert privacy._local_privacy(client)._index() is index
    assert client._db.privacy()._index() is index


def test_xml_evidence_clears_a_person():
    from gramps_mcp._gramps_db import GrampsXmlDB

    person = {
        "handle": "p", "birth_ref_index": -1, "death_ref_index": -1,
        "event_ref_list": [{"ref": "e", "role": "Primary"}],
    }
    event = {
        "handle": "e", "type": "Occupation", "date": {"dateval": [0, 0, 1800, False]},
    }
    db = GrampsXmlDB("test", {"p": person}, {}, {"e": event}, {}, {}, {}, {}, {}, {})
    assert db.privacy().person_living(person) is False

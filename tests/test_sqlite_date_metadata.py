"""SQLite read-then-write must retain complete Gramps date metadata (issue #62)."""

import json

import pytest
from conftest_sqlite import write_fixture_db

from gramps_mcp.models.api_calls import ApiCalls
from gramps_mcp.sqlite_client import GrampsSqliteClient


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "obj_type,create_call,get_call,update_call",
    [
        ("event", ApiCalls.POST_EVENTS, ApiCalls.GET_EVENT, ApiCalls.PUT_EVENT),
        ("place", ApiCalls.POST_PLACES, ApiCalls.GET_PLACE, ApiCalls.PUT_PLACE),
    ],
)
async def test_date_metadata_survives_read_then_write(
    tmp_path, obj_type, create_call, get_call, update_call
):
    """Updating a retrieved record must not reset its stored date metadata."""
    date = {
        "dateval": [1, 2, 1700, False],
        "calendar": 1,
        "modifier": 0,
        "quality": 1,
        "string": "",
        "sortval": 2342041,
        "newyear": 2,
        "format": "DD/MM/YYYY",
    }
    db_path = tmp_path / "sqlite.db"
    write_fixture_db(db_path)
    client = GrampsSqliteClient(str(db_path))
    try:
        value = (
            {"date": date}
            if obj_type == "event"
            else {"name": {"value": "Historical name", "date": date}}
        )
        created = await client.make_api_call(create_call, params=value)
        handle = created["handle"]
        # Inspect persisted JSON because API normalization can hide a lost field.
        before = client._db._conn.execute(
            f"SELECT json_data FROM {obj_type} WHERE handle=?", (handle,)
        ).fetchone()[0]
        retrieved = await client.make_api_call(get_call, handle=handle)
        edit_field = "description" if obj_type == "event" else "code"
        retrieved[edit_field] = "Updated"
        await client.make_api_call(update_call, params=retrieved, handle=handle)
        after = client._db._conn.execute(
            f"SELECT json_data FROM {obj_type} WHERE handle=?", (handle,)
        ).fetchone()[0]
        before_date = json.loads(before)
        after_date = json.loads(after)
        assert after_date[edit_field] == "Updated"
        if obj_type == "place":
            before_date = before_date["name"]
            after_date = after_date["name"]
        assert after_date["date"] == before_date["date"]
    finally:
        client._db.close()

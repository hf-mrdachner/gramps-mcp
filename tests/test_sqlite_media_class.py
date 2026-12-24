"""
Regression test for the class name stored with new media objects (issue #69).

Gramps looks up ``_class`` in ``gramps.gen.lib`` when it loads a record. The
class there is ``Media``; ``MediaObject`` does not exist and raises a KeyError.
"""

import asyncio
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from conftest_sqlite import write_fixture_db

from gramps_mcp.models.api_calls import ApiCalls
from gramps_mcp.sqlite_client import GrampsSqliteClient


def test_new_media_is_stored_with_gramps_class_name(tmp_path: Path) -> None:
    """A media object created through the client is stored as ``Media``."""
    db_path = tmp_path / "sqlite.db"
    write_fixture_db(db_path)

    async def create_media() -> str:
        """Create a media object and return its handle."""
        client = GrampsSqliteClient(str(db_path))
        try:
            created = await client.make_api_call(
                ApiCalls.POST_MEDIA,
                params={"path": "/photos/new.jpg", "mime": "image/jpeg"},
            )
            return created["handle"]
        finally:
            client._db.close()

    handle = asyncio.run(create_media())

    # Reason: read the raw column, because the client strips _class on reads.
    with closing(sqlite3.connect(db_path)) as conn:
        row = conn.execute(
            "SELECT json_data FROM media WHERE handle = ?", (handle,)
        ).fetchone()
    stored = json.loads(row[0])

    assert stored["path"] == "/photos/new.jpg"
    assert stored["_class"] == "Media"

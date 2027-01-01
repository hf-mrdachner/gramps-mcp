"""
Shared pytest fixtures for Gramps MCP tests.

The direct-client tests use a synthetic .gpkg file generated in memory from
a known XML fixture — no private genealogical data, no external server needed.
"""

import gzip
import io
import tarfile

import pytest

# ---------------------------------------------------------------------------
# Minimal Gramps XML fixture
# ---------------------------------------------------------------------------
# Covers all fields parsed by GrampsDirectClient:
#   - person: gender, name (first/surname/suffix/call/nick), eventref, parentin,
#             childof, noteref, citationref, mediaref, url
#   - event: type, dateval, daterange, datespan, place, description
#   - family: rel, father, mother, childref, eventref, noteref
#   - placeobj: ptitle, pname, placeref, url, noteref
#   - source: stitle, sauthor, spubinfo, sabbrev
#   - citation: dateval, page, confidence, sourceref, noteref
#   - note: text, type
#   - object (media): file (src, mime, description)
#   - repository: rname, type, url
#
# NOT YET PARSED (DTD fields, future work):
#   tagref, srcattribute, coord, familynick, group_as
#
# Attributes, associations, LDS ordinances and all nested note and citation
# references are covered by test_nested_references.py.
#
# The Test family (Testor & Testiane von Test, Baumallee 12, Testhausen)
# serves as the canonical TDD fixture for address parsing and sibling queries.

FIXTURE_XML = """\
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE database PUBLIC "-//GRAMPS//DTD GRAMPS XML 1.7.1//EN"
"http://gramps-project.org/xml/1.7.1/grampsxml.dtd">
<database xmlns="http://gramps-project.org/xml/1.7.1/">
  <header>
    <created date="2024-01-01" version="5.2.0"/>
    <researcher/>
  </header>

  <events>
    <event id="E0001" handle="h_ev_birth_john" change="0">
      <type>Birth</type>
      <dateval val="1950-06-15"/>
      <place hlink="h_pl_berlin"/>
    </event>
    <event id="E0002" handle="h_ev_death_john" change="0">
      <type>Death</type>
      <dateval val="2020-03-01" type="about" quality="estimated"/>
      <place hlink="h_pl_hamburg"/>
    </event>
    <event id="E0003" handle="h_ev_birth_jane" change="0">
      <type>Birth</type>
      <dateval val="1952-11-30"/>
    </event>
    <event id="E0004" handle="h_ev_marriage" change="0">
      <type>Marriage</type>
      <dateval val="1975-04-20"/>
      <place hlink="h_pl_berlin"/>
    </event>
    <event id="E0005" handle="h_ev_birth_child" change="0">
      <type>Birth</type>
      <daterange start="1976-01-01" stop="1976-12-31" quality="estimated"/>
    </event>
    <event id="E0006" handle="h_ev_residence" change="0">
      <type>Residence</type>
      <datespan start="1980-01-01" stop="2000-12-31"/>
      <description>Lived in Hamburg</description>
    </event>
    <event id="E0007" handle="h_ev_textdate" change="0">
      <type>Census</type>
      <datestr val="Michaelmas 1901"/>
    </event>
    <event id="E0008" handle="h_ev_birth_testor" change="0">
      <type>Birth</type>
      <dateval val="1980-03-15"/>
    </event>
    <event id="E0009" handle="h_ev_birth_testiane" change="0">
      <type>Birth</type>
      <dateval val="1982-07-22"/>
    </event>
  </events>

  <people>
    <person id="I0001" handle="h_pe_john" change="0">
      <gender>M</gender>
      <name type="Birth Name">
        <first>John Robert</first>
        <surname>Smith</surname>
        <suffix>Jr.</suffix>
        <call>Rob</call>
        <nick>Bobby</nick>
        <title>Dr.</title>
      </name>
      <eventref hlink="h_ev_birth_john" role="Primary"/>
      <eventref hlink="h_ev_death_john" role="Primary"/>
      <parentin hlink="h_fa_smith"/>
      <noteref hlink="h_no_john"/>
      <citationref hlink="h_ci_birth"/>
      <objref hlink="h_me_photo"/>
      <url href="https://example.com/john" description="Homepage" type="Web Home"/>
    </person>
    <person id="I0002" handle="h_pe_jane" change="0">
      <gender>F</gender>
      <name type="Birth Name">
        <first>Jane</first>
        <surname>Doe</surname>
      </name>
      <eventref hlink="h_ev_birth_jane" role="Primary"/>
      <parentin hlink="h_fa_smith"/>
    </person>
    <person id="I0003" handle="h_pe_child" change="0">
      <gender>M</gender>
      <name type="Birth Name">
        <first>James</first>
        <surname>Smith</surname>
      </name>
      <eventref hlink="h_ev_birth_child" role="Primary"/>
      <childof hlink="h_fa_smith"/>
    </person>
    <person id="I0004" handle="h_pe_unknown" change="0">
      <gender>U</gender>
      <name type="Birth Name">
        <first/>
        <surname>Unknown</surname>
      </name>
    </person>
    <person id="I0005" handle="h_pe_testor" change="0">
      <gender>M</gender>
      <name type="Birth Name">
        <first>Testor</first>
        <surname>von Test</surname>
      </name>
      <eventref hlink="h_ev_birth_testor" role="Primary"/>
      <childof hlink="h_fa_test"/>
      <address>
        <street>Baumallee 12</street>
        <city>Testhausen</city>
      </address>
    </person>
    <person id="I0006" handle="h_pe_testiane" change="0">
      <gender>F</gender>
      <name type="Birth Name">
        <first>Testiane</first>
        <surname>von Test</surname>
      </name>
      <eventref hlink="h_ev_birth_testiane" role="Primary"/>
      <childof hlink="h_fa_test"/>
      <address>
        <street>Baumallee 12</street>
        <city>Testhausen</city>
      </address>
    </person>
  </people>

  <families>
    <family id="F0001" handle="h_fa_smith" change="0">
      <rel type="Married"/>
      <father hlink="h_pe_john"/>
      <mother hlink="h_pe_jane"/>
      <eventref hlink="h_ev_marriage" role="Family"/>
      <childref hlink="h_pe_child" frel="Birth" mrel="Birth"/>
      <noteref hlink="h_no_john"/>
    </family>
    <family id="F0002" handle="h_fa_test" change="0">
      <rel type="Unknown"/>
      <childref hlink="h_pe_testor" frel="Birth" mrel="Birth"/>
      <childref hlink="h_pe_testiane" frel="Birth" mrel="Birth"/>
    </family>
  </families>

  <citations>
    <citation id="C0001" handle="h_ci_birth" change="0">
      <dateval val="2024-01-15"/>
      <page>Certificate No. 12345</page>
      <confidence>2</confidence>
      <noteref hlink="h_no_john"/>
      <sourceref hlink="h_so_civil"/>
    </citation>
  </citations>

  <sources>
    <source id="S0001" handle="h_so_civil" change="0">
      <stitle>Civil Records Office</stitle>
      <sauthor>State Archive</sauthor>
      <spubinfo>Berlin, 1950</spubinfo>
      <sabbrev>CRO</sabbrev>
      <reporef hlink="h_re_archive" callno="Vol. 3" medium="Book"/>
      <objref hlink="h_me_photo"/>
    </source>
  </sources>

  <places>
    <placeobj id="P0001" handle="h_pl_berlin" change="0" type="City">
      <ptitle>Berlin, Germany</ptitle>
      <pname value="Berlin"/>
      <url href="https://en.wikipedia.org/wiki/Berlin" type="Web Home"/>
    </placeobj>
    <placeobj id="P0002" handle="h_pl_hamburg" change="0" type="City">
      <ptitle>Hamburg, Germany</ptitle>
      <pname value="Hamburg"/>
      <placeref hlink="h_pl_germany"/>
    </placeobj>
    <placeobj id="P0003" handle="h_pl_germany" change="0" type="Country">
      <ptitle>Germany</ptitle>
      <pname value="Germany"/>
    </placeobj>
  </places>

  <objects>
    <object id="O0001" handle="h_me_photo" change="0">
      <file src="/photos/family.jpg" mime="image/jpeg"
            checksum="abc123def456" description="Family photo 1975"/>
    </object>
  </objects>

  <repositories>
    <repository id="R0001" handle="h_re_archive" change="0">
      <rname>State Archive Berlin</rname>
      <type>Archive</type>
      <url href="https://archive.berlin.de" type="Web Home"/>
    </repository>
  </repositories>

  <notes>
    <note id="N0001" handle="h_no_john" change="0" type="General">
      <text>John Smith was a notable person in his community.</text>
    </note>
  </notes>
</database>
"""


def _make_gpkg(xml_content: str) -> bytes:
    """Wrap XML string as a .gpkg: tar.gz archive containing gzip-compressed .gramps."""
    compressed = gzip.compress(xml_content.encode("utf-8"))
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        info = tarfile.TarInfo(name="data.gramps")
        info.size = len(compressed)
        tar.addfile(info, io.BytesIO(compressed))
    return buf.getvalue()


@pytest.fixture(scope="session")
def gpkg_path(tmp_path_factory):
    """Write the synthetic fixture to a temp file and return its path."""
    path = tmp_path_factory.mktemp("fixtures") / "test_tree.gpkg"
    path.write_bytes(_make_gpkg(FIXTURE_XML))
    return str(path)


@pytest.fixture(scope="session")
def db(gpkg_path):
    """In-memory GrampsXmlDB loaded from the fixture."""
    from gramps_mcp.direct_client import _load_gpkg
    return _load_gpkg(gpkg_path)


@pytest.fixture(scope="session")
def client(gpkg_path):
    """GrampsDirectClient connected to the fixture."""
    from gramps_mcp.direct_client import GrampsDirectClient
    return GrampsDirectClient(gpkg_path)


# ---------------------------------------------------------------------------
# SQLite fixtures  (imported from conftest_sqlite.py)
# ---------------------------------------------------------------------------

import sys, os  # noqa: E401
sys.path.insert(0, os.path.dirname(__file__))
from conftest_sqlite import (  # noqa: E402
    sqlite_conn,
    sqlite_db,
    sqlite_client,
    write_fixture_db,
)


# ---------------------------------------------------------------------------
# Backend selection for tool-level integration tests
# ---------------------------------------------------------------------------

def web_backend_enabled() -> bool:
    """
    Return True when the tests were explicitly pointed at a live Gramps Web API.

    Reason: an explicit opt-in instead of "GRAMPS_API_URL is set", because the
    test modules call load_dotenv() and these tests create records. A developer's
    .env with real credentials must never send test data to a real family tree.

    Returns:
        bool: True if GRAMPS_TEST_BACKEND is set to "web".
    """
    return os.environ.get("GRAMPS_TEST_BACKEND", "").lower() == "web"


def pytest_collection_modifyitems(config, items):
    """Skip tests marked ``webapi`` unless the Web API backend was opted into."""
    if web_backend_enabled():
        return
    skip_web = pytest.mark.skip(
        reason="needs a live Gramps Web API (set GRAMPS_TEST_BACKEND=web)"
    )
    for item in items:
        if "webapi" in item.keywords:
            item.add_marker(skip_web)


@pytest.fixture(scope="session", autouse=True)
def isolated_environment():
    """
    Keep a developer's Gramps configuration away from the tests.

    Reason: some tests that don't use ``live_backend`` still build a client from
    the environment, and would log in to a configured real instance. Runs after
    collection, so it also covers what the test modules' load_dotenv() added.
    """
    with pytest.MonkeyPatch.context() as patch:
        patch.delenv("GRAMPS_DB_PATH", raising=False)
        patch.delenv("GRAMPS_PRIVACY_MODE", raising=False)
        if not web_backend_enabled():
            for name in ("GRAMPS_API_URL", "GRAMPS_USERNAME", "GRAMPS_PASSWORD"):
                patch.delenv(name, raising=False)
        yield


def _reset_client_singletons() -> None:
    """
    Drop the cached backend client so the next get_client() re-reads the env.

    Reason: the suite imports the package under two names (``src.gramps_mcp`` and
    ``gramps_mcp``), and each module instance holds its own singleton.
    """
    for module_name in ("src.gramps_mcp.client", "gramps_mcp.client"):
        module = sys.modules.get(module_name)
        if module is not None:
            module._close_singleton()
            module._direct_client_path = ""


@pytest.fixture(scope="module")
def live_backend(tmp_path_factory):
    """
    Point the tools at a real backend for the duration of one test module.

    By default every module gets its own throwaway SQLite file seeded with the
    synthetic fixture data, so tests can chain writes without affecting others.
    GRAMPS_DB_PATH is always overridden, which also keeps a configured real
    database out of reach. With GRAMPS_TEST_BACKEND=web the configured Web API
    is used instead.

    Yields:
        str: "web", or the path of the temporary SQLite database.
    """
    with pytest.MonkeyPatch.context() as patch:
        _reset_client_singletons()
        if web_backend_enabled():
            patch.delenv("GRAMPS_DB_PATH", raising=False)
            yield "web"
        else:
            db_path = tmp_path_factory.mktemp("live_backend") / "sqlite.db"
            write_fixture_db(db_path)
            patch.setenv("GRAMPS_DB_PATH", str(db_path))
            patch.delenv("GRAMPS_API_URL", raising=False)
            yield str(db_path)
        _reset_client_singletons()

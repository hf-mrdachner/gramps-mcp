# Gramps MCP - AI-Powered Genealogy Research & Management

[![License](https://img.shields.io/badge/License-AGPL--3.0-blue)](./LICENSE) [![Python](https://img.shields.io/badge/Python-3.9+-brightgreen)](https://python.org) [![MCP](https://img.shields.io/badge/MCP-1.2.0+-orange)](https://modelcontextprotocol.io)

## Without Gramps MCP

Genealogy research with AI assistants is limited and frustrating:

- No direct access to your family tree data
- Manual data entry and research across multiple platforms
- Generic genealogy advice without context of your specific family
- No ability to automatically update or maintain your research

## With Gramps MCP

Gramps MCP provides AI assistants with direct access to your Gramps genealogy database through a comprehensive set of tools. Your AI assistant can now:

- **Smart Search**: Find people, families, events, places, and sources across your entire database
- **Data Management**: Create and update genealogy records with proper validation
- **Tree Analysis**: Trace descendants, ancestors, and family connections
- **Relationship Discovery**: Explore family connections and research gaps
- **Tree Information**: Get comprehensive tree statistics and track changes

Add Gramps MCP to your AI assistant and transform how you research family history:

```txt
Search for all descendants of John Smith born in Ireland before 1850
```

```txt
Create a new person record for Mary O'Connor with birth date 1823 in County Cork
```

```txt
Find all families missing marriage dates and suggest research priorities
```

No more manual data entry, no context switching between apps, no generic genealogy advice.

- Connect to Gramps Web, a local SQLite database, or a `.gpkg` export
- Install Gramps MCP in your AI assistant
- Start intelligent genealogy research with natural language

## Features

### 19 Genealogy Tools

#### Search & Retrieval (3 tools)
- **find_type** - Universal search for any entity type (person, family, event, place, source, citation, media, repository) using Gramps Query Language
- **find_anything** - Text search across all genealogy data (matches literal text, not logical combinations)
- **get_type** - Get comprehensive information about specific persons or families by ID

#### Data Management (9 tools)
- **create_person** - Create or update person records
- **create_family** - Create or update family units
- **create_event** - Create or update life events
- **create_place** - Create or update geographic locations
- **create_source** - Create or update source documents
- **create_citation** - Create or update citations
- **create_note** - Create or update textual notes
- **create_media** - Create or update media files
- **create_repository** - Create or update repository records

#### Analysis Tools (4 tools)
- **tree_stats** - Get tree statistics and information
- **get_descendants** - Find all descendants of a person
- **get_ancestors** - Find all ancestors of a person
- **recent_changes** - Track recent modifications to your data

#### Database Lifecycle Tools (3 tools)
- **list_databases** - Discover all Gramps trees installed on this machine
- **open_database** - Connect to a database file (auto-detects read/write vs read-only)
- **close_database** - Release the database lock so Gramps Desktop can open it

#### DNA Match Tools (SQLite backend only)
- **add_dna_match** — Record a DNA match between two persons (shared cM, relationship, segments)
- **get_dna_matches** — List all DNA matches for a person with parsed chromosome segments (one entry per DNA note)
- **update_dna_match** — Update an existing DNA match (add/replace segments or summary fields); changes the first DNA note and keeps all other notes

#### Note Link Tools (SQLite backend only)
- **add_note_to_person**, **add_note_to_family**, **add_note_to_place** — Attach an existing note, or create or update a note and attach it, without changing the other notes
- **remove_note_from_person**, **remove_note_from_family** — Detach a note without deleting it

## Installation

### Requirements

- MCP-compatible AI assistant (Claude Desktop, Cursor, Claude Code, etc.)
- **One of the three backends** (see [Direct Backends](#direct-backends-local-file-access) below):
  - **Gramps Web server** — [Setup Guide](https://www.grampsweb.org/install_setup/setup/) — full read/write via HTTP
  - **Local Gramps SQLite DB** — `grampsdb/*/sqlite.db` — full read/write, no server needed
  - **Local `.gpkg` / `.gramps` file** — read-only export, no installation needed
  - **No pre-configuration** — start the server and use `list_databases` + `open_database` at runtime

### Quick Start

1. **Get the Code and Install Dependencies**:

```bash
# Install uv (if not already installed)
curl -LsSf https://astral.sh/uv/install.sh | sh

git clone https://github.com/hf-mrdachner/gramps-mcp.git
cd gramps-mcp
uv sync
```

2. **Choose a Backend**:

```bash
cp .env.example .env
# Edit .env, see "Environment Configuration" below
```

   - Local Gramps database or `.gpkg` / `.gramps` file: set `GRAMPS_DB_PATH` and delete the
     `GRAMPS_API_URL`, `GRAMPS_USERNAME`, `GRAMPS_PASSWORD` and `GRAMPS_TREE_ID` lines, or skip
     the `.env` file and use `list_databases` + `open_database` at runtime
   - Gramps Web: set the URL, username, password and tree ID (shown under System
     Information in Gramps Web)

3. **Run the Server**:

```bash
# HTTP transport (for web-based MCP clients)
uv run python -m src.gramps_mcp.server

# Stdio transport (for CLI-based MCP clients)
uv run python -m src.gramps_mcp.server stdio
```

The HTTP server will be available at `http://localhost:8000/mcp`, while stdio runs directly in the terminal.

### Privacy Mode (living persons)

Set `GRAMPS_PRIVACY_MODE=true` to keep data of living persons away from the AI
provider. With a local database, these rules decide who counts as living, in this
order (Gramps Web uses its own estimate):

1. A death, burial or cremation event: deceased.
2. A recorded birth year: living if it is less than 120 years ago.
3. An ancestor born less than 120 years ago: living.
4. Otherwise the latest possible birth year is estimated. The person is deceased if
   their own events or marriages put it at least 120 years ago, or if their
   children or parents put it at least 140 years ago.
5. No evidence at all: living.

Years in free-text dates such as "12 Dez 1850" are used too, if the whole text is
understood as a date. For date ranges and several birth events the latest year
counts, and "after" dates count as up to 50 years later, as in Gramps.

All tools then show `[Living]` instead of the name, and hide dates and places of
that person's events. Family events such as a marriage show only
the year if one partner is living and the other deceased, and nothing if no
partner is deceased. Gramps IDs, handles, gender and family links stay visible,
except where an ID would reveal hidden data, as in the answer of `merge_places`.

Notes attached only to living persons are hidden as well. For a note on a family
only the partners count: if none of them is living (deceased or not recorded), the
note is shown, even if it is about a living child. Other free text (media
titles, citation pages, source titles, notes shared with deceased persons) is
**not** filtered. Notes attached to citations, media objects, places, sources or
repositories are shown even if only a living person uses that record.

`find_type` and `find_anything` leave out living persons, their events and their
notes, because a hit would confirm the value that was searched for. Living persons
can therefore not be found by name, but `get_type` still opens them by Gramps ID or
handle. If something was left out, the answer says that matching records exist,
without an ID, type or number, so that nobody creates a duplicate.

This notice still confirms that a match exists. A search that combines a known
Gramps ID with a guessed name or date can therefore confirm the guess. Other
records, such as families, places and citations, are always returned, so on Gramps
Web a query that follows links from them to a person can do the same.

DNA matches are pseudonymous on purpose: only the name of a living match is
replaced, while Gramps ID, shared cM, relationship and segments stay visible,
because cluster analysis needs them.

Accepted values are `true`, `1`, `yes` and `on` (off: `false`, `0`, `no`, `off` or
empty). Any other value switches privacy mode on. The status is shown by
`open_database` and in the server instructions.

### Environment Configuration

Create a `.env` file and choose **one** of the two backends:

**Web backend** (full read/write access via Gramps Web):
```bash
GRAMPS_API_URL=https://your-gramps-web-domain.com  # Without /api suffix
GRAMPS_USERNAME=your-gramps-web-username
GRAMPS_PASSWORD=your-gramps-web-password
GRAMPS_TREE_ID=your-tree-id  # System Information in Gramps Web
```

**Direct SQLite backend** (read/write, no server required — points at the live DB):
```bash
GRAMPS_DB_PATH=/path/to/grampsdb/<tree-id>/sqlite.db
```

**Direct XML backend** (read-only, no Gramps installation required):
```bash
GRAMPS_DB_PATH=/path/to/your/family-tree.gpkg  # or .gramps file
```

**No env var** — start the server without any preconfiguration and use the
``list_databases`` and ``open_database`` MCP tools to connect at runtime.
`GRAMPS_DB_PATH` takes precedence over web backend variables when both are set.

## MCP Client Configuration

### Claude Desktop

Add to your Claude Desktop MCP configuration file (`claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "gramps": {
      "command": "uv",
      "args": ["run", "python", "-m", "src.gramps_mcp.server", "stdio"],
      "cwd": "/path/to/gramps-mcp"
    }
  }
}
```

### OpenWebUI

OpenWebUI recommends using the [mcpo proxy](https://docs.openwebui.com/openapi-servers/mcp/) to expose MCP servers as OpenAPI endpoints.

```bash
uvx mcpo --port 8000 -- uv run python -m src.gramps_mcp.server stdio
```

### Claude Code

**HTTP Transport:**
```bash
claude mcp add --transport http gramps http://localhost:8000/mcp
```

**Stdio Transport** (direct connection, more efficient):
```bash
claude mcp add --transport stdio gramps "uv run python -m src.gramps_mcp.server stdio"
```

> **Transport Choice:** Use **stdio** for better performance and direct integration with CLI tools like Claude Code. Use **HTTP** when you need the server to handle multiple clients or prefer web-based access.

### Other MCP Clients

For any other MCP client, use the HTTP transport endpoint:

```json
{
  "mcpServers": {
    "gramps": {
      "url": "http://localhost:8000/mcp"
    }
  }
}
```

## Direct Backends (Local File Access)

Both direct backends work without a running Gramps Web server, GTK,
or the `gramps` Python package.

| | SQLite backend | XML backend |
|---|---|---|
| Source | `grampsdb/*/sqlite.db` (live DB) | `.gpkg` / `.gramps` (export) |
| Writes | ✓ full read/write | ✗ read-only |
| Data freshness | always live (lazy reads) | snapshot at export time |
| Gramps lock file | ✓ respected & written | ✗ not applicable |
| Setup | `GRAMPS_DB_PATH=/path/sqlite.db` | `GRAMPS_DB_PATH=/path/tree.gpkg` |

### Zero-config discovery

Start the server with no configuration and let the agent discover everything:

```bash
uv run python -m src.gramps_mcp.server stdio
```

The agent then calls `list_databases` (auto-discovers all Gramps trees on this
machine) and `open_database` to connect.  No path, no env var, no config file.

### Lock file behaviour (SQLite only)

The SQLite backend participates in the Gramps lock protocol so Gramps Desktop
knows when the agent is active:

- **On open**: writes `gramps_mcp@hostname` to the `lock` file — Gramps Desktop
  shows *"in use by gramps_mcp@hostname — open anyway?"*
- **If locked by Gramps Desktop**: opens in **read-only mode** automatically
- **On close**: removes the lock so Gramps Desktop can open cleanly

### GQL support

Both direct backends implement the most common GQL operators:

- Property paths: `primary_name.first_name`
- Array indexing: `surname_list[0].surname`
- `.length` pseudo-property: `media_list.length > 0`
- Operators: `=` `!=` `~` `!~` `>` `>=` `<` `<=`
- Conjunctions: `and` / `or`

Unsupported pseudo-properties (`any`, `all`, `get_person`, …) are treated as
non-matching — users see fewer results rather than incorrect ones.

## Architecture

### Core Components

```
src/gramps_mcp/
|-- server.py               # MCP server with HTTP transport
|-- tools.py                # Tool registry and exports
|-- client.py               # Backend factory, open/close/list helpers
|-- direct_client.py        # XML backend — reads .gpkg/.gramps (read-only)
|-- sqlite_client.py        # SQLite backend — reads/writes live Gramps DB
|-- _gramps_parsers.py      # XML parsers: person, event, family
|-- _gramps_parsers_ext.py  # XML parsers: place, source, citation, note, media, repo
|-- _gramps_db.py           # In-memory DB from XML, BFS traversal, timelines
|-- _gramps_sqlite.py       # Type maps, LazyDict proxy, GrampsSqliteDB
|-- _gql.py                 # GQL filter engine (subset of Gramps Query Language)
|-- models.py               # Pydantic data models
|-- auth.py                 # JWT authentication
|-- config.py               # Configuration management
|-- tools/                  # Modular tool implementations
|   |-- search_basic.py
|   |-- search_details.py
|   |-- data_management.py
|   |-- database.py         # list_databases, open_database, close_database
|   `-- analysis.py
|-- handlers/               # Data formatting handlers
`-- client/                 # API client modules
```

### Technology Stack

- **MCP Python SDK**: Model Context Protocol implementation
- **FastAPI**: HTTP server for MCP transport
- **Pydantic**: Data validation and serialization
- **httpx**: Async HTTP client for API communication
- **PyJWT**: JWT token authentication
- **python-dotenv**: Environment configuration


## Usage Examples

### Basic Search Operations

```txt
Find all people with the surname "Smith" born in Ireland
```

```txt
Show me recent changes to the family tree in the last 30 days
```

### Data Creation and Updates

```txt
Create a new person record for Patrick O'Brien, born 1845 in Cork, Ireland
```

```txt
Add a marriage event for John and Mary Smith on June 15, 1870 in Boston
```

### Genealogy Analysis

```txt
Find all descendants of Margaret Kelly and show their birth locations
```


### Tree Information & Statistics

```txt
Show me statistics about my family tree - how many people, families, and events
```

```txt
What recent changes have been made to my family tree in the last week?
```

## Security

- JWT token authentication with automatic refresh
- Environment-based credential management
- Input validation using Pydantic models
- Secure HTTP transport with proper error handling
- No sensitive data exposed in tool responses


## Troubleshooting

### Common Issues

**Connection refused errors**: Ensure your Gramps Web API server is running and accessible at the configured URL.

**Authentication failures**: Verify your username and password are correct and the user has appropriate permissions.

**Tool timeout errors**: Check your network connection and consider increasing timeout values for large datasets.

### Logs

The server writes its log messages to the terminal it runs in. With stdio
transport, look in the MCP log of your client.

## License

This project is licensed under the GNU Affero General Public License v3.0 - see the [LICENSE](LICENSE) file for details.

## Related Projects

- [Gramps](https://gramps-project.org/) - Free genealogy software
- [Gramps Web API](https://github.com/gramps-project/gramps-web-api) - Web API for Gramps
- [Model Context Protocol](https://modelcontextprotocol.io/) - Standard for AI tool integration

## Contributing

We welcome contributions! Please see our [Contributing Guide](CONTRIBUTING.md) for details on:

- Setting up the development environment
- Running tests and maintaining code quality
- Submitting pull requests
- Reporting issues and requesting features

### Running the Tests

`uv run pytest` needs no configuration and no running services. Tool-level tests
run against a temporary SQLite database, and `tests/test_server.py` starts its own
server on a free port.

Tests marked `webapi` need a live Gramps Web API and are skipped by default. To run
them, set `GRAMPS_TEST_BACKEND=web` together with the `GRAMPS_API_URL`,
`GRAMPS_USERNAME` and `GRAMPS_PASSWORD` of a disposable instance, because these
tests create records. `.github/workflows/test.yml` shows the full setup.

### Community & Support

- **Bug Reports, Feature Requests & Questions**: [GitHub Issues](https://github.com/hf-mrdachner/gramps-mcp/issues)

## Acknowledgments

This project started as a fork of [cabout-me/gramps-mcp](https://github.com/cabout-me/gramps-mcp)
by Matthijs Pietrala (cabout.me). The original MCP server, its tool design and the
Gramps Web backend come from there. It is now developed independently, with a focus on
working directly with local Gramps databases. Many thanks for the groundwork!

Thanks also to:

- The Gramps Project team for creating excellent genealogy software
- Anthropic for developing the Model Context Protocol
- The genealogy research community for inspiration and feedback
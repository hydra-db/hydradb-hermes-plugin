<p align="center">
  <img src="https://raw.githubusercontent.com/hydra-db/hydradb-hermes-plugin/main/assets/icon.png" width="96" alt="HydraDB" />
</p>

# HydraDB for Hermes Agent

A [Hermes Agent](https://hermes-agent.nousresearch.com/docs/) **memory provider**
backed by [HydraDB](https://hydradb.com). Before each turn, it recalls relevant
context. After each turn, it saves the turn. It is the native way to make HydraDB
the long-term memory of Hermes (like the supermemory / retaindb / ham providers).

## How it works

Implements Hermes' `MemoryProvider` contract:

| Method | Role → HydraDB |
|---|---|
| `prefetch(query, *, session_id)` | **auto-recall**: returns the context that Hermes injects before the API call → `POST /query` over memory and knowledge (uses the server `llm_prompt`). Returns nothing when there are no results. |
| `sync_turn(user, assistant, ...)` | saves the turn (**non-blocking**): queues it for one background writer → `POST /context/ingest` (stored as knowledge) |
| `shutdown()` | Hermes calls it at session end: waits up to 10 s until the queued turns are saved. A process that exits without `shutdown()` gets the same wait at exit. |
| `is_available()` | `True` when `HYDRADB_API_KEY` and `HYDRADB_DATABASE` (or the old `HYDRADB_TENANT_ID`) are set |
| `get_config_schema()` | fields for `hermes memory setup` (API key, database, collection, search mode). All values are environment variables, so there is no `save_config()`. |
| `name` | `"hydradb"` |

Public API only (recall + knowledge ingest); no HydraDB SDK required.

## Prerequisites

- Python >= 3.10 and a Hermes Agent install
- A HydraDB account: an API key and a database ([hydradb.com](https://hydradb.com))

## Install

Use version 1.1.0 or later. Earlier versions can lose the last turn when Hermes
exits, and they do not recall memory saved by the other HydraDB plugins.

**Directory (drop-in, recommended):** copy the contents of the `hydradb_hermes/` folder
(`__init__.py`, `client.py`, `plugin.yaml`) into `~/.hermes/plugins/hydradb/`.

**Catalog:** `hermes plugins install hydradb`, then `hermes memory setup hydradb`.
This needs a Hermes release that has the `hydradb` catalog entry. Hermes installs
the commit that its catalog entry names. Today that is an older version (1.0.1),
without the fixes in 1.1.0. Use the directory install until the catalog lists
1.1.0.

**pip (entry point):** `pip install hydradb-hermes` into the same Python
environment that runs Hermes. The package registers through the
`hermes_agent.memory_providers` entry point.

Then enable it in `config.yaml` (memory providers are single-select):

```yaml
memory:
  provider: hydradb
```

Credentials come from the environment:

```bash
export HYDRADB_API_KEY="your-api-key"
export HYDRADB_DATABASE="your-database"
```

## Configuration

| Variable | Required | Purpose |
|---|---|---|
| `HYDRADB_API_KEY` | yes | HydraDB API key (secret) |
| `HYDRADB_DATABASE` | yes | database to read and write. The old name `HYDRADB_TENANT_ID` also works. |
| `HYDRADB_COLLECTION` | no | collection in the database. The old name `HYDRADB_SUB_TENANT_ID` also works. |
| `HYDRADB_SEARCH_MODE` | no | what recall searches: `both` (default), `memory`, or `knowledge` |
| `HYDRADB_BASE_URL` | no | defaults to `https://api.hydradb.com` |

## Share memory with the other HydraDB plugins

Set the same `HYDRADB_DATABASE` and `HYDRADB_COLLECTION` in each plugin.

- Hermes recalls memory and knowledge by default, so it finds what the coding
  plugins (Claude Code, Codex, Cursor, and others) save as memory.
- Hermes saves its turns as knowledge. The coding plugins search memory by
  default. To let them recall Hermes turns, set `"searchMode": "both"` in their
  configuration. The environment variable `HYDRADB_SEARCH_MODE=both` also works.

## Test

```bash
pip install -e ".[test]"
pytest
```

## MCP alternative

For pull-style recall (agent-invoked tools) instead of automatic memory, point
Hermes at the MCP server (see `hermes-mcp.snippet.json`). The provider gives
automatic recall/retain, so MCP is optional.

## License

Apache-2.0 - Copyright (c) 2026 HydraDB

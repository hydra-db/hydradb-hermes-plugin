<p align="center">
  <img src="https://raw.githubusercontent.com/hydra-db/hydradb-hermes-plugin/main/assets/icon.png" width="96" alt="HydraDB" />
</p>

# HydraDB for Hermes Agent

A [Hermes Agent](https://hermes-agent.nousresearch.com/docs/) **memory provider**
backed by [HydraDB](https://hydradb.com): relevant context is recalled before
each turn and completed turns are persisted - the proper native way to make
HydraDB Hermes' long-term memory (like the supermemory / retaindb / ham providers).

## How it works

Implements Hermes' `MemoryProvider` contract:

| Method | Role → HydraDB |
|---|---|
| `prefetch(query, *, session_id)` | **auto-recall** - returns context injected before the API call → hybrid `POST /query` (prefers server `llm_prompt`) |
| `sync_turn(user, assistant, ...)` | persist the turn (**non-blocking**, off-thread) → `POST /context/ingest` |
| `is_available()` | `bool(HYDRADB_API_KEY)` |
| `get_config_schema()` / `save_config()` | setup wizard (api key, tenant) |
| `name` | `"hydradb"` |

The provider uses the HydraDB TypeScript SDK for recall and knowledge ingestion.

## Prerequisites

- Python >= 3.10, a Hermes Agent install
- A HydraDB account: API key + tenant ID ([hydradb.com](https://hydradb.com))

## Install

**Directory (drop-in):** copy the `hydradb_hermes/` folder into
`~/.hermes/plugins/memory/hydradb/` (it contains `__init__.py` + `plugin.yaml`).

**pip (entry point):** `pip install hydradb-hermes` - registered via the
`hermes_agent.memory_providers` entry point.

Install Node.js 22 or later, then install the pinned TypeScript SDK once per user.
The three Python integrations can share this SDK install:

```bash
npm install --prefix "$HOME/.hydradb/python-plugins" --save-exact @hydradb/sdk@2.1.8
```

Version 2.1.8 keeps support for the split-layout `app_knowledge` ingest field.
The Python client uses Node to run the SDK; it does not download dependencies at runtime.

Then enable it in `config.yaml` (memory providers are single-select):

```yaml
memory:
  provider: hydradb
```

Credentials come from the environment:

```bash
export HYDRADB_API_KEY="your-api-key"
export HYDRADB_DATABASE="your-tenant-id"
```

## Test

Install the SDK as described above before running the loopback tests.

```bash
pip install -e ".[test]"
pytest
```

## MCP alternative

For pull-style recall (agent-invoked tools) instead of automatic memory, point
Hermes at the MCP server (see `hermes-mcp.snippet.json`). The provider gives
automatic recall/retain, so MCP is optional.

Add this to the `mcp_servers` block of `~/.hermes/config.yaml`:

```yaml
mcp_servers:
  hydradb:
    url: "https://mcp.hydradb.com/mcp"
    headers:
      Authorization: "Bearer ${HYDRADB_API_KEY}"
      X-HydraDB-Database: "${HYDRADB_DATABASE}"
```

The MCP server needs the `/mcp` path and the `X-HydraDB-Database` header. Without the
header, it rejects every request with `400 Missing Hydra DB database`. Hermes replaces
`${HYDRADB_API_KEY}` and `${HYDRADB_DATABASE}` with values from `~/.hermes/.env` or the
environment. Then start Hermes, or run `/reload-mcp` in an open session.

## License

Apache-2.0 - Copyright (c) 2026 HydraDB

# HydraDB memory provider for Hermes

Long-term memory for [Hermes Agent](https://hermes-agent.nousresearch.com/docs/),
backed by [HydraDB](https://hydradb.com). Context is recalled before each turn and
completed turns are persisted, over the public HydraDB API.

## How it works

Registers a `MemoryProvider`:

| Method | Role |
|---|---|
| `prefetch(query)` | recall relevant memory and knowledge before a turn via `POST /query` (uses the server `llm_prompt`). Injects nothing when there are no results. |
| `sync_turn(user, assistant)` | queue the completed turn; one background writer saves it via `POST /context/ingest` |
| `shutdown()` | at session end, wait up to 10 s until the queued turns are saved (the same wait runs at process exit) |

No tools, hooks, or middleware. The provider uses the HydraDB TypeScript SDK.

## Setup

Make sure Node.js 22 or later is available to Hermes, then install the SDK:

```bash
npm install --prefix "$HOME/.hydradb/python-plugins" --save-exact @hydradb/sdk@2.1.11
```

The plugin accepts 2.1.11 or a later 2.x version of the SDK, and 2.1.8. It refuses
2.1.9, which drops the `app_knowledge` ingest field.
Before you move an existing 2.1.8 install to 2.1.11, upgrade every HydraDB
Python plugin that shares it: older plugin releases start only with 2.1.8.

Run `hermes memory setup` and pick `hydradb`, or set the environment directly:

```bash
export HYDRADB_API_KEY="your-api-key"
export HYDRADB_DATABASE="your-database"
# optional: HYDRADB_COLLECTION, HYDRADB_SEARCH_MODE, HYDRADB_BASE_URL
```

Then enable it:

```yaml
memory:
  provider: hydradb
```

## Configuration

| Variable | Required | Purpose |
|---|---|---|
| `HYDRADB_API_KEY` | yes | HydraDB API key (secret) |
| `HYDRADB_DATABASE` | yes | database to read and write (old name `HYDRADB_TENANT_ID` also works) |
| `HYDRADB_COLLECTION` | no | collection in the database (old name `HYDRADB_SUB_TENANT_ID` also works) |
| `HYDRADB_SEARCH_MODE` | no | what recall searches: `both` (default), `memory`, or `knowledge` |
| `HYDRADB_BASE_URL` | no | defaults to `https://api.hydradb.com` |

The provider reports unavailable until `HYDRADB_API_KEY` and `HYDRADB_DATABASE`
are both set.

## License

Apache-2.0, Copyright (c) 2026 HydraDB

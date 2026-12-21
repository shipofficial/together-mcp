# Together AI MCP Server
[![Indexed on TensorBlock MCP Index](https://mcp-index.tensorblock.co/v1/servers/github-shipofficial-together-mcp-bde0911b/badge.svg)](https://www.tensorblock.co/mcp/servers/github-shipofficial-together-mcp-bde0911b)
[![shipofficial/together-mcp MCP server](https://glama.ai/mcp/servers/shipofficial/together-mcp/badges/score.svg)](https://glama.ai/mcp/servers/shipofficial/together-mcp)


> Unofficial demo server. Not affiliated with or endorsed by Together AI.

Curated [Model Context Protocol](https://modelcontextprotocol.io) server for the Together AI API: **22 task-level tools** (from 197 raw API operations), compact schemas, safety annotations on every tool, retries with backoff, and structured errors an agent can act on.

**Safe by default:** the server starts read-only. Set `TOGETHER_ENABLE_WRITES=1` to expose write tools, and additionally `TOGETHER_ENABLE_DESTRUCTIVE=1` for destructive ones.

## Tools
| Tool | Tier | What it does |
|---|---|---|
| `together_get_whoami` | read | Return the account and organization the API key belongs to |
| `together_get_billing_usage` | read | Get billed usage for a month (YYYY-MM) with optional daily or monthly granularity and pagi |
| `together_list_fine_tunes` | read | List fine-tuning jobs with status, base model, output model name and creation time. |
| `together_get_fine_tune` | read | Get one fine-tuning job by id (ft-...), with status, hyperparameters, training files and r |
| `together_list_fine_tune_events` | read | List the progress events of one fine-tuning job (queued, training steps, completed or erro |
| `together_list_fine_tune_checkpoints` | read | List the saved checkpoints of one fine-tuning job so a specific step can be deployed. |
| `together_list_files` | read | List uploaded files (training data, batch inputs and outputs) with size, purpose and proce |
| `together_get_file` | read | Get metadata for one uploaded file by id (file-...). |
| `together_list_batches` | read | List batch inference jobs with status, endpoint and progress counts. |
| `together_get_batch` | read | Get one batch job by id including status, input file id and output or error file ids. |
| `together_list_evaluations` | read | List model evaluation jobs, optionally filtered by status. |
| `together_get_evaluation_status` | read | Get the current status and results summary of one evaluation job. |
| `together_list_deployments` | read | List dedicated container deployments with status, image and replica counts. |
| `together_get_deployment` | read | Get one dedicated deployment by id with its configuration, status and replica states. |
| `together_get_deployment_logs` | read | Fetch recent logs of a deployment, optionally for one replica or revision |
| `together_create_chat_completion` | write | Run a chat completion on any Together-hosted model |
| `together_create_embeddings` | write | Create vector embeddings for one string or a list of strings with an embedding model |
| `together_rerank_documents` | write | Rerank a list of documents by relevance to a query with a rerank model and return the top  |
| `together_create_batch` | write | Start a batch inference job from an uploaded JSONL file of requests (about half the price  |
| `together_create_fine_tune` | write | Start a fine-tuning job on a base model with a training file id |
| `together_cancel_fine_tune` | destructive | Cancel a running or queued fine-tuning job |
| `together_delete_file` | destructive | Permanently delete an uploaded file |

## Install

### Claude Desktop
Add to `claude_desktop_config.json`:
```json
{
  "mcpServers": {
    "together-mcp": {
      "command": "uvx",
      "args": [
        "--from",
        "git+https://github.com/shipofficial/together-mcp",
        "together-mcp"
      ],
      "env": {
        "TOGETHER_API_KEY": "..."
      }
    }
  }
}
```

### Cursor
Add to `~/.cursor/mcp.json` (or `.cursor/mcp.json` in a project):
```json
{
  "mcpServers": {
    "together-mcp": {
      "command": "uvx",
      "args": [
        "--from",
        "git+https://github.com/shipofficial/together-mcp",
        "together-mcp"
      ],
      "env": {
        "TOGETHER_API_KEY": "..."
      }
    }
  }
}
```

### Windsurf
Add to `~/.codeium/windsurf/mcp_config.json`:
```json
{
  "mcpServers": {
    "together-mcp": {
      "command": "uvx",
      "args": [
        "--from",
        "git+https://github.com/shipofficial/together-mcp",
        "together-mcp"
      ],
      "env": {
        "TOGETHER_API_KEY": "..."
      }
    }
  }
}
```

### Remote (Streamable HTTP) / Docker
```bash
docker build -t together-mcp . && docker run -p 8000:8000 --env-file .env together-mcp
# MCP endpoint: http://localhost:8000/mcp   health: /healthz
```
Or locally: `together-mcp --transport http --port 8000`.

## Configuration
| Variable | Purpose |
|---|---|
| `TOGETHER_API_KEY` | bearer credential |
| `TOGETHER_BASE_URL` | Override API base URL (default https://api.together.ai) |
| `TOGETHER_ENABLE_WRITES` | 1 = expose write tools (default 0: read-only) |
| `TOGETHER_ENABLE_DESTRUCTIVE` | 1 = also expose destructive tools (requires ENABLE_WRITES=1) |
| `TOGETHER_TIMEOUT_S` | Upstream request timeout seconds (default 120) |
| `TOGETHER_MAX_RETRIES` | Retries on 429/5xx with exponential backoff (default 3) |
| `TOGETHER_RATE_LIMIT_RPS` | Client-side rate limit (default off) |
| `TOGETHER_HTTP_BEARER_TOKEN` | HTTP mode: require this bearer token from MCP clients |
| `TOGETHER_CREDENTIAL_PASSTHROUGH` | HTTP mode: 1 = read upstream creds per request from X-Upstream-<ENV-NAME> headers |

## Reliability
- Exponential backoff with jitter on 429/5xx, honoring `Retry-After`; non-idempotent writes are only retried on 429.
- Request timeouts, optional client-side rate limit, response pruning (nulls removed, long lists capped, size limit).
- Errors are returned as JSON: `{"error": {"type", "message", "status", "hint", "retryable"}}`.

## Provenance
Generated by mcpgen 0.1.0 from spec `Together APIs` v2.0.0 (sha256 `f5e831757946…`). See `QUALITY.md` for the latest test scorecard.

## Development and tests

```bash
pip install -e . pytest pyyaml
pytest -q tests                                   # smoke test
PYTHONPATH=. python harness/run.py --server-dir . --spec spec/openapi.yaml --out reports   # full mock-API harness + scorecard
```

The harness starts a local mock API generated from the pinned OpenAPI spec snapshot in `spec/`, drives this server over
stdio and Streamable HTTP, invokes every tool, and checks safety, schema and packaging rules. It uses no vendor keys.
`harness/`, `mcpgen/` and `monitor/specdiff.py` are the ShipOfficial toolchain (see https://github.com/shipofficial/mcpgen).
CI (`.github/workflows/ci.yml`) runs the same checks on Python 3.11-3.13.

## Glama listing

This server is listed on Glama: [shipofficial/together-mcp on Glama](https://glama.ai/mcp/servers/shipofficial/together-mcp). The listing shows the server's tools and its Glama quality score, and lets you test the server online with [MCP Inspector](https://glama.ai/mcp/inspector). The hosted remote endpoint is listed as a Glama connector: [dev.shipofficial/together](https://glama.ai/mcp/connectors/dev.shipofficial/together).

## Maintainer
Maintained by [ShipOfficial](https://shipofficial.dev) · repository: https://github.com/shipofficial/together-mcp · registry name: `dev.shipofficial/together` · hosted endpoint: `https://mcp.shipofficial.dev/together/mcp`


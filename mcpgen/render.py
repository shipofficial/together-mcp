"""Render a complete standalone server repo from a manifest."""
from __future__ import annotations
import json, shutil, textwrap
from datetime import date
from importlib import resources
from pathlib import Path
from . import __version__
from .spec import canonical_hash


def _w(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(text).lstrip("\n") if text.startswith("\n") else text, encoding="utf-8")


def env_vars(manifest) -> list[tuple[str, str]]:
    P = manifest["server"]["env_prefix"]
    out = []
    for s in manifest["auth"]:
        for k, v in s.items():
            if k.endswith("env"):
                out.append((v, f"{s['type']} credential"))
    out += [(f"{P}_BASE_URL", f"Override API base URL (default {manifest['server']['base_url']})"),
            (f"{P}_ENABLE_WRITES", "1 = expose write tools (default 0: read-only)"),
            (f"{P}_ENABLE_DESTRUCTIVE", "1 = also expose destructive tools (requires ENABLE_WRITES=1)"),
            (f"{P}_TIMEOUT_S", "Upstream request timeout seconds (default %s)" % manifest["server"].get("timeout_s", 30)),
            (f"{P}_MAX_RETRIES", "Retries on 429/5xx with exponential backoff (default 3)"),
            (f"{P}_RATE_LIMIT_RPS", "Client-side rate limit (default %s)" % (manifest["server"].get("rate_limit_rps") or "off")),
            (f"{P}_HTTP_BEARER_TOKEN", "HTTP mode: require this bearer token from MCP clients"),
            (f"{P}_CREDENTIAL_PASSTHROUGH", "HTTP mode: 1 = read upstream creds per request from X-Upstream-<ENV-NAME> headers")]
    return out


def upstream_header(env_name: str) -> str:
    """Hosted passthrough header for an auth env var: PRINTFUL_TOKEN -> X-Upstream-Printful-Token (runtime matches case-insensitively)."""
    return "X-Upstream-" + "-".join(w.capitalize() for w in env_name.lower().split("_"))


def render_repo(manifest: dict, out_dir: str | Path, cfg: dict, curation_text: str = "") -> Path:
    out = Path(out_dir)
    S = manifest["server"]
    pkg = S["name"].replace("-", "_")
    src = out / "src" / pkg
    if src.exists(): shutil.rmtree(src)
    src.mkdir(parents=True)
    tpl = resources.files("mcpgen").joinpath("runtime_template")
    for f in ("server.py", "__main__.py", "__init__.py"):
        (src / f).write_text(tpl.joinpath(f).read_text(encoding="utf-8"), encoding="utf-8")
    (src / "tools.json").write_text(json.dumps(manifest, indent=1, ensure_ascii=False), encoding="utf-8")
    P = S["env_prefix"]
    cmd = S["name"]
    repo_url = cfg.get("repository", f"https://github.com/shipofficial/{cmd}")
    _w(out / "pyproject.toml", f'''[project]
name = "{cmd}"
version = "{S['version']}"
description = "Curated MCP server for the {S['display_name']} API ({len(manifest['tools'])} tools, read-only by default)"
readme = "README.md"
license = {{text = "MIT"}}
authors = [{{name = "ShipOfficial", email = "hello@shipofficial.dev"}}]
requires-python = ">=3.11"
dependencies = ["mcp>=2.3,<3", "httpx>=0.27", "jsonschema>=4.20", "uvicorn>=0.30", "starlette>=0.40"]

[project.urls]
Homepage = "https://shipofficial.dev"
Repository = "{repo_url}"

[project.scripts]
{cmd} = "{pkg}.server:main"

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[tool.hatch.build.targets.wheel]
packages = ["src/{pkg}"]
''')
    _w(out / "Dockerfile", f'''FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 MCP_TRANSPORT=http HOST=0.0.0.0 PORT=8000
WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir . && useradd -r -u 10001 mcp
USER mcp
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request,sys;urllib.request.urlopen('http://127.0.0.1:8000/healthz')" || exit 1
CMD ["{cmd}", "--transport", "http"]
''')
    _w(out / ".dockerignore", ".env\n.venv\n__pycache__\n*.pyc\nreports/\n")
    _w(out / ".gitignore", ".env\n.venv\n__pycache__/\n*.pyc\ndist/\n")
    _w(out / ".env.example", "\n".join(f"# {d}\n{k}=" for k, d in env_vars(manifest)) + "\n")
    short = cmd[:-4] if cmd.endswith("-mcp") else cmd
    reg_name = cfg.get("registry_name") or f"dev.shipofficial/{short}"
    remote = cfg.get("remote_url") or f"https://mcp.shipofficial.dev/{short}/mcp"
    hdrs = [{"name": upstream_header(k), "description": f"Your {S['vendor'] or S['display_name']} {k.split('_', 1)[-1].replace('_', ' ').lower()} ({d.split()[0]} auth). Forwarded to the vendor per request; never stored or logged.",
             "isRequired": True, "isSecret": True} for k, d in env_vars(manifest) if "credential" in d]
    srvjson = {"$schema": "https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json",
               "name": reg_name, "title": S["display_name"],
               "description": f"Curated {S['display_name']} API tools for AI agents (unofficial, read-only by default)"[:100], "version": S["version"],
               "websiteUrl": "https://shipofficial.dev",
               "repository": {"url": repo_url, "source": "github"},
               "remotes": [{"type": "streamable-http", "url": remote, **({"headers": hdrs} if hdrs else {})}]}
    _w(out / "server.json", json.dumps(srvjson, indent=2) + "\n")
    _w(out / "LICENSE", f"MIT License\n\nCopyright (c) {date.today().year} {cfg.get('copyright', 'ShipOfficial')}\n\n"
       "Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated documentation files (the \"Software\"), "
       "to deal in the Software without restriction, including without limitation the rights to use, copy, modify, merge, publish, distribute, sublicense, "
       "and/or sell copies of the Software, and to permit persons to whom the Software is furnished to do so, subject to the following conditions:\n\n"
       "The above copyright notice and this permission notice shall be included in all copies or substantial portions of the Software.\n\n"
       "THE SOFTWARE IS PROVIDED \"AS IS\", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED.\n")
    cred_env = {k: "..." for s in manifest["auth"] for kk, k in s.items() if kk.endswith("env")}
    client_cfg = json.dumps({"mcpServers": {cmd: {"command": "uvx", "args": [cmd], "env": cred_env}}}, indent=2)
    cursor_cfg = json.dumps({"mcpServers": {cmd: {"command": "uvx", "args": [cmd], "env": cred_env}}}, indent=2)
    wind_cfg = json.dumps({"mcpServers": {cmd: {"command": "uvx", "args": [cmd], "env": cred_env}}}, indent=2)
    rows = "\n".join(f"| `{t['name']}` | {t['tier']} | {t['description'].split('. ')[0][:90]} |" for t in manifest["tools"])
    envrows = "\n".join(f"| `{k}` | {d} |" for k, d in env_vars(manifest))
    notice = cfg.get("notice", f"Unofficial. Not affiliated with or endorsed by {S['vendor'] or S['display_name']}.")
    _w(out / "README.md", f"""# {S['display_name']} MCP Server

> {notice}

Curated [Model Context Protocol](https://modelcontextprotocol.io) server for the {S['display_name']} API: **{len(manifest['tools'])} task-level tools** (from {manifest['source']['total_operations']} raw API operations), compact schemas, safety annotations on every tool, retries with backoff, and structured errors an agent can act on.

**Safe by default:** the server starts read-only. Set `{P}_ENABLE_WRITES=1` to expose write tools, and additionally `{P}_ENABLE_DESTRUCTIVE=1` for destructive ones.

## Tools
| Tool | Tier | What it does |
|---|---|---|
{rows}

## Install

### Claude Desktop
Add to `claude_desktop_config.json`:
```json
{client_cfg}
```

### Cursor
Add to `~/.cursor/mcp.json` (or `.cursor/mcp.json` in a project):
```json
{cursor_cfg}
```

### Windsurf
Add to `~/.codeium/windsurf/mcp_config.json`:
```json
{wind_cfg}
```

### Remote (Streamable HTTP) / Docker
```bash
docker build -t {cmd} . && docker run -p 8000:8000 --env-file .env {cmd}
# MCP endpoint: http://localhost:8000/mcp   health: /healthz
```
Or locally: `{cmd} --transport http --port 8000`.

## Configuration
| Variable | Purpose |
|---|---|
{envrows}

## Reliability
- Exponential backoff with jitter on 429/5xx, honoring `Retry-After`; non-idempotent writes are only retried on 429.
- Request timeouts, optional client-side rate limit, response pruning (nulls removed, long lists capped, size limit).
- Errors are returned as JSON: `{{"error": {{"type", "message", "status", "hint", "retryable"}}}}`.

## Provenance
Generated by mcpgen {__version__} from spec `{manifest['source'].get('spec_title')}` v{manifest['source'].get('spec_version')} (sha256 `{manifest['source'].get('canonical_sha256','')[:12]}…`). See `QUALITY.md` for the latest test scorecard.

## Maintainer
Maintained by [ShipOfficial](https://shipofficial.dev) · repository: {repo_url} · registry name: `{reg_name}` · hosted endpoint: `{remote}`

""")
    _w(out / "tests" / "test_smoke.py", f'''import json, importlib.resources as r

def test_manifest_loads():
    m = json.loads(r.files("{pkg}").joinpath("tools.json").read_text())
    assert m["tools"] and all("annotations" in t for t in m["tools"])
''')
    lock = {"generator": f"mcpgen {__version__}", "spec": manifest["source"], "curation_sha256": canonical_hash(curation_text),
            "manifest_sha256": canonical_hash(manifest["tools"])}
    _w(out / "mcpgen.lock.json", json.dumps(lock, indent=1) + "\n")
    if curation_text:
        _w(out / "curation.yaml", curation_text)
    return out

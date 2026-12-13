"""Generated MCP server runtime (mcpgen). Manifest-driven: tools.json holds curated tool definitions.

Safety: read-only by default. {P}_ENABLE_WRITES=1 enables write tools; {P}_ENABLE_DESTRUCTIVE=1 additionally
enables destructive tools. Transports: stdio (default) and Streamable HTTP (--transport http).
"""
from __future__ import annotations
import argparse, asyncio, base64, json, logging, os, random, re, sys, time
from importlib import resources
from typing import Any
from urllib.parse import quote

import anyio
import httpx
import jsonschema
import mcp_types as types
from mcp.server import Server

log = logging.getLogger("mcp-server")
MANIFEST: dict = json.loads(resources.files(__package__).joinpath("tools.json").read_text(encoding="utf-8"))
S = MANIFEST["server"]
P = S["env_prefix"]


def env(name: str, default: str | None = None) -> str | None:
    return os.environ.get(f"{P}_{name}", default)


def flag(name: str) -> bool:
    return (env(name, "0") or "0").lower() in ("1", "true", "yes", "on")


class Config:
    def __init__(self):
        self.base_url = (env("BASE_URL") or S["base_url"]).rstrip("/")
        self.enable_writes = flag("ENABLE_WRITES")
        self.enable_destructive = flag("ENABLE_DESTRUCTIVE") and self.enable_writes
        self.timeout = float(env("TIMEOUT_S", str(S.get("timeout_s") or 30)))
        self.max_retries = int(env("MAX_RETRIES", "3"))
        self.backoff_base = float(env("BACKOFF_BASE_S", "0.5"))
        self.max_backoff = float(env("MAX_BACKOFF_S", "20"))
        self.max_response_chars = int(env("MAX_RESPONSE_CHARS", "25000"))
        rps = env("RATE_LIMIT_RPS") or S.get("rate_limit_rps")
        self.rps = float(rps) if rps else None

    def allowed(self, tool: dict) -> bool:
        return tool["tier"] == "read" or (tool["tier"] == "write" and self.enable_writes) or (tool["tier"] == "destructive" and self.enable_destructive)


# ---------------------------------------------------------------- auth (pluggable)
class Auth:
    """Builds upstream auth headers/query from env vars, or per-request passthrough headers in hosted HTTP mode."""

    def __init__(self, schemes: list[dict]):
        self.schemes = schemes
        self._oauth_token: tuple[str, float] | None = None

    @staticmethod
    def _val(env_name: str, passthrough: dict[str, str] | None) -> str | None:
        if passthrough:
            v = passthrough.get(("x-upstream-" + env_name.lower().replace("_", "-")))
            if v: return v
        return os.environ.get(env_name)

    async def apply(self, client: httpx.AsyncClient, headers: dict, params: dict, passthrough=None) -> list[str]:
        missing = []
        for s in self.schemes:
            t = s["type"]
            if t == "basic":
                # username_const: fixed username (e.g. "" for APIs that take the key as the Basic-auth password only)
                u = s["username_const"] if "username_const" in s else self._val(s["username_env"], passthrough)
                p = self._val(s["password_env"], passthrough)
                if u is None or p is None:
                    missing += ([] if "username_const" in s else [s["username_env"]]) + [s["password_env"]]; continue
                headers["Authorization"] = "Basic " + base64.b64encode(f"{u}:{p}".encode()).decode()
            elif t == "apiKey":
                v = self._val(s["env"], passthrough)
                if not v: missing.append(s["env"]); continue
                if s.get("in") == "query": params[s["name"]] = v
                elif s.get("in") == "cookie": headers["Cookie"] = f"{s['name']}={v}"
                else: headers[s["name"]] = v
            elif t in ("bearer", "oauth2_token"):
                v = self._val(s["token_env"], passthrough)
                if not v: missing.append(s["token_env"]); continue
                headers["Authorization"] = f"Bearer {v}"
            elif t == "oauth2_client_credentials":
                tok = await self._client_credentials(client, s, passthrough)
                if not tok: missing += [s["client_id_env"], s["client_secret_env"]]; continue
                headers["Authorization"] = f"Bearer {tok}"
        return missing

    async def _client_credentials(self, client, s, passthrough):
        if self._oauth_token and self._oauth_token[1] > time.time() + 30:
            return self._oauth_token[0]
        cid, sec = self._val(s["client_id_env"], passthrough), self._val(s["client_secret_env"], passthrough)
        if not cid or not sec: return None
        data = {"grant_type": "client_credentials"}
        if s.get("scopes"): data["scope"] = " ".join(s["scopes"])
        r = await client.post(os.environ.get(f"{P}_TOKEN_URL") or s["token_url"], data=data, auth=(cid, sec))
        r.raise_for_status()
        j = r.json()
        self._oauth_token = (j["access_token"], time.time() + float(j.get("expires_in", 3600)))
        return j["access_token"]


# ---------------------------------------------------------------- errors
def error_result(kind: str, message: str, *, status: int | None = None, hint: str = "", retryable: bool = False, detail: Any = None) -> types.CallToolResult:
    payload = {"error": {"type": kind, "message": message, "retryable": retryable}}
    if status is not None: payload["error"]["status"] = status
    if hint: payload["error"]["hint"] = hint
    if detail not in (None, "", {}): payload["error"]["upstream_detail"] = detail
    return types.CallToolResult(content=[types.TextContent(type="text", text=json.dumps(payload, ensure_ascii=False))], is_error=True)


def _upstream_detail(r: httpx.Response):
    try:
        j = r.json()
        txt = json.dumps(j, ensure_ascii=False)
        return j if len(txt) < 1500 else txt[:1500] + "…"
    except Exception:
        return r.text[:800]


def map_http_error(r: httpx.Response, auth_envs: list[str]) -> types.CallToolResult:
    c = r.status_code
    d = _upstream_detail(r)
    if c in (401, 403):
        return error_result("auth_error", "The API rejected the credentials." if c == 401 else "The credentials lack permission for this action.",
                            status=c, hint=f"Check env vars: {', '.join(auth_envs) or 'none configured'}. Do not retry until fixed.", detail=d)
    if c == 404: return error_result("not_found", "The requested resource does not exist.", status=c, hint="Verify the id; use a list/search tool to find valid ids.", detail=d)
    if c in (400, 409, 422): return error_result("invalid_request", "The API rejected the request parameters.", status=c, hint="Fix the arguments using upstream_detail, then retry.", detail=d)
    if c == 429:
        return error_result("rate_limited", "Rate limit still exceeded after retries.", status=c, retryable=True,
                            hint=f"Wait {r.headers.get('Retry-After', 'a few')} seconds before retrying; batch or narrow requests.", detail=d)
    if c >= 500: return error_result("upstream_error", "The API had a server error.", status=c, retryable=True, hint="Retry later; if persistent, the vendor API may be down.", detail=d)
    return error_result("http_error", f"Unexpected HTTP {c}.", status=c, detail=d)


# ---------------------------------------------------------------- rate limiter
class RateLimiter:
    def __init__(self, rps: float | None):
        self.interval = 1.0 / rps if rps else 0
        self._next = 0.0
        self._lock = asyncio.Lock()

    async def wait(self):
        if not self.interval: return
        async with self._lock:
            now = time.monotonic()
            if self._next > now: await asyncio.sleep(self._next - now)
            self._next = max(now, self._next) + self.interval


# ---------------------------------------------------------------- response shaping
def _prune(obj, drop: set, max_items: int, depth=0):
    if isinstance(obj, dict):
        return {k: _prune(v, drop, max_items, depth + 1) for k, v in obj.items() if v not in (None, [], {}, "") and k not in drop}
    if isinstance(obj, list):
        items = [_prune(x, drop, max_items, depth + 1) for x in obj[:max_items]]
        if len(obj) > max_items: items.append({"_truncated": f"{len(obj) - max_items} more items omitted; paginate or filter"})
        return items
    return obj


PAGINATION_ARGS = ("cursor", "page_token", "pagetoken", "next_cursor", "starting_after", "ending_before", "after", "before",
                   "offset", "page", "page_number", "pagenumber", "limit", "per_page", "perpage", "page_size", "pagesize", "count", "take", "skip", "top")
PAGINATION_KEYS = ("paging", "pagination", "next", "next_cursor", "nextcursor", "next_page", "nextpage", "has_more", "hasmore", "cursor",
                   "total", "total_count", "totalcount", "count", "page", "pages", "offset", "limit", "links", "_links", "meta")


def pagination_hint(tool: dict) -> str:
    props = (tool.get("inputSchema") or {}).get("properties") or {}
    args = [a for a in props if a.lower().replace("-", "_") in PAGINATION_ARGS or a.lower().endswith(("_cursor", "page_size", "per_page"))]
    if args:
        return "Narrow the request or page through results with: " + ", ".join(args) + "."
    return "Narrow the request with this tool's filter arguments (this endpoint has no pagination parameters)."


def _shrink_strings(obj, n):
    if isinstance(obj, str): return obj if len(obj) <= n else obj[:n] + "…"
    if isinstance(obj, dict): return {k: _shrink_strings(v, n) for k, v in obj.items()}
    if isinstance(obj, list): return [_shrink_strings(x, n) for x in obj]
    return obj


def _cap_lists(obj, n):
    if isinstance(obj, dict): return {k: _cap_lists(v, n) for k, v in obj.items()}
    if isinstance(obj, list):
        if obj and isinstance(obj[-1], dict) and set(obj[-1]) == {"_truncated"}: obj = obj[:-1]
        items = [_cap_lists(x, n) for x in obj[:n]]
        if len(obj) > n: items.append({"_truncated": f"{len(obj) - n} more items omitted; paginate or filter"})
        return items
    return obj


def _dumps(o): return json.dumps(o, ensure_ascii=False, separators=(",", ":"))


def fit_body(body, tool: dict, limit: int) -> str:
    """Serialize body to at most ~limit chars, ALWAYS as valid JSON. Oversized bodies are shrunk (fewer list items, shorter strings)
    and wrapped in {"truncated": {...}, "data": ...} so the agent knows data was dropped and how to get the rest."""
    text = _dumps(body)
    if len(text) <= limit: return text
    original = len(text)
    page = {k: v for k, v in body.items() if k.lower() in PAGINATION_KEYS and len(_dumps(v)) < 2000} if isinstance(body, dict) else {}
    info = {"original_chars": original, "reason": f"response exceeded {limit} characters", "hint": pagination_hint(tool)}
    if page: info["upstream_pagination"] = page
    cand = body
    for n in (25, 10, 5, 3, 1):
        for sl in (None, 500, 200, 80):
            cand = _cap_lists(body, n)
            if sl: cand = _shrink_strings(cand, sl)
            out = _dumps({"truncated": {**info, "items_per_list": n, **({"strings_cut_at": sl} if sl else {})}, "data": cand})
            if len(out) <= limit: return out
    # last resort: a valid-JSON string preview of the serialized body
    budget = max(200, limit - len(_dumps({"truncated": info})) - 100)
    return _dumps({"truncated": {**info, "mode": "text_preview"}, "preview": text[:budget]})


def shape_response(r: httpx.Response, tool: dict, cfg: Config) -> types.CallToolResult:
    ctype = r.headers.get("content-type", "")
    if r.status_code == 204 or not r.content:
        body: Any = {"ok": True, "status": r.status_code}
    elif "json" in ctype:
        try: body = _prune(r.json(), set(tool["response"].get("drop_fields") or []), int(tool["response"].get("max_items") or 50))
        except ValueError: body = {"raw": r.text[:2000]}
    elif ctype.startswith("text/"):
        body = {"text": r.text}
    else:
        body = {"binary": True, "content_type": ctype, "bytes": len(r.content)}
    text = fit_body(body, tool, cfg.max_response_chars)
    return types.CallToolResult(content=[types.TextContent(type="text", text=text)], is_error=False)


def coerce_args(args: dict, schema: dict) -> dict:
    """Lenient input: numeric strings for integer/number params (e.g. "71") become numbers before validation."""
    props = (schema or {}).get("properties") or {}
    out = dict(args)
    for k, v in args.items():
        t = (props.get(k) or {}).get("type")
        if isinstance(v, str) and t == "integer" and re.fullmatch(r"-?\d+", v.strip()): out[k] = int(v.strip())
        elif isinstance(v, str) and t == "number" and re.fullmatch(r"-?\d+(\.\d+)?", v.strip()): out[k] = float(v.strip())
    return out


# ---------------------------------------------------------------- request execution
RETRY_STATUSES = {429, 500, 502, 503, 504}


def build_request(tool: dict, args: dict) -> tuple[str, dict, dict, Any]:
    h = tool["http"]
    path, query, headers = h["path"], {}, {}
    for m in h["params"]:
        if "const" in m:
            if m["in"] == "query": query[m["name"]] = m["const"]
            elif m["in"] == "header": headers[m["name"]] = str(m["const"])
            continue
        if m["arg"] not in args: continue
        v = args[m["arg"]]
        if m["in"] == "path":
            path = path.replace("{" + m["name"] + "}", quote(str(v), safe=""))
        elif m["in"] == "query":
            if isinstance(v, list) and m.get("explode") is False: v = ",".join(map(str, v))
            if isinstance(v, bool): v = str(v).lower()
            query[m["name"]] = v
        elif m["in"] == "header":
            headers[m["name"]] = str(v)
    body = None
    b = h.get("body")
    if b:
        if b["mode"] == "fields":
            body = {f["name"]: args[f["arg"]] for f in b["fields"] if f["arg"] in args}
        else:
            body = args.get(b["arg"])
    return path, query, headers, body


class Runtime:
    def __init__(self):
        self.cfg = Config()
        self.auth = Auth(MANIFEST["auth"])
        self.limiter = RateLimiter(self.cfg.rps)
        self.tools = {t["name"]: t for t in MANIFEST["tools"]}
        self.auth_envs = sorted({v for s in MANIFEST["auth"] for k, v in s.items() if k.endswith("env")})
        self._client: httpx.AsyncClient | None = None

    @property
    def client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(base_url=self.cfg.base_url, timeout=httpx.Timeout(self.cfg.timeout, connect=min(10.0, self.cfg.timeout)),
                                             headers={"User-Agent": f"{S['name']}/{S['version']} (mcp)", "Accept": "application/json"})
        return self._client

    def visible(self):
        return [t for t in MANIFEST["tools"] if self.cfg.allowed(t)]

    async def call(self, name: str, args: dict, passthrough: dict | None = None) -> types.CallToolResult:
        tool = self.tools.get(name)
        if not tool: return error_result("unknown_tool", f"No tool named {name}.")
        if not self.cfg.allowed(tool):
            need = f"{P}_ENABLE_WRITES=1" + (f" and {P}_ENABLE_DESTRUCTIVE=1" if tool["tier"] == "destructive" else "")
            return error_result("tool_disabled", f"{name} is a {tool['tier']} tool and the server runs in safe mode.", hint=f"An operator must set {need}.")
        args = coerce_args(args, tool["inputSchema"])
        try:
            jsonschema.validate(args, tool["inputSchema"])
        except jsonschema.ValidationError as e:
            loc = "/".join(map(str, e.absolute_path)) or "(root)"
            return error_result("invalid_arguments", f"Argument error at {loc}: {e.message}", hint="Fix the arguments to match the tool's input schema.")
        path, query, headers, body = build_request(tool, args)
        try:
            missing = await self.auth.apply(self.client, headers, query, passthrough)
        except httpx.HTTPStatusError as e:
            return error_result("auth_error", f"OAuth token request failed (HTTP {e.response.status_code}).", status=e.response.status_code,
                                hint=f"Check {', '.join(self.auth_envs)} and {P}_TOKEN_URL. Do not retry until fixed.")
        except httpx.HTTPError as e:
            return error_result("network_error", f"Could not reach the OAuth token endpoint: {type(e).__name__}.", retryable=True)
        if missing:
            return error_result("auth_missing", "Upstream credentials are not configured.", hint=f"Set env vars: {', '.join(missing)}")
        method = tool["http"]["method"]
        idempotent = tool["annotations"].get("idempotentHint") or tool["annotations"].get("readOnlyHint")
        attempt = 0
        while True:
            await self.limiter.wait()
            try:
                kw = {"params": query, "headers": headers}
                if body is not None:
                    ct = tool["http"]["body"]["content_type"]
                    if "json" in ct: kw["json"] = body
                    else: kw["data"] = body
                r = await self.client.request(method, path, **kw)
            except httpx.TimeoutException:
                if idempotent and attempt < self.cfg.max_retries:
                    attempt += 1; await asyncio.sleep(self._backoff(attempt, None)); continue
                return error_result("timeout", f"The API did not respond within {self.cfg.timeout:.0f}s.", retryable=True, hint="Retry later or narrow the request (filters, smaller pageSize).")
            except httpx.HTTPStatusError as e:
                return error_result("auth_error", f"OAuth token request failed (HTTP {e.response.status_code}).", status=e.response.status_code, hint=f"Check {', '.join(self.auth_envs)} and {P}_TOKEN_URL.")
            except httpx.HTTPError as e:
                return error_result("network_error", f"Could not reach the API: {type(e).__name__}.", retryable=True, hint=f"Check {P}_BASE_URL and network access.")
            # 429 is always safe to retry (request was rejected); 5xx only for idempotent calls.
            if r.status_code in RETRY_STATUSES and attempt < self.cfg.max_retries and (r.status_code == 429 or idempotent):
                attempt += 1
                await asyncio.sleep(self._backoff(attempt, r.headers.get("Retry-After")))
                continue
            if r.status_code == 401 and self.auth._oauth_token:
                self.auth._oauth_token = None  # force token refresh on next call
            if r.status_code >= 400:
                return map_http_error(r, self.auth_envs)
            return shape_response(r, tool, self.cfg)

    def _backoff(self, attempt: int, retry_after: str | None) -> float:
        if retry_after:
            try: return min(float(retry_after), self.cfg.max_backoff)
            except ValueError: pass
        return min(self.cfg.backoff_base * (2 ** (attempt - 1)) * (1 + random.random() * 0.25), self.cfg.max_backoff)


RUNTIME = Runtime()


def tool_def(t: dict) -> types.Tool:
    a = t["annotations"]
    return types.Tool(name=t["name"], title=t.get("title"), description=t["description"], input_schema=t["inputSchema"],
                      annotations=types.ToolAnnotations(title=t.get("title"), read_only_hint=a["readOnlyHint"], destructive_hint=a["destructiveHint"],
                                                        idempotent_hint=a["idempotentHint"], open_world_hint=a["openWorldHint"]))


async def on_list_tools(ctx, params):
    return types.ListToolsResult(tools=[tool_def(t) for t in RUNTIME.visible()])


async def on_call_tool(ctx, params):
    passthrough = None
    req = getattr(ctx, "request", None)
    if req is not None and flag("CREDENTIAL_PASSTHROUGH"):
        passthrough = {k.lower(): v for k, v in req.headers.items() if k.lower().startswith("x-upstream-")}
    try:
        return await RUNTIME.call(params.name, dict(params.arguments or {}), passthrough)
    except Exception as e:  # never leak a stack trace to the model
        log.exception("tool failure")
        return error_result("internal_error", f"Unexpected server error: {type(e).__name__}.", retryable=False)


def instructions() -> str:
    mode = "read-only" if not RUNTIME.cfg.enable_writes else ("read/write" + (" + destructive" if RUNTIME.cfg.enable_destructive else ""))
    return (S.get("instructions") or "") + f" Server mode: {mode}. Errors are JSON objects with type/message/hint/retryable."


server = Server(S["name"], version=S["version"], title=S["display_name"], instructions=instructions(),
                on_list_tools=on_list_tools, on_call_tool=on_call_tool)


class BearerGate:
    """Optional static bearer token gate for hosted HTTP mode ({P}_HTTP_BEARER_TOKEN)."""

    def __init__(self, app, token: str):
        self.app, self.token = app, token

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope.get("path", "").startswith("/mcp"):
            hdrs = dict(scope.get("headers") or [])
            if hdrs.get(b"authorization", b"").decode() != f"Bearer {self.token}":
                await send({"type": "http.response.start", "status": 401, "headers": [(b"content-type", b"application/json"), (b"www-authenticate", b"Bearer")]})
                await send({"type": "http.response.body", "body": b'{"error":"unauthorized"}'})
                return
        await self.app(scope, receive, send)


def main(argv=None):
    ap = argparse.ArgumentParser(description=f"{S['display_name']} MCP server")
    ap.add_argument("--transport", choices=["stdio", "http"], default=os.environ.get("MCP_TRANSPORT", "stdio"))
    ap.add_argument("--host", default=os.environ.get("HOST", "127.0.0.1"))
    ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8000")))
    a = ap.parse_args(argv)
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "WARNING"), stream=sys.stderr)
    if a.transport == "stdio":
        from mcp.server.stdio import stdio_server

        async def run():
            async with stdio_server() as (r, w):
                await server.run(r, w, server.create_initialization_options())
        anyio.run(run)
    else:
        import uvicorn
        from starlette.responses import JSONResponse
        from starlette.routing import Route

        async def health(_req):
            return JSONResponse({"status": "ok", "server": S["name"], "tools": len(RUNTIME.visible())})
        app = server.streamable_http_app(stateless_http=True, json_response=True, host=a.host, custom_starlette_routes=[Route("/healthz", health)])
        tok = env("HTTP_BEARER_TOKEN")
        if tok: app = BearerGate(app, tok)
        uvicorn.run(app, host=a.host, port=a.port, log_level=os.environ.get("UVICORN_LOG_LEVEL", "warning"))


if __name__ == "__main__":
    main()

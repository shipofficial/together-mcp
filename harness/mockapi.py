"""Mock HTTP API generated from an OpenAPI 3 spec (no vendor keys). Validates auth + required params,
returns schema-shaped example data, and supports fault injection via /__mock__/ control endpoints."""
from __future__ import annotations
import asyncio, base64, json, re, socket, threading, time
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route
from mcpgen.build import iter_operations
from mcpgen.schema import deref

MOCK_CREDS = {"basic_user": "mock-user", "basic_pass": "mock-pass", "api_key": "mock-key", "token": "mock-token"}


def example(spec, schema, depth=0, stack=()):
    if not isinstance(schema, dict): return None
    if "$ref" in schema:
        n = schema["$ref"]
        if n in stack or depth > 4: return {}
        stack = stack + (n,); schema = deref(spec, schema)
    if "example" in schema and not isinstance(schema["example"], dict): return schema["example"]
    if "enum" in schema and schema["enum"]: return schema["enum"][0]
    for k in ("allOf",):
        if k in schema:
            out = {}
            for p in schema[k]:
                v = example(spec, p, depth, stack)
                if isinstance(v, dict): out.update(v)
            return out
    for k in ("oneOf", "anyOf"):
        if k in schema and schema[k]: return example(spec, schema[k][0], depth, stack)
    t = schema.get("type") or ("object" if "properties" in schema else None)
    if isinstance(t, list): t = next((x for x in t if x != "null"), "string")
    if t == "object":
        return {k: example(spec, v, depth + 1, stack) for k, v in list((schema.get("properties") or {}).items())[:30]}
    if t == "array":
        return [example(spec, schema.get("items", {}), depth + 1, stack) for _ in range(2)] if depth < 4 else []
    if t == "integer": return 1
    if t == "number": return 1.5
    if t == "boolean": return True
    f = schema.get("format")
    return {"date-time": "2026-12-01T10:00:00Z", "date": "2026-12-01", "email": "jane@example.com", "uri": "https://example.com", "uuid": "00000000-0000-4000-8000-000000000001"}.get(f, "sample")


class MockAPI:
    def __init__(self, spec: dict, prefix: str = ""):
        self.spec = spec
        self.prefix = prefix.rstrip("/")
        self.ops = []
        for op in iter_operations(spec):
            rx = "^" + re.sub(r"\\\{[^/]+?\\\}", r"([^/]+)", re.escape(op["path"])) + "/?$"
            self.ops.append((re.compile(rx), op))
        # static paths first so /orders/invoices beats /orders/{id}
        self.ops.sort(key=lambda x: x[1]["path"].count("{"))
        self.schemes = (spec.get("components") or {}).get("securitySchemes") or {}
        self.faults: list[dict] = []
        self.requests: list[dict] = []
        self.delay = 0.0
        self.lock = threading.Lock()

    def _auth_ok(self, req: Request, op: dict | None = None) -> bool:
        sec = (op or {}).get("security")
        if sec is not None and any(not r for r in sec):
            return True  # explicitly public operation
        reqs = [r for r in (sec or self.spec.get("security") or []) if r]
        if not reqs:
            return self._set_ok(req, self.schemes)
        return any(self._set_ok(req, {k: v for k, v in self.schemes.items() if k in r}) for r in reqs)

    def _set_ok(self, req, schemes) -> bool:
        for ss in schemes.values():
            if ss.get("type") == "http" and ss.get("scheme") == "basic":
                got = req.headers.get("authorization", "")
                exp = ["Basic " + base64.b64encode(f"{u}:{MOCK_CREDS['basic_pass']}".encode()).decode()
                       for u in (MOCK_CREDS['basic_user'], "")]  # "" = key-as-password APIs (username_const: "")
                if got not in exp: return False
            elif ss.get("type") == "http" and ss.get("scheme") == "bearer" or ss.get("type") == "oauth2":
                if req.headers.get("authorization") != f"Bearer {MOCK_CREDS['token']}": return False
            elif ss.get("type") == "apiKey":
                src = req.headers if ss.get("in", "header") == "header" else req.query_params
                if src.get(ss["name"]) != MOCK_CREDS["api_key"]: return False
        return True

    async def handle(self, req: Request):
        path, method = req.url.path, req.method.lower()
        if path.startswith("/__mock__/"):
            return await self.control(req, path)
        if self.prefix and path.startswith(self.prefix):
            path = path[len(self.prefix):] or "/"
        body_raw = await req.body()
        rec = {"method": method.upper(), "path": path, "query": dict(req.query_params.multi_items()), "query_multi": req.query_params.multi_items(),
               "headers": {k.lower(): v for k, v in req.headers.items()}, "body": body_raw.decode(errors="replace"), "t": time.time()}
        with self.lock:
            self.requests.append(rec)
            fault = None
            if self.faults:
                fault = self.faults[0]
                fault["count"] -= 1
                if fault["count"] <= 0: self.faults.pop(0)
        if self.delay: await asyncio.sleep(self.delay)
        if fault:
            hdrs = {"Retry-After": str(fault["retry_after"])} if fault.get("retry_after") is not None else {}
            return JSONResponse({"Message": f"injected {fault['status']}"}, status_code=fault["status"], headers=hdrs)
        match = None
        for rx, op in self.ops:
            m = rx.match(path)
            if m and op["method"] == method:
                match = (op, m); break
        if not match:
            return JSONResponse({"Message": "No mock route"}, status_code=404)
        op, m = match
        rec["operationId"] = op.get("operationId")
        if not self._auth_ok(req, op):
            return JSONResponse({"Message": "Unauthorized"}, status_code=401)
        for p in op["parameters"]:
            if p.get("in") == "query" and p.get("required") and p["name"] not in req.query_params:
                return JSONResponse({"Message": f"Missing required query parameter {p['name']}"}, status_code=400)
            if p.get("in") == "path" and (p.get("schema") or {}).get("type") == "integer":
                names = re.findall(r"\{([^}]+)\}", op["path"])
                if p["name"] in names and not re.match(r"^-?\d+$", m.group(names.index(p["name"]) + 1)):
                    return JSONResponse({"Message": f"Path parameter {p['name']} must be an integer"}, status_code=400)
        rb = op.get("requestBody")
        if rb and body_raw:
            ct = req.headers.get("content-type", "")
            if "json" in ct:
                try: json.loads(body_raw)
                except ValueError: return JSONResponse({"Message": "Body is not valid JSON"}, status_code=400)
        elif rb and rb.get("required") and method in ("post", "put", "patch"):
            pass  # many specs mark bodies required that clients may omit; accept
        for code in ("200", "201", "202", "204", "default"):
            r = op["responses"].get(code)
            if r is None: continue
            r = deref(self.spec, r)
            if code == "204": return Response(status_code=204)
            content = r.get("content") or {}
            ct = next((c for c in content if "json" in c), None)
            if ct:
                return JSONResponse(example(self.spec, content[ct].get("schema", {})), status_code=int(code) if code.isdigit() else 200)
            return JSONResponse({"ok": True}, status_code=int(code) if code.isdigit() else 200)
        return JSONResponse({"ok": True})

    async def control(self, req: Request, path: str):
        if path == "/__mock__/faults" and req.method == "POST":
            f = await req.json()
            with self.lock: self.faults.append({"status": f["status"], "count": f.get("count", 1), "retry_after": f.get("retry_after")})
            return JSONResponse({"ok": True})
        if path == "/__mock__/delay" and req.method == "POST":
            self.delay = float((await req.json()).get("seconds", 0)); return JSONResponse({"ok": True})
        if path == "/__mock__/reset":
            with self.lock: self.faults.clear(); self.requests.clear(); self.delay = 0
            return JSONResponse({"ok": True})
        if path == "/__mock__/oauth/token" and req.method == "POST":
            exp = "Basic " + base64.b64encode(b"mock-client:mock-secret").decode()
            form = (await req.body()).decode()
            if req.headers.get("authorization") != exp or "grant_type=client_credentials" not in form:
                return JSONResponse({"error": "invalid_client"}, status_code=401)
            return JSONResponse({"access_token": MOCK_CREDS["token"], "token_type": "Bearer", "expires_in": 3600})
        if path == "/__mock__/requests":
            return JSONResponse(self.requests)
        return JSONResponse({"error": "unknown control"}, status_code=404)

    def app(self):
        return Starlette(routes=[Route("/{p:path}", self.handle, methods=["GET", "POST", "PUT", "PATCH", "DELETE"])])


def free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


class MockServer:
    """Runs the mock in a background thread."""

    def __init__(self, spec: dict, port: int | None = None, prefix: str = ""):
        self.mock = MockAPI(spec, prefix)
        self.port = port or free_port()
        self.server = uvicorn.Server(uvicorn.Config(self.mock.app(), host="127.0.0.1", port=self.port, log_level="error"))
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    @property
    def url(self): return f"http://127.0.0.1:{self.port}"

    def __enter__(self):
        self.thread.start()
        for _ in range(100):
            if self.server.started: break
            time.sleep(0.05)
        return self

    def __exit__(self, *a):
        self.server.should_exit = True; self.thread.join(timeout=5)

    def reset(self):
        with self.mock.lock: self.mock.faults.clear(); self.mock.requests.clear(); self.mock.delay = 0

    def fault(self, status, count=1, retry_after=None):
        with self.mock.lock: self.mock.faults.append({"status": status, "count": count, "retry_after": retry_after})

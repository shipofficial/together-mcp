"""mcp-harness: spin up a spec-generated mock API, drive a generated MCP server over the MCP protocol
(stdio + Streamable HTTP), validate tools, invoke every tool, test failure modes, emit a Quality Scorecard."""
from __future__ import annotations
import argparse, asyncio, json, os, subprocess, sys, time, traceback
from pathlib import Path
from urllib.parse import urlparse

import anyio, httpx, jsonschema
from mcp.client.session import ClientSession
from mcp.client.stdio import stdio_client, StdioServerParameters
from mcp.client.streamable_http import streamable_http_client

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mockapi import MockServer, MOCK_CREDS, free_port  # noqa: E402
from mcpgen.spec import load_spec  # noqa: E402
from mcpgen.schema import size_tokens  # noqa: E402

NAME_RX = r"^[a-z0-9_]{1,64}$"


class Results:
    def __init__(self): self.items = []

    def add(self, cat, name, ok, detail=""):
        self.items.append({"category": cat, "test": name, "passed": bool(ok), "detail": str(detail)[:400]})
        print(("  PASS " if ok else "  FAIL ") + f"[{cat}] {name}" + ("" if ok else f" -- {str(detail)[:300]}"), flush=True)
        return ok


def synth(schema: dict, name: str = "", full=False):
    t = schema.get("type")
    if schema.get("default") is not None: return schema["default"]
    if "enum" in schema: return schema["enum"][0]
    if schema.get("anyOf"): return synth(schema["anyOf"][0], name, full)
    if t == "object":
        props = schema.get("properties") or {}
        req = set(schema.get("required", []))
        keys = [k for k in props if k in req or (full and "pattern" not in props[k])]
        return {k: synth(props[k], k, full=False) for k in keys}
    if t == "array": return [synth(schema.get("items") or {"type": "string"}, name)]
    if t == "integer": return 1
    if t == "number": return 1.0
    if t == "boolean": return False
    f = schema.get("format")
    if f == "date-time": return "2026-12-01T00:00:00Z"
    if f == "date": return "2026-12-01"
    if f == "uri" or "uri" in name or "url" in name: return "https://example.com/hook"
    if "email" in name: return "jane@example.com"
    return "test"


def pick_read(manifest):
    """Read tool with the fewest required args (used for failure-mode tests)."""
    reads = [t for t in manifest["tools"] if t["tier"] == "read"] or manifest["tools"]
    return min(reads, key=lambda t: len(t["inputSchema"].get("required", [])))


def text_of(res):
    return "".join(getattr(c, "text", "") for c in res.content)


def server_env(manifest, mock_url, extra=None, creds=True):
    P = manifest["server"]["env_prefix"]
    e = {k: v for k, v in os.environ.items() if not k.startswith(P + "_")}
    base_path = urlparse(manifest["server"]["base_url"]).path
    e[f"{P}_BASE_URL"] = mock_url + base_path
    e[f"{P}_BACKOFF_BASE_S"] = "0.05"
    e[f"{P}_RATE_LIMIT_RPS"] = "0"
    if creds:
        for s in manifest["auth"]:
            if s["type"] == "basic":
                if "username_env" in s: e[s["username_env"]] = MOCK_CREDS["basic_user"]
                e[s["password_env"]] = MOCK_CREDS["basic_pass"]
            elif s["type"] == "apiKey": e[s["env"]] = MOCK_CREDS["api_key"]
            elif s["type"] in ("bearer", "oauth2_token"): e[s["token_env"]] = MOCK_CREDS["token"]
            elif s["type"] == "oauth2_client_credentials":
                e[s["client_id_env"]] = "mock-client"; e[s["client_secret_env"]] = "mock-secret"
                e[f"{P}_TOKEN_URL"] = mock_url + "/__mock__/oauth/token"
    e.update(extra or {})
    return e


async def with_stdio(server_dir, pkg, env, fn):
    params = StdioServerParameters(command=sys.executable, args=["-m", pkg], env={**env, "PYTHONPATH": str(Path(server_dir) / "src")}, cwd=str(server_dir))
    with open(os.devnull, "w") as devnull:
        async with stdio_client(params, errlog=devnull) as st:
            async with ClientSession(st[0], st[1]) as s:
                await s.initialize()
                return await fn(s)


def static_checks(R, server_dir: Path, manifest):
    req = ["pyproject.toml", "Dockerfile", "server.json", ".env.example", "README.md", "LICENSE", "mcpgen.lock.json"]
    for f in req:
        R.add("packaging", f"{f} present", (server_dir / f).exists())
    try:
        sj = json.loads((server_dir / "server.json").read_text())
        ok = all(k in sj for k in ("name", "description", "version")) and ("packages" in sj or "remotes" in sj) and "/" in sj["name"] and len(sj["description"]) <= 100
        ok = ok and all(r.get("type") in ("streamable-http", "sse") and r.get("url", "").startswith("https://") for r in sj.get("remotes", []))
        R.add("packaging", "server.json registry metadata valid", ok, sj.get("name"))
    except Exception as e:
        R.add("packaging", "server.json registry metadata valid", False, e)
    readme = (server_dir / "README.md").read_text() if (server_dir / "README.md").exists() else ""
    for c in ("Claude Desktop", "Cursor", "Windsurf", "Docker"):
        R.add("packaging", f"README has {c} snippet", c in readme)
    df = (server_dir / "Dockerfile").read_text() if (server_dir / "Dockerfile").exists() else ""
    R.add("packaging", "Dockerfile runs non-root HTTP transport w/ healthcheck", "USER" in df and "http" in df and "HEALTHCHECK" in df)
    envex = (server_dir / ".env.example").read_text()
    missing = [v for s in manifest["auth"] for k, v in s.items() if k.endswith("env") and v not in envex]
    R.add("packaging", ".env.example lists all credential vars", not missing, missing)


async def run(server_dir: Path, spec_src: str, out_dir: Path):
    server_dir = server_dir.resolve()
    pkg = next(p.name for p in (server_dir / "src").iterdir() if (p / "tools.json").exists())
    manifest = json.loads((server_dir / "src" / pkg / "tools.json").read_text())
    P = manifest["server"]["env_prefix"]
    spec, meta = load_spec(spec_src)
    R = Results()
    metrics = {}
    print(f"== Harness: {manifest['server']['display_name']} ({pkg}) ==")
    static_checks(R, server_dir, manifest)
    base_path = urlparse(manifest["server"]["base_url"]).path
    with MockServer(spec, prefix=base_path) as mock:
        all_env = server_env(manifest, mock.url, {f"{P}_ENABLE_WRITES": "1", f"{P}_ENABLE_DESTRUCTIVE": "1", f"{P}_TIMEOUT_S": "2"})
        ro_env = server_env(manifest, mock.url)

        # 1) safe-mode listing
        async def list_only(s): return (await s.list_tools()).tools
        ro_tools = await with_stdio(server_dir, pkg, ro_env, list_only)
        expected_ro = {t["name"] for t in manifest["tools"] if t["tier"] == "read"}
        R.add("safety", "default mode exposes only read-only tools", {t.name for t in ro_tools} == expected_ro, f"{len(ro_tools)} listed vs {len(expected_ro)} read tools")
        R.add("safety", "every default-mode tool has readOnlyHint=true", all(t.annotations and t.annotations.read_only_hint for t in ro_tools))
        w_env = server_env(manifest, mock.url, {f"{P}_ENABLE_WRITES": "1"})
        w_tools = await with_stdio(server_dir, pkg, w_env, list_only)
        R.add("safety", "ENABLE_WRITES exposes writes but not destructive", {t.name for t in w_tools} == {t["name"] for t in manifest["tools"] if t["tier"] != "destructive"})

        # 2) full mode: schema validation + invoke all
        async def full(s):
            tools = (await s.list_tools()).tools
            R.add("schema", "all manifest tools listed in full mode", len(tools) == len(manifest["tools"]), len(tools))
            names = [t.name for t in tools]
            R.add("schema", "tool names unique", len(set(names)) == len(names))
            import re
            sizes = []
            for t in tools:
                d = t.model_dump(by_alias=True, exclude_none=True)
                sizes.append(size_tokens({k: d.get(k) for k in ("name", "description", "inputSchema", "annotations")}))
                ok_name = re.match(NAME_RX, t.name) is not None
                try:
                    jsonschema.Draft202012Validator.check_schema(t.input_schema); ok_schema = t.input_schema.get("type") == "object"
                except Exception as e:
                    ok_schema = False
                a = t.annotations
                ok_ann = a is not None and None not in (a.read_only_hint, a.destructive_hint, a.idempotent_hint, a.open_world_hint)
                ok_desc = 20 <= len(t.description or "") <= 1024
                R.add("schema", f"{t.name}: name/schema/annotations/description", ok_name and ok_schema and ok_ann and ok_desc,
                      f"name={ok_name} schema={ok_schema} ann={ok_ann} desc_len={len(t.description or '')}")
            metrics["tool_tokens"] = sizes
            metrics["tool_bytes_total"] = sum(len(json.dumps(t.model_dump(by_alias=True, exclude_none=True))) for t in tools)
            mtools = {t["name"]: t for t in manifest["tools"]}
            for t in tools:
                mt = mtools[t.name]
                for variant in ("required", "full"):
                    args = synth(t.input_schema, full=(variant == "full"))
                    mock.reset()
                    res = await s.call_tool(t.name, args)
                    reqs = list(mock.mock.requests)
                    txt = text_of(res)
                    ok = not res.is_error and len(reqs) == 1 and reqs[0]["method"] == mt["http"]["method"] and reqs[0].get("operationId") == mt["http"]["operationId"]
                    if ok:
                        try: json.loads(txt.split("… [truncated")[0]) if "truncated" not in txt else None
                        except ValueError: ok = False
                    if ok:
                        h = reqs[0]["headers"]
                        for sc in manifest["auth"]:
                            if sc["type"] == "apiKey" and sc.get("in", "header") == "header": ok = ok and h.get(sc["name"].lower()) == MOCK_CREDS["api_key"]
                            if sc["type"] == "basic": ok = ok and h.get("authorization", "").startswith("Basic ")
                            if sc["type"] in ("bearer", "oauth2_token", "oauth2_client_credentials"): ok = ok and h.get("authorization") == f"Bearer {MOCK_CREDS['token']}"
                    if ok and variant == "full":
                        for pm in mt["http"]["params"]:
                            if pm["in"] == "query" and pm["arg"] in args:
                                ok = ok and pm["name"] in reqs[0]["query"]
                        b = mt["http"].get("body")
                        if b and b["mode"] == "fields" and any(f["arg"] in args for f in b["fields"]):
                            body = json.loads(reqs[0]["body"] or "{}")
                            ok = ok and all(f["name"] in body for f in b["fields"] if f["arg"] in args)
                    R.add("invoke", f"{t.name} ({variant} args) -> {mt['http']['method']} {mt['http']['path']}", ok, txt[:300] if not ok else "")
            # failure modes on a read tool
            rt = pick_read(manifest)
            args = synth(rt["inputSchema"])
            mock.reset(); mock.fault(429, 1, retry_after=0)
            res = await s.call_tool(rt["name"], args)
            R.add("reliability", "429 then success: retried with Retry-After, succeeds", not res.is_error and len(mock.mock.requests) == 2, text_of(res)[:200])
            idem = rt["annotations"]["idempotentHint"] or rt["annotations"]["readOnlyHint"]
            if idem:
                mock.reset(); mock.fault(503, 2)
                res = await s.call_tool(rt["name"], args)
                R.add("reliability", "503 x2 then success: exponential backoff recovers", not res.is_error and len(mock.mock.requests) == 3)
            mock.reset(); mock.fault(500, 10)
            res = await s.call_tool(rt["name"], args)
            err = json.loads(text_of(res)).get("error", {}) if res.is_error else {}
            R.add("reliability", "persistent 500: structured upstream_error, retryable, bounded retries", res.is_error and err.get("type") == "upstream_error" and err.get("retryable") is True and len(mock.mock.requests) == (4 if idem else 1), err)
            mock.reset(); mock.fault(429, 10, retry_after=0)
            res = await s.call_tool(rt["name"], args)
            err = json.loads(text_of(res)).get("error", {}) if res.is_error else {}
            R.add("reliability", "persistent 429: structured rate_limited error with hint", res.is_error and err.get("type") == "rate_limited" and "hint" in err, err)
            mock.reset(); mock.fault(404, 1)
            res = await s.call_tool(rt["name"], args)
            err = json.loads(text_of(res)).get("error", {}) if res.is_error else {}
            R.add("reliability", "404: structured not_found error, no retry", res.is_error and err.get("type") == "not_found" and len(mock.mock.requests) == 1, err)
            wt = next((t for t in manifest["tools"] if t["tier"] != "read" and not t["annotations"]["idempotentHint"]), None)
            if wt:
                mock.reset(); mock.fault(503, 1)
                res = await s.call_tool(wt["name"], synth(wt["inputSchema"]))
                R.add("reliability", f"non-idempotent write ({wt['name']}) NOT retried on 5xx (no duplicate side effects)", res.is_error and len(mock.mock.requests) == 1)
                mock.reset(); mock.fault(429, 1, retry_after=0)
                res = await s.call_tool(wt["name"], synth(wt["inputSchema"]))
                R.add("reliability", f"non-idempotent write retried on 429 (request was rejected)", not res.is_error and len(mock.mock.requests) == 2)
            mock.reset(); mock.mock.delay = 3.5
            t0 = time.time(); res = await s.call_tool(rt["name"], args); dt = time.time() - t0
            mock.mock.delay = 0
            err = json.loads(text_of(res)).get("error", {}) if res.is_error else {}
            R.add("reliability", "slow upstream: request timeout -> structured timeout error", res.is_error and err.get("type") == "timeout", f"{dt:.1f}s {err}")
            req_tool = next((t for t in manifest["tools"] if t["inputSchema"].get("required")), None)
            if req_tool:
                mock.reset()
                res = await s.call_tool(req_tool["name"], {})
                err = json.loads(text_of(res)).get("error", {}) if res.is_error else {}
                R.add("validation", "missing required args rejected locally (no upstream call)", res.is_error and err.get("type") == "invalid_arguments" and not mock.mock.requests, err)
                bad = synth(req_tool["inputSchema"]); bad["__bogus__"] = 1
                res = await s.call_tool(req_tool["name"], bad)
                R.add("validation", "unknown args rejected (additionalProperties=false)", res.is_error)
            return tools
        await with_stdio(server_dir, pkg, all_env, full)
        await asyncio.sleep(0.6)  # let the slow mock request drain

        # 3) auth failure + missing credentials
        async def auth_fail(s):
            rt = pick_read(manifest)
            res = await s.call_tool(rt["name"], synth(rt["inputSchema"]))
            return res
        tiers_on = {f"{P}_ENABLE_WRITES": "1", f"{P}_ENABLE_DESTRUCTIVE": "1"}
        bad_env = server_env(manifest, mock.url, tiers_on)
        for sc in manifest["auth"]:
            for k, v in sc.items():
                if k.endswith("env"): bad_env[v] = "wrong-credential"
        if not manifest["auth"]:
            R.add("auth", "auth scheme defined (spec has no securitySchemes: set auth in curation.yaml)", False, "no auth")
        mock.reset()
        res = await with_stdio(server_dir, pkg, bad_env, auth_fail) if manifest["auth"] else None
        if res is None: pass
        else:
            err = json.loads(text_of(res)).get("error", {}) if res.is_error else {}
            R.add("auth", "bad credentials -> auth_error naming env vars, not retried", res.is_error and err.get("type") == "auth_error" and P in err.get("hint", "") and len(mock.mock.requests) <= 1, err)
            mock.reset()
            res = await with_stdio(server_dir, pkg, server_env(manifest, mock.url, tiers_on, creds=False), auth_fail)
            err = json.loads(text_of(res)).get("error", {}) if res.is_error else {}
            R.add("auth", "missing credentials -> auth_missing before any upstream call", res.is_error and err.get("type") == "auth_missing" and not mock.mock.requests, err)

        wt0 = next((t for t in manifest["tools"] if t["tier"] != "read"), None)
        if wt0:
            async def call_write_ro(s):
                return await s.call_tool(wt0["name"], synth(wt0["inputSchema"]))
            mock.reset()
            res = await with_stdio(server_dir, pkg, ro_env, call_write_ro)
            err = json.loads(text_of(res)).get("error", {}) if res.is_error else {}
            R.add("safety", "write tool call refused in read-only mode (no upstream call)", res.is_error and err.get("type") == "tool_disabled" and not mock.mock.requests, err)

        # 4) Streamable HTTP transport + bearer gate
        port = free_port()
        h_extra = {f"{P}_HTTP_BEARER_TOKEN": "harness-secret", "PYTHONPATH": str(server_dir / "src")}
        if not expected_ro: h_extra.update({f"{P}_ENABLE_WRITES": "1", f"{P}_ENABLE_DESTRUCTIVE": "1"})
        expected_http = len(expected_ro) or len(manifest["tools"])
        henv = server_env(manifest, mock.url, h_extra)
        proc = subprocess.Popen([sys.executable, "-m", pkg, "--transport", "http", "--port", str(port)], env=henv, cwd=server_dir, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        try:
            for _ in range(60):
                try:
                    if httpx.get(f"http://127.0.0.1:{port}/healthz", timeout=1).status_code == 200: break
                except Exception: pass
                time.sleep(0.2)
            R.add("transport", "HTTP /healthz responds", httpx.get(f"http://127.0.0.1:{port}/healthz", timeout=2).status_code == 200)
            r = httpx.post(f"http://127.0.0.1:{port}/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers={"Accept": "application/json, text/event-stream"}, timeout=5)
            R.add("transport", "HTTP /mcp without bearer token -> 401", r.status_code == 401, r.status_code)
            async with httpx.AsyncClient(headers={"Authorization": "Bearer harness-secret"}, timeout=10) as hc:
                async with streamable_http_client(f"http://127.0.0.1:{port}/mcp", http_client=hc) as st:
                    async with ClientSession(st[0], st[1]) as s:
                        await s.initialize()
                        tl = (await s.list_tools()).tools
                        rt = pick_read(manifest)
                        mock.reset()
                        res = await s.call_tool(rt["name"], synth(rt["inputSchema"]))
                        R.add("transport", "Streamable HTTP: initialize + tools/list + tools/call", len(tl) == expected_http and not res.is_error, f"{len(tl)} tools")
        except Exception as e:
            R.add("transport", "Streamable HTTP: initialize + tools/list + tools/call", False, f"{type(e).__name__}: {e}")
        finally:
            proc.terminate(); proc.wait(5)

    return score(R, manifest, metrics, meta, server_dir, out_dir)


def score(R, manifest, metrics, meta, server_dir, out_dir):
    items = R.items
    passed = sum(i["passed"] for i in items); total = len(items)
    tok = metrics.get("tool_tokens", [0])
    avg = sum(tok) / max(1, len(tok))
    n = len(manifest["tools"])
    ann_cov = sum(1 for t in manifest["tools"] if all(k in t["annotations"] for k in ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint"))) / max(1, n)
    desc_ok = sum(1 for t in manifest["tools"] if 40 <= len(t["description"]) <= 600) / max(1, n)
    pack = [i for i in items if i["category"] == "packaging"]
    comp = {
        "tests_pass_rate (40)": 40 * passed / max(1, total),
        "annotation_coverage (15)": 15 * ann_cov,
        "schema_compactness (15)": 15 * (1.0 if avg <= 400 else max(0, 1 - (avg - 400) / 1200)),
        "description_quality (10)": 10 * desc_ok,
        "tool_count_in_10_25 (5)": 5 if 10 <= n <= 25 else (2.5 if 5 <= n <= 35 else 0),
        "packaging (15)": 15 * sum(i["passed"] for i in pack) / max(1, len(pack)),
    }
    readiness = round(sum(comp.values()), 1)
    by_cat = {}
    for i in items:
        c = by_cat.setdefault(i["category"], {"passed": 0, "failed": 0}); c["passed" if i["passed"] else "failed"] += 1
    card = {"server": manifest["server"]["name"], "display_name": manifest["server"]["display_name"], "generated_at": time.strftime("%Y-%m-%d %H:%M %Z"),
            "spec": {"title": manifest["source"].get("spec_title"), "version": manifest["source"].get("spec_version"), "operations": manifest["source"]["total_operations"],
                     "canonical_sha256": meta["canonical_sha256"], "format": meta.get("original_format")},
            "tools": {"count": n, "by_tier": {x: sum(1 for t in manifest["tools"] if t["tier"] == x) for x in ("read", "write", "destructive")},
                      "avg_schema_tokens_est": round(avg, 1), "max_schema_tokens_est": max(tok), "total_tool_defs_bytes": metrics.get("tool_bytes_total")},
            "annotation_coverage_pct": round(100 * ann_cov, 1), "tests": {"passed": passed, "failed": total - passed, "total": total, "by_category": by_cat},
            "readiness_score": readiness, "score_components": {k: round(v, 1) for k, v in comp.items()}, "results": items}
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "scorecard.json").write_text(json.dumps(card, indent=1))
    md = [f"# Quality Scorecard: {card['display_name']} MCP Server", "",
          f"Generated {card['generated_at']} by mcp-harness against a local mock API built from the vendor's OpenAPI spec (no vendor keys used).", "",
          f"**Readiness: {readiness}/100**  |  Tests: **{passed}/{total} passed**  |  Tools: **{n}** ({card['tools']['by_tier']})  |  Annotation coverage: **{card['annotation_coverage_pct']}%**", "",
          "| Metric | Value |", "|---|---|",
          f"| Spec | {card['spec']['title']} {card['spec']['version']} ({card['spec']['format']}, {card['spec']['operations']} operations, sha256 `{meta['canonical_sha256'][:12]}…`) |",
          f"| Avg tool definition size (est. tokens) | {card['tools']['avg_schema_tokens_est']} |",
          f"| Largest tool definition (est. tokens) | {card['tools']['max_schema_tokens_est']} |",
          f"| All tool definitions (bytes) | {card['tools']['total_tool_defs_bytes']} |", "",
          "## Score components", "| Component | Points |", "|---|---|"] + [f"| {k} | {round(v,1)} |" for k, v in comp.items()] + [
          "", "## Tests by category", "| Category | Passed | Failed |", "|---|---|---|"] + [f"| {k} | {v['passed']} | {v['failed']} |" for k, v in by_cat.items()] + [
          "", "## All tests", "| Result | Category | Test |", "|---|---|---|"] + [f"| {'PASS' if i['passed'] else 'FAIL'} | {i['category']} | {i['test']} |" for i in items]
    (out_dir / "QUALITY.md").write_text("\n".join(md) + "\n")
    (server_dir / "QUALITY.md").write_text("\n".join(md) + "\n")
    print(f"\n== {passed}/{total} passed | readiness {readiness}/100 | {n} tools | avg {avg:.0f} tok ==")
    return card


def main():
    ap = argparse.ArgumentParser(prog="mcp-harness")
    ap.add_argument("--server-dir", required=True); ap.add_argument("--spec", required=True); ap.add_argument("--out", required=True)
    a = ap.parse_args()
    card = anyio.run(run, Path(a.server_dir), a.spec, Path(a.out))
    sys.exit(0 if card["tests"]["failed"] == 0 else 1)


if __name__ == "__main__":
    main()

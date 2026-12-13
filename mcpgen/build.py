"""Operations -> curated tool manifest (names, descriptions, compact schemas, annotations, HTTP mapping)."""
from __future__ import annotations
import re
from .spec import HTTP_METHODS
from .schema import Compactor, deref, _short, size_tokens

VERBS = {"get": "get", "list": "list", "find": "find", "search": "search", "query": "list", "create": "create",
         "add": "add", "post": "create", "put": "update", "update": "update", "patch": "update", "set": "set",
         "delete": "delete", "remove": "remove", "send": "send", "trigger": "trigger", "cancel": "cancel",
         "parse": "parse", "retrieve": "get", "fetch": "get", "upsert": "upsert", "register": "create",
         "lookup": "get", "look": "get", "attach": "add", "replace": "replace", "handle": "handle", "ping": "ping"}
NOISE = {"api", "apis", "management", "controller", "service", "v1", "v2", "async", "by", "the", "a", "an"}


def words(s: str) -> list[str]:
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", s)
    s = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", s)
    return [w.lower() for w in re.split(r"[^A-Za-z0-9]+", s) if w]


def plural(w):
    if w.endswith("s"): return w
    if w.endswith("y") and not w.endswith(("ay", "ey", "oy")): return w[:-1] + "ies"
    return w + "s"


def singular(w):
    if w.endswith("ies"): return w[:-3] + "y"
    if w.endswith("sses") or w.endswith("ss"): return w
    if w.endswith("s") and not w.endswith("us"): return w[:-1]
    return w


def snake(s: str) -> str:
    s = "_".join(words(s))
    return re.sub(r"_+", "_", s).strip("_")


def suggest_name(op: dict) -> str:
    oid = op.get("operationId") or ""
    method, path = op["method"], op["path"]
    segs = [x for x in path.strip("/").split("/") if x and not re.match(r"^(api|v\d+)$", x, re.I)]
    last_static = next((x for x in reversed(segs) if not x.startswith("{")), "resource")
    is_item = bool(segs) and segs[-1].startswith("{")
    if oid:
        parts = oid.split("_", 1)
        res = [w for w in words(parts[0]) if w not in NOISE] if len(parts) == 2 else []
        act = [w for w in words(parts[-1]) if w not in NOISE]
        verb_i = next((i for i, w in enumerate(act) if w in VERBS), None)
        if verb_i is not None:
            verb = VERBS[act[verb_i]]
            rest = act[:verb_i] + act[verb_i + 1:]
            if verb == "get" and rest[:1] in (["list"], ["all"]):
                verb, rest = "list", rest[1:]
            elif verb == "get" and rest[:1] in (["one"], ["single"]):
                rest = rest[1:]
            if verb in ("get", "create", "update", "delete") and method == "get" and not is_item and not rest and res:
                verb = "list" if verb == "get" else verb
            if not rest:
                rest = [plural(res[-1])] if (verb == "list" and res) else res
            elif res and res[-1] not in rest and singular(res[-1]) not in rest and plural(res[-1]) not in rest:
                rest = res + rest
            if verb == "list" and rest:
                rest[-1] = plural(rest[-1])
            if verb == "get" and is_item and rest:
                rest[-1] = singular(rest[-1])
            seq = [verb] + rest
            seq = [w for i, w in enumerate(seq) if i == 0 or w != seq[i - 1] and not (i == 1 and w == verb)]
            return re.sub(r"_+", "_", "_".join(seq))
        if act:
            return snake("_".join(res + act))
    noun = words(last_static) or ["resource"]
    base = "_".join(noun)
    verb = {"get": "list" if not is_item else "get", "post": "create", "put": "update", "patch": "update", "delete": "delete"}.get(method, method)
    if verb == "list": base = plural(base)
    elif verb in ("get", "update", "delete"): base = singular(base)
    return f"{verb}_{base}"


def iter_operations(spec: dict) -> list[dict]:
    ops = []
    for path, item in (spec.get("paths") or {}).items():
        shared = item.get("parameters", [])
        for m, op in item.items():
            if m not in HTTP_METHODS or m in ("head", "options"):
                continue
            params = {}
            for p in shared + op.get("parameters", []):
                p = deref(spec, p)
                params[(p.get("in"), p.get("name"))] = p
            ops.append({"method": m, "path": path, "operationId": op.get("operationId"), "summary": op.get("summary", ""),
                        "description": op.get("description", ""), "tags": op.get("tags", []), "deprecated": op.get("deprecated", False),
                        "parameters": list(params.values()), "requestBody": deref(spec, op.get("requestBody")) if op.get("requestBody") else None,
                        "responses": op.get("responses", {}), "security": op.get("security", spec.get("security")), "raw": op})
    return ops


def op_key(op): return f"{op['method'].upper()} {op['path']}"


def find_op(ops, ref: str):
    ref = re.sub(r"(?<=/):([A-Za-z_][A-Za-z0-9_]*)", r"{\1}", ref)  # accept colon-style paths from sloppy specs
    for op in ops:
        if (op.get("operationId") == ref) or op_key(op) == ref.strip() or op_key(op).lower() == ref.strip().lower():
            return op
    raise KeyError(f"Curation references unknown operation: {ref}")


def heuristic_score(op: dict) -> float:
    s = 0.0
    m, path = op["method"], op["path"].lower()
    text = (op.get("operationId") or "") + " " + op.get("summary", "") + " " + path
    tl = text.lower()
    s += {"get": 3, "post": 1.5, "put": 1, "patch": 1, "delete": 0.3}.get(m, 0)
    if re.search(r"\b(list|search|find|query|all)\b|getlist|getall", tl): s += 1.5
    if path.count("{") == 1 and m == "get": s += 1
    if op.get("deprecated"): s -= 5
    if re.search(r"webhook/handle|stripe|internal|admin|provision|ping|health|usage|debug|test|batch|bulk|multiple|image|layout|placeholder", tl): s -= 2
    if path.count("/") > 6: s -= 0.5
    if not (op.get("summary") or op.get("description")): s -= 0.7
    return s


def annotations_for(method: str, override: dict | None = None) -> dict:
    m = method.lower()
    a = {"readOnlyHint": m == "get", "destructiveHint": m in ("delete", "put"),
         "idempotentHint": m in ("get", "put", "delete"), "openWorldHint": True}
    for k, v in (override or {}).items():
        key = {"read_only": "readOnlyHint", "destructive": "destructiveHint", "idempotent": "idempotentHint", "open_world": "openWorldHint"}.get(k, k)
        a[key] = bool(v)
    if a["readOnlyHint"]:
        a["destructiveHint"] = False
    return a


def tier(a: dict) -> str:
    return "read" if a["readOnlyHint"] else ("destructive" if a["destructiveHint"] else "write")


def arg_name(name: str) -> str:
    n = snake(name.replace(".", "_")) or "value"
    return n if re.match(r"^[a-z_]", n) else "p_" + n


def describe(op, entry, tool_tier):
    d = entry.get("description")
    if not d:
        base = op.get("summary") or op.get("description") or f"{op['method'].upper()} {op['path']}"
        d = _short(base, 300)
        if d and not d.endswith((".", "…")): d += "."
        if len(d) < 40:
            tag = (op.get("tags") or [""])[0]
            d = f"{d} Calls {op['method'].upper()} {op['path']}" + (f" ({tag})." if tag else ".")
    hints = []
    if tool_tier == "destructive": hints.append("DESTRUCTIVE: changes or deletes existing data; confirm with the user first.")
    elif tool_tier == "write": hints.append("Writes data; confirm intent with the user first.")
    if entry.get("when_to_use"): hints.append("Use when: " + entry["when_to_use"])
    return " ".join([d] + hints).strip()


def build_tool(spec, op, entry: dict, cfg: dict) -> tuple[dict, dict]:
    defaults = cfg.get("schema", {})
    hidden = set(entry.get("hide_params", [])) | set(cfg.get("hide_params", []))
    renames = entry.get("rename_params", {})
    param_defaults = entry.get("defaults", {})
    props, required, mapping = {}, [], []
    stats = {"collapsed_objects": 0, "dropped_props": 0, "capped_enums": 0}
    fixed = entry.get("fixed_params", {})  # constant params the model never sees (e.g. sevDesk contact[objectName]=Contact)
    for p in op["parameters"]:
        loc, pname = p.get("in"), p.get("name")
        if loc not in ("path", "query", "header") or pname in hidden:
            continue
        if pname in fixed:
            mapping.append({"arg": None, "in": loc, "name": pname, "const": fixed[pname]})
            continue
        if loc == "header" and pname.lower() in ("authorization", "accept", "content-type"):
            continue
        a = renames.get(pname) or arg_name(pname)
        c = Compactor(spec, max_depth=1, max_props=defaults.get("max_props", 20), max_enum=defaults.get("max_enum", 25), desc_len=defaults.get("desc_len", 140))
        sch = c.compact(p.get("schema", {"type": "string"}))
        if p.get("description"): sch["description"] = _short(p["description"], defaults.get("desc_len", 140))
        if pname in param_defaults: sch["default"] = param_defaults[pname]
        props[a] = sch
        if p.get("required") or loc == "path": required.append(a)
        mapping.append({"arg": a, "in": loc, "name": pname, "style": p.get("style"), "explode": p.get("explode")})
    max_params = entry.get("max_params", defaults.get("max_params", 20))
    qargs = [m for m in mapping if m["in"] != "path" and m["arg"] and m["arg"] not in required]
    if len(qargs) > max_params:
        drop = {m["arg"] for m in qargs[max_params:]}
        mapping = [m for m in mapping if m["arg"] not in drop]
        for a_ in drop: props.pop(a_, None)
        stats["dropped_props"] += len(drop)
    body_info = None
    rb = op.get("requestBody")
    if rb and not entry.get("no_body"):
        content = rb.get("content", {})
        ct = next((c for c in content if "json" in c), next(iter(content), "application/json"))
        bschema = content.get(ct, {}).get("schema", {})
        resolved = deref(spec, bschema)
        allow = entry.get("body_fields")
        c = Compactor(spec, max_depth=entry.get("body_depth", defaults.get("body_depth", 2)), max_props=defaults.get("max_props", 20),
                      max_enum=defaults.get("max_enum", 25), desc_len=defaults.get("desc_len", 140), keep_fields=allow or [],
                      drop_fields=entry.get("drop_body_fields", []))
        comp = entry["body_schema"] if entry.get("body_schema") else c.compact(bschema)  # body_schema: hand-curated JSON Schema override
        for k in stats: stats[k] += c.stats[k]
        if comp.get("type") == "object" and comp.get("properties") and not entry.get("body_as_single_arg"):
            bprops = comp["properties"]
            if allow:
                bprops = {k: v for k, v in bprops.items() if k in allow}
                # fields named in allowlist but collapsed/dropped: compact them individually
                for k in allow:
                    if k not in bprops and k in (deref(spec, resolved).get("properties") or {}):
                        bprops[k] = c.compact(resolved["properties"][k], 1)
            unknown = [k for k in (allow or []) if k not in bprops]
            if unknown:  # catch typos / fields missing from the spec instead of silently dropping them
                raise ValueError(f"{entry.get('name') or op_key(op)}: body_fields not in request schema: {unknown}")
            breq = set(comp.get("required", [])) | set(entry.get("body_required", []))
            fields = []
            for k, v in bprops.items():
                a = arg_name(k)
                if a in props: a = "body_" + a
                props[a] = v
                if k in breq: required.append(a)
                fields.append({"arg": a, "name": k})
            body_info = {"mode": "fields", "content_type": ct, "fields": fields}
        else:
            a = entry.get("body_arg", "body")
            props[a] = comp or {"type": "object"}
            if rb.get("required"): required.append(a)
            body_info = {"mode": "single", "content_type": ct, "arg": a}
    for k, txt in (entry.get("param_descriptions") or {}).items():  # curated per-argument descriptions (override spec text)
        a_ = arg_name(k)
        if a_ in props: props[a_]["description"] = txt
        else: raise ValueError(f"{entry.get('name') or op_key(op)}: param_descriptions references unknown argument {k!r}")
    a = annotations_for(op["method"], entry.get("annotations"))
    t = tier(a)
    schema = {"type": "object", "properties": props}
    if required: schema["required"] = list(dict.fromkeys(required))
    schema["additionalProperties"] = False
    name = entry.get("name") or suggest_name(op)
    prefix = cfg.get("tool_prefix", "")
    if prefix and not name.startswith(prefix + "_"): name = f"{prefix}_{name}"
    name = re.sub(r"[^a-z0-9_]", "_", name.lower())[:64]
    tool = {"name": name, "title": entry.get("title") or name.replace(prefix + "_", "").replace("_", " ").capitalize(),
            "description": describe(op, entry, t), "inputSchema": schema, "annotations": a, "tier": t,
            "http": {"method": op["method"].upper(), "path": op["path"], "params": mapping, "body": body_info,
                     "operationId": op.get("operationId")},
            "response": {"max_items": entry.get("max_items", cfg.get("response", {}).get("max_items", 50)),
                         "drop_fields": entry.get("drop_response_fields", cfg.get("response", {}).get("drop_fields", []))}}
    return tool, stats


def auth_from_spec(spec: dict, cfg: dict) -> list[dict]:
    """Derive pluggable auth descriptors (env-var driven) from securitySchemes, overridable via curation.auth."""
    if cfg.get("auth"):
        return cfg["auth"]
    env = cfg.get("env_prefix", "API").upper()
    out = []
    schemes = (spec.get("components") or {}).get("securitySchemes") or {}
    reqs = [r for r in (spec.get("security") or []) if r]
    if not reqs:  # fall back to the most common per-operation requirement
        from collections import Counter
        c = Counter(tuple(sorted(r)) for op in iter_operations(spec) for r in (op["raw"].get("security") or []) if r)
        reqs = [dict.fromkeys(c.most_common(1)[0][0])] if c else []
    if reqs:  # OpenAPI semantics: list = OR of AND-sets; use the first set
        schemes = {k: v for k, v in schemes.items() if k in reqs[0]}
    for name, ss in schemes.items():
        t = ss.get("type")
        if t == "http" and ss.get("scheme", "").lower() == "basic":
            out.append({"type": "basic", "username_env": f"{env}_USERNAME", "password_env": f"{env}_PASSWORD"})
        elif t == "http" and ss.get("scheme", "").lower() == "bearer":
            out.append({"type": "bearer", "token_env": f"{env}_TOKEN"})
        elif t == "apiKey":
            out.append({"type": "apiKey", "in": ss.get("in", "header"), "name": ss.get("name"), "env": f"{env}_{arg_name(ss.get('name','KEY')).upper()}"})
        elif t == "oauth2":
            flows = ss.get("flows", {})
            if "clientCredentials" in flows:
                out.append({"type": "oauth2_client_credentials", "token_url": flows["clientCredentials"].get("tokenUrl"),
                            "client_id_env": f"{env}_CLIENT_ID", "client_secret_env": f"{env}_CLIENT_SECRET", "scopes": list(flows["clientCredentials"].get("scopes", {}))})
            else:
                out.append({"type": "oauth2_token", "token_env": f"{env}_ACCESS_TOKEN", "note": "Authorization-code flow: supply a user access token (placeholder until hosted OAuth is wired)."})
    return out


def build_manifest(spec: dict, meta: dict, cfg: dict) -> dict:
    ops = iter_operations(spec)
    entries = cfg.get("tools")
    if entries:
        selected = [(find_op(ops, e["operation"]), e) for e in entries]
    else:
        n = cfg.get("max_tools", 20)
        ranked = sorted(ops, key=heuristic_score, reverse=True)
        selected = [(op, {}) for op in ranked[:n] if heuristic_score(op) > 0]
    tools, agg = [], {"collapsed_objects": 0, "dropped_props": 0, "capped_enums": 0}
    for op, e in selected:
        t, st = build_tool(spec, op, e, cfg)
        for k in agg: agg[k] += st[k]
        tools.append(t)
    names = [t["name"] for t in tools]
    dupes = {n for n in names if names.count(n) > 1}
    if dupes and not entries:  # heuristic mode: disambiguate automatically from the path
        for t in tools:
            if t["name"] in dupes:
                segs = [snake(x) for x in t["http"]["path"].split("/") if x and not x.startswith("{") and not re.match(r"^(api|v\d+)$", x, re.I)]
                pids = [snake(x.strip("{}")) for x in t["http"]["path"].split("/") if x.startswith("{")]
                suffix = ("by_" + pids[-1]) if pids else (segs[0] if segs else t["http"]["method"].lower())
                t["name"] = f"{t['name']}_{suffix}"[:64]
        names = [t["name"] for t in tools]
        dupes = {n for n in names if names.count(n) > 1}
        seen = {}
        for t in tools:  # last resort: operationId-based, then counter
            if t["name"] in dupes:
                oid = snake(t["http"].get("operationId") or "")
                cand = f"{cfg.get('tool_prefix') + '_' if cfg.get('tool_prefix') else ''}{oid}"[:64] if oid else t["name"]
                seen[cand] = seen.get(cand, 0) + 1
                t["name"] = cand if seen[cand] == 1 else f"{cand[:60]}_{seen[cand]}"
        names = [t["name"] for t in tools]
        dupes = {n for n in names if names.count(n) > 1}
    if dupes: raise ValueError(f"Duplicate tool names after curation: {sorted(dupes)} (set explicit names in curation.yaml)")
    servers = spec.get("servers") or [{"url": ""}]
    base = servers[0].get("url", "")
    for var, vd in (servers[0].get("variables") or {}).items():
        base = base.replace("{" + var + "}", str(vd.get("default", var)))
    if base.startswith("/") or not base:
        base = cfg.get("base_url") or base  # relative server URL: operator must set <P>_BASE_URL
    servers = [{"url": base}]
    return {"server": {"name": cfg["name"], "display_name": cfg.get("display_name", cfg["name"]), "version": cfg.get("version", "0.1.0"),
                       "vendor": cfg.get("vendor", ""), "env_prefix": cfg.get("env_prefix", "API").upper(),
                       "base_url": cfg.get("base_url") or servers[0]["url"], "instructions": cfg.get("instructions", ""),
                       "rate_limit_rps": cfg.get("rate_limit_rps"), "timeout_s": cfg.get("timeout_s", 30)},
            "auth": auth_from_spec(spec, cfg), "tools": tools,
            "source": {**{k: v for k, v in meta.items()}, "spec_title": spec.get("info", {}).get("title"), "spec_version": spec.get("info", {}).get("version"),
                       "total_operations": len(ops), "selected_operations": len(tools), "compaction": agg}}


def manifest_stats(manifest: dict) -> dict:
    defs = [{k: t[k] for k in ("name", "description", "inputSchema", "annotations")} for t in manifest["tools"]]
    sizes = [size_tokens(d) for d in defs]
    import json
    return {"tools": len(defs), "total_bytes": len(json.dumps(defs)), "avg_tokens": round(sum(sizes) / max(1, len(sizes)), 1),
            "max_tokens": max(sizes or [0]), "by_tier": {x: sum(1 for t in manifest["tools"] if t["tier"] == x) for x in ("read", "write", "destructive")}}

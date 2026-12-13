"""Spec intake: load OpenAPI 3.x / Swagger 2.0 (JSON or YAML, URL or file), convert 2.0 -> 3.0, hash."""
from __future__ import annotations
import copy, hashlib, json, re
from pathlib import Path
import httpx, yaml

HTTP_METHODS = ("get", "put", "post", "delete", "patch", "head", "options")


def fetch_text(source: str, timeout: float = 30.0) -> str:
    if re.match(r"^https?://", source):
        r = httpx.get(source, timeout=httpx.Timeout(timeout, connect=10.0), follow_redirects=True,
                      headers={"User-Agent": "mcpgen/0.1 (+spec-intake)", "Accept": "application/json, application/yaml, */*"})
        r.raise_for_status()
        return r.text
    return Path(source).read_text(encoding="utf-8")


class _SpecLoader(yaml.SafeLoader):
    """SafeLoader tolerant of odd scalars seen in vendor specs (e.g. a bare '=' enum value)."""


_SpecLoader.add_constructor("tag:yaml.org,2002:value", lambda loader, node: loader.construct_scalar(node))
# keep timestamps/dates as strings (YAML would turn 2023-01-01 into datetime objects)
_SpecLoader.yaml_implicit_resolvers = {k: [r for r in v if r[0] != "tag:yaml.org,2002:timestamp"]
                                       for k, v in yaml.SafeLoader.yaml_implicit_resolvers.items()}


def parse_text(text: str) -> dict:
    text = text.lstrip("\ufeff")
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return yaml.load(text, Loader=_SpecLoader)


def canonical_hash(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def load_spec(source: str, timeout: float = 30.0) -> tuple[dict, dict]:
    """Returns (openapi3_spec, meta). meta has raw/canonical hashes and original version."""
    text = fetch_text(source, timeout)
    raw = parse_text(text)
    if not isinstance(raw, dict):
        raise ValueError("Spec is not a JSON/YAML object")
    meta = {"source": source, "raw_sha256": hashlib.sha256(text.encode()).hexdigest(),
            "canonical_sha256": canonical_hash(raw), "bytes": len(text.encode())}
    if str(raw.get("swagger", "")).startswith("2"):
        meta["original_format"] = "swagger-2.0"
        spec = swagger2_to_openapi3(raw)
    elif str(raw.get("openapi", "")).startswith("3"):
        meta["original_format"] = f"openapi-{raw['openapi']}"
        spec = raw
    else:
        raise ValueError("Unsupported spec: need OpenAPI 3.x or Swagger 2.0")
    normalize_spec(spec)
    meta["operation_count"] = sum(1 for p in spec.get("paths", {}).values() for m in p if m in HTTP_METHODS)
    return spec, meta


def _rewrite_refs(node):
    if isinstance(node, dict):
        out = {}
        for k, v in node.items():
            if k == "$ref" and isinstance(v, str):
                v = v.replace("#/definitions/", "#/components/schemas/").replace(
                    "#/parameters/", "#/components/parameters/").replace("#/responses/", "#/components/responses/")
            out[k] = _rewrite_refs(v)
        return out
    if isinstance(node, list):
        return [_rewrite_refs(x) for x in node]
    return node


_SCHEMA_KEYS = ("type", "format", "items", "enum", "default", "minimum", "maximum", "pattern", "maxLength",
                "minLength", "maxItems", "minItems", "uniqueItems", "exclusiveMinimum", "exclusiveMaximum", "multipleOf")


def _param_schema(p: dict) -> dict:
    s = {k: p[k] for k in _SCHEMA_KEYS if k in p}
    if p.get("type") == "file":
        s = {"type": "string", "format": "binary"}
    return s


def swagger2_to_openapi3(sw: dict) -> dict:
    sw = _rewrite_refs(copy.deepcopy(sw))
    scheme = (sw.get("schemes") or ["https"])[0]
    host = sw.get("host")
    base = sw.get("basePath", "") or ""
    servers = [{"url": f"{scheme}://{host}{base}".rstrip("/")}] if host else ([{"url": base}] if base else [])
    global_consumes = sw.get("consumes") or ["application/json"]
    global_produces = sw.get("produces") or ["application/json"]
    out = {"openapi": "3.0.3", "info": sw.get("info", {}), "servers": servers, "paths": {},
           "components": {"schemas": sw.get("definitions", {}), "securitySchemes": {}, "parameters": {}},
           "x-converted-from": "swagger-2.0"}
    if "tags" in sw: out["tags"] = sw["tags"]
    if "security" in sw: out["security"] = sw["security"]
    for name, sd in (sw.get("securityDefinitions") or {}).items():
        t = sd.get("type")
        if t == "basic":
            ss = {"type": "http", "scheme": "basic"}
        elif t == "apiKey":
            ss = {"type": "apiKey", "name": sd.get("name"), "in": sd.get("in")}
        elif t == "oauth2":
            flow = sd.get("flow")
            fmap = {"implicit": "implicit", "password": "password", "application": "clientCredentials", "accessCode": "authorizationCode"}
            f = {"scopes": sd.get("scopes", {})}
            if sd.get("authorizationUrl"): f["authorizationUrl"] = sd["authorizationUrl"]
            if sd.get("tokenUrl"): f["tokenUrl"] = sd["tokenUrl"]
            ss = {"type": "oauth2", "flows": {fmap.get(flow, flow): f}}
        else:
            ss = dict(sd)
        if sd.get("description"): ss["description"] = sd["description"]
        out["components"]["securitySchemes"][name] = ss
    for name, p in (sw.get("parameters") or {}).items():
        if p.get("in") not in ("body", "formData"):
            out["components"]["parameters"][name] = _conv_param(p)
    gparams = sw.get("parameters") or {}

    def deref_param(p):
        if "$ref" in p:
            key = p["$ref"].split("/")[-1]
            return gparams.get(key, p)
        return p

    for path, item in (sw.get("paths") or {}).items():
        new_item = {}
        shared = [deref_param(p) for p in item.get("parameters", [])]
        for m, op in item.items():
            if m not in HTTP_METHODS:
                continue
            op = dict(op)
            params = shared + [deref_param(p) for p in op.pop("parameters", [])]
            consumes = op.pop("consumes", None) or global_consumes
            produces = op.pop("produces", None) or global_produces
            new_params, body, form = [], None, []
            for p in params:
                if p.get("in") == "body":
                    body = p
                elif p.get("in") == "formData":
                    form.append(p)
                else:
                    new_params.append(_conv_param(p))
            if new_params: op["parameters"] = new_params
            if body is not None:
                ct = next((c for c in consumes if "json" in c), consumes[0])
                op["requestBody"] = {"required": bool(body.get("required")), "description": body.get("description", ""),
                                     "content": {ct: {"schema": body.get("schema", {})}}, "x-body-name": body.get("name")}
            elif form:
                ct = "multipart/form-data" if any(p.get("type") == "file" for p in form) else "application/x-www-form-urlencoded"
                props = {p["name"]: {**_param_schema(p), **({"description": p["description"]} if p.get("description") else {})} for p in form}
                req = [p["name"] for p in form if p.get("required")]
                op["requestBody"] = {"required": bool(req), "content": {ct: {"schema": {"type": "object", "properties": props, **({"required": req} if req else {})}}}}
            responses = {}
            for code, resp in (op.get("responses") or {}).items():
                r = {"description": resp.get("description", "")}
                if "schema" in resp:
                    ct = next((c for c in produces if "json" in c), produces[0])
                    r["content"] = {ct: {"schema": resp["schema"]}}
                if "$ref" in resp:
                    r = resp
                responses[str(code)] = r
            op["responses"] = responses or {"200": {"description": "OK"}}
            new_item[m] = op
        out["paths"][path] = new_item
    return out


def _conv_param(p: dict) -> dict:
    if "$ref" in p:
        return p
    q = {k: p[k] for k in ("name", "in", "description", "required") if k in p}
    q["schema"] = _param_schema(p)
    cf = p.get("collectionFormat")
    if p.get("type") == "array":
        if cf == "multi":
            q["style"], q["explode"] = "form", True
        elif cf in (None, "csv"):
            q["style"], q["explode"] = ("form" if p.get("in") == "query" else "simple"), False
        elif cf == "pipes":
            q["style"] = "pipeDelimited"
        elif cf == "ssv":
            q["style"] = "spaceDelimited"
    return q


_COLON_PARAM = re.compile(r"(?<=/):([A-Za-z_][A-Za-z0-9_]*)")


def normalize_spec(spec: dict) -> None:
    """In-place fixes for sloppy vendor specs (seen: Flutterwave, a Postman export):
    * Express-style `/things/:id` path params -> `/things/{id}` plus a synthesised required path parameter
    * header parameters with an empty name are dropped"""
    paths = spec.get("paths") or {}
    for path in list(paths):
        item = paths[path]
        new = _COLON_PARAM.sub(lambda m: "{" + m.group(1) + "}", path)
        if new != path:
            paths.pop(path)
            if new in paths:
                for k, v in item.items(): paths[new].setdefault(k, v)
            else:
                paths[new] = item
            item = paths[new]
        names = re.findall(r"\{([^}]+)\}", new)
        for m, op in item.items():
            if m not in HTTP_METHODS or not isinstance(op, dict): continue
            ps = [p for p in op.get("parameters", []) if not (isinstance(p, dict) and p.get("in") == "header" and not p.get("name"))]
            def _d(p):  # resolve $ref'd parameters so they are not mistaken for missing (bug: integer ids became strings)
                seen = 0
                while isinstance(p, dict) and "$ref" in p and seen < 20:
                    try:
                        node = spec
                        for part in p["$ref"][2:].split("/"): node = node[part.replace("~1", "/").replace("~0", "~")]
                        p = node
                    except Exception: break
                    seen += 1
                return p
            have = {_d(p).get("name") for p in ps + item.get("parameters", []) if isinstance(_d(p), dict) and _d(p).get("in") == "path"}
            for n in names:
                if n not in have:
                    ps.append({"name": n, "in": "path", "required": True, "schema": {"type": "string"}})
            if ps or "parameters" in op: op["parameters"] = ps

"""$ref resolution + schema compaction so tool definitions stay small and LLM-friendly."""
from __future__ import annotations
import copy

KEEP_FORMATS = {"date-time", "date", "email", "uri", "uuid", "binary"}


def resolve_ref(spec: dict, ref: str):
    if not ref.startswith("#/"):
        raise ValueError(f"External $ref not supported: {ref}")
    node = spec
    for part in ref[2:].split("/"):
        node = node[part.replace("~1", "/").replace("~0", "~")]
    return node


def deref(spec: dict, node):
    seen = 0
    while isinstance(node, dict) and "$ref" in node and seen < 20:
        node = resolve_ref(spec, node["$ref"]); seen += 1
    return node


def _short(text: str | None, n: int) -> str:
    if not text:
        return ""
    t = " ".join(str(text).split())
    return t if len(t) <= n else t[: n - 1].rstrip() + "…"


def _infer_from_example(v, depth=0):
    if isinstance(v, bool): return {"type": "boolean"}
    if isinstance(v, int): return {"type": "integer", "description": f"e.g. {v}"}
    if isinstance(v, float): return {"type": "number", "description": f"e.g. {v}"}
    if isinstance(v, list):
        return {"type": "array", "items": _infer_from_example(v[0], depth + 1) if v and depth < 2 else {}}
    if isinstance(v, dict):
        if depth >= 1: return {"type": "object", "additionalProperties": True}
        return {"type": "object", "properties": {k: _infer_from_example(x, depth + 1) for k, x in v.items()}}
    return {"type": "string", "description": f"e.g. {_short(str(v), 24)}"} if v and len(str(v)) <= 24 else {"type": "string"}


class Compactor:
    def __init__(self, spec, max_depth=2, max_props=25, max_enum=25, desc_len=140, for_input=True,
                 keep_fields=None, drop_fields=None):
        self.spec, self.max_depth, self.max_props, self.max_enum = spec, max_depth, max_props, max_enum
        self.desc_len, self.for_input = desc_len, for_input
        self.keep_fields = set(keep_fields or [])
        self.drop_fields = set(drop_fields or [])
        self.stats = {"collapsed_objects": 0, "dropped_props": 0, "capped_enums": 0}

    def compact(self, schema, depth=0, stack=()):
        if not isinstance(schema, dict):
            return {}
        name = None
        if "$ref" in schema:
            name = schema["$ref"].split("/")[-1]
            if name in stack:  # recursion
                self.stats["collapsed_objects"] += 1
                return {"type": "object", "description": f"{name} (recursive; nested fields omitted)"}
            stack = stack + (name,)
            schema = deref(self.spec, schema)
        s = copy.copy(schema)
        # merge allOf
        if "allOf" in s:
            merged = {"type": "object", "properties": {}, "required": []}
            for part in s.pop("allOf"):
                p = deref(self.spec, part)
                if "allOf" in p:
                    p = self.compact(p, depth, stack)
                merged["properties"].update(p.get("properties", {}))
                merged["required"] += p.get("required", [])
                if p.get("description") and not s.get("description"):
                    s["description"] = p["description"]
            merged["properties"].update(s.get("properties", {}))
            merged["required"] += s.get("required", [])
            s.update(merged)
        if s.get("type") in (None, "object") and not s.get("properties") and not s.get("additionalProperties") \
                and isinstance(s.get("example"), dict) and s["example"]:
            # schema-less body documented only by an example (Postman-style specs): infer property types from it
            s["properties"] = {k: _infer_from_example(v) for k, v in s["example"].items()}
            s["type"] = "object"
            self.stats["inferred_from_example"] = self.stats.get("inferred_from_example", 0) + 1
        scalar_union = None
        for key in ("oneOf", "anyOf"):
            if key in s:
                opts = [o for o in s.pop(key) if deref(self.spec, o).get("type") != "null"]
                if opts:
                    dopts = [deref(self.spec, o) for o in opts]
                    if len(opts) > 1 and all(d.get("type") in ("string", "integer", "number", "boolean") for d in dopts):
                        # scalar union (e.g. integer | "max"): keep every variant, valid JSON Schema anyOf
                        scalar_union = []
                        for o in opts:
                            v = self.compact(o, depth + 1, stack); v.pop("description", None); scalar_union.append(v)
                        continue
                    first = self.compact(opts[0], depth, stack)
                    if len(opts) > 1:
                        base = s.get("description") or first.get("description", "")
                        first["description"] = _short((base + f" (one of {len(opts)} variants; first shown)").strip(), self.desc_len + 40)
                    elif s.get("description"):
                        first["description"] = _short(s["description"], self.desc_len)
                    s.update({k: v for k, v in first.items() if k not in s or k == "description"})
        out = {}
        t = s.get("type")
        if isinstance(t, list):
            non_null = [x for x in t if x != "null"]
            t = non_null[0] if non_null else "string"
        if not t:
            t = "object" if "properties" in s else ("array" if "items" in s else None)
        if t: out["type"] = t
        desc = _short(s.get("description") or s.get("title") or "", self.desc_len)
        if s.get("format") in KEEP_FORMATS and t == "string":
            out["format"] = s["format"]
        if "enum" in s:
            vals = [v for v in s["enum"] if v is not None]
            names = s.get("x-enumNames") or s.get("x-enum-varnames")
            if names and len(names) == len(s["enum"]) and t == "integer":
                pairs = ", ".join(f"{v}={n}" for v, n in list(zip(s["enum"], names))[: self.max_enum])
                desc = _short((desc + " Values: " + pairs).strip(), self.desc_len + 400)
            if len(vals) <= self.max_enum:
                out["enum"] = vals
            else:
                self.stats["capped_enums"] += 1
                desc = _short((desc + " e.g. " + ", ".join(map(str, vals[:10])) + f" (+{len(vals) - 10} more)").strip(), self.desc_len + 120)
        if "default" in s and s["default"] is not None and not isinstance(s["default"], (dict, list)):
            out["default"] = s["default"]
        for k in ("minimum", "maximum", "maxLength", "minLength", "pattern", "maxItems"):
            if k in s and depth == 0:
                out[k] = s[k]
        if t == "array":
            items = s.get("items", {})
            if depth >= self.max_depth:
                iname = items.get("$ref", "").split("/")[-1] or "item"
                it = deref(self.spec, items)
                if it.get("type") in ("object", None) and ("properties" in it or "allOf" in it):
                    self.stats["collapsed_objects"] += 1
                    out["items"] = {"type": "object", "description": f"{iname} object"}
                else:
                    out["items"] = self.compact(items, depth + 1, stack)
            else:
                out["items"] = self.compact(items, depth + 1, stack)
        elif t == "object" or "properties" in s:
            props = s.get("properties") or {}
            if depth >= self.max_depth and props:
                self.stats["collapsed_objects"] += 1
                keys = [k for k in props if not (self.for_input and deref(self.spec, props[k]).get("readOnly"))]
                hint = f"{name or 'Object'} with fields: " + ", ".join(keys[:12]) + (" …" if len(keys) > 12 else "")
                desc = _short((desc + " " + hint).strip(), self.desc_len + 200)
                out["additionalProperties"] = True
            elif props:
                required = [r for r in s.get("required", []) if r in props]
                keys = []
                for k, v in props.items():
                    if k in self.drop_fields and depth == 0:
                        self.stats["dropped_props"] += 1; continue
                    if self.for_input and deref(self.spec, v).get("readOnly"):
                        self.stats["dropped_props"] += 1; continue
                    keys.append(k)
                if len(keys) > self.max_props:
                    pri = [k for k in keys if k in required or (depth == 0 and k in self.keep_fields)]
                    rest = [k for k in keys if k not in pri]
                    kept = pri + rest[: max(0, self.max_props - len(pri))]
                    self.stats["dropped_props"] += len(keys) - len(kept)
                    desc = _short((desc + f" ({len(keys) - len(kept)} rarely used fields omitted)").strip(), self.desc_len + 60)
                    keys = [k for k in keys if k in kept]
                out["properties"] = {k: self.compact(props[k], depth + 1, stack) for k in keys}
                req = [r for r in required if r in keys]
                if req: out["required"] = req
            elif s.get("additionalProperties"):
                out["additionalProperties"] = True
        if s.get("nullable") and depth > 0:
            pass  # nullability is noise for LLM inputs
        if scalar_union:
            out.pop("type", None); out.pop("enum", None); out["anyOf"] = scalar_union
        if desc: out["description"] = desc
        return out


def size_tokens(obj) -> int:
    """Rough token estimate (chars/4) of a JSON object."""
    import json
    return len(json.dumps(obj, separators=(",", ":"))) // 4

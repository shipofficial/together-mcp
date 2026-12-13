"""OpenAPI spec-diff monitor: fetch + hash a vendor's live spec, diff against a stored baseline,
classify breaking vs additive changes, flag curated tools affected, emit JSON + Markdown changelog."""
from __future__ import annotations
import argparse, json, re, sys, time
from pathlib import Path
from mcpgen.spec import load_spec, HTTP_METHODS
from mcpgen.schema import deref

MAX_DEPTH = 4


def norm_path(p): return re.sub(r"\{[^}]+\}", "{}", p)


def stype(spec, s):
    s = deref(spec, s or {})
    t = s.get("type") or ("object" if "properties" in s else ("array" if "items" in s else "any"))
    if isinstance(t, list): t = "|".join(sorted(t))
    if t == "array":
        it = deref(spec, s.get("items", {}))
        t += "<" + (it.get("type") or ("object" if "properties" in it else "any")) + ">"
    return t


def flatten(spec, schema, prefix="", depth=0, stack=(), out=None, req=True):
    """Field map: dotted path -> {type, required, enum}."""
    out = {} if out is None else out
    if not isinstance(schema, dict) or depth > MAX_DEPTH: return out
    if "$ref" in schema:
        if schema["$ref"] in stack: return out
        stack = stack + (schema["$ref"],)
    s = deref(spec, schema)
    if "allOf" in s:
        for part in s["allOf"]: flatten(spec, part, prefix, depth, stack, out, req)
    props = s.get("properties") or {}
    required = set(s.get("required", []))
    for k, v in props.items():
        path = f"{prefix}.{k}" if prefix else k
        vv = deref(spec, v)
        out[path] = {"type": stype(spec, v), "required": k in required, **({"enum": sorted(map(str, vv["enum"]))} if "enum" in vv else {})}
        if vv.get("type") == "array" or "items" in vv:
            flatten(spec, vv.get("items", {}), path + "[]", depth + 1, stack, out)
        else:
            flatten(spec, v, path, depth + 1, stack, out)
    return out


def inventory(spec: dict) -> dict:
    inv = {}
    for path, item in (spec.get("paths") or {}).items():
        shared = item.get("parameters", [])
        for m, op in item.items():
            if m not in HTTP_METHODS: continue
            params = {}
            for p in shared + op.get("parameters", []):
                p = deref(spec, p)
                sch = deref(spec, p.get("schema", {}))
                params[f"{p.get('in')}:{p.get('name')}"] = {"type": stype(spec, sch), "required": bool(p.get("required")),
                                                            **({"enum": sorted(map(str, sch["enum"]))} if "enum" in sch else {})}
            body = {}
            rb = deref(spec, op.get("requestBody")) if op.get("requestBody") else None
            if rb:
                c = rb.get("content") or {}
                ct = next((x for x in c if "json" in x), next(iter(c), None))
                if ct: body = flatten(spec, c[ct].get("schema", {}))
            resp = {}
            for code, r in (op.get("responses") or {}).items():
                if str(code).startswith("2"):
                    r = deref(spec, r); c = r.get("content") or {}
                    ct = next((x for x in c if "json" in x), None)
                    if ct:
                        sch = c[ct].get("schema", {})
                        if deref(spec, sch).get("type") == "array" or "items" in deref(spec, sch):
                            resp = flatten(spec, deref(spec, sch).get("items", {}), "[]")
                        else:
                            resp = flatten(spec, sch)
                    break
            inv[f"{m.upper()} {norm_path(path)}"] = {"path": path, "operationId": op.get("operationId"), "deprecated": bool(op.get("deprecated")),
                                                     "params": params, "body": body, "response": resp}
    return inv


def diff_fields(kind, a, b, key, changes, request_side):
    for f in sorted(set(a) - set(b)):
        changes.append(("breaking" if (request_side and a[f].get("required")) or not request_side else "breaking", key, f"{kind} field removed: {f}"))
    for f in sorted(set(b) - set(a)):
        if request_side and b[f]["required"]: changes.append(("breaking", key, f"{kind} new required field: {f}"))
        else: changes.append(("additive", key, f"{kind} field added: {f}"))
    for f in sorted(set(a) & set(b)):
        x, y = a[f], b[f]
        if x["type"] != y["type"]: changes.append(("breaking", key, f"{kind} field {f} type {x['type']} -> {y['type']}"))
        if request_side and not x["required"] and y["required"]: changes.append(("breaking", key, f"{kind} field {f} became required"))
        if request_side and x["required"] and not y["required"]: changes.append(("additive", key, f"{kind} field {f} became optional"))
        ea, eb = set(x.get("enum", [])), set(y.get("enum", []))
        if ea - eb and ea and eb: changes.append(("breaking", key, f"{kind} field {f} enum values removed: {sorted(ea - eb)[:8]}"))
        if eb - ea and ea: changes.append(("additive", key, f"{kind} field {f} enum values added: {sorted(eb - ea)[:8]}"))


def diff_specs(old: dict, new: dict) -> dict:
    A, B = inventory(old), inventory(new)
    ch = []
    for k in sorted(set(A) - set(B)): ch.append(("breaking", k, f"operation removed ({A[k]['operationId']})"))
    for k in sorted(set(B) - set(A)): ch.append(("additive", k, f"operation added ({B[k]['operationId']})"))
    for k in sorted(set(A) & set(B)):
        a, b = A[k], B[k]
        if a["operationId"] != b["operationId"]: ch.append(("info", k, f"operationId {a['operationId']} -> {b['operationId']}"))
        if not a["deprecated"] and b["deprecated"]: ch.append(("deprecation", k, "operation deprecated"))
        for p in sorted(set(a["params"]) - set(b["params"])): ch.append(("breaking", k, f"parameter removed: {p}"))
        for p in sorted(set(b["params"]) - set(a["params"])):
            ch.append(("breaking" if b["params"][p]["required"] else "additive", k, f"{'required' if b['params'][p]['required'] else 'optional'} parameter added: {p}"))
        for p in sorted(set(a["params"]) & set(b["params"])):
            x, y = a["params"][p], b["params"][p]
            if x["type"] != y["type"]: ch.append(("breaking", k, f"parameter {p} type {x['type']} -> {y['type']}"))
            if not x["required"] and y["required"]: ch.append(("breaking", k, f"parameter {p} became required"))
            if x["required"] and not y["required"]: ch.append(("additive", k, f"parameter {p} became optional"))
            ea, eb = set(x.get("enum", [])), set(y.get("enum", []))
            if ea - eb and eb: ch.append(("breaking", k, f"parameter {p} enum values removed: {sorted(ea - eb)[:8]}"))
            if eb - ea and ea: ch.append(("additive", k, f"parameter {p} enum values added: {sorted(eb - ea)[:8]}"))
        diff_fields("request", a["body"], b["body"], k, ch, True)
        diff_fields("response", a["response"], b["response"], k, ch, False)
    so = ((old.get("components") or {}).get("securitySchemes") or {}); sn = ((new.get("components") or {}).get("securitySchemes") or {})
    for n in set(so) - set(sn): ch.append(("breaking", "GLOBAL", f"security scheme removed: {n}"))
    for n in set(sn) - set(so): ch.append(("breaking", "GLOBAL", f"security scheme added: {n} (may change auth)"))
    su = [s.get("url") for s in old.get("servers", [])]; sv = [s.get("url") for s in new.get("servers", [])]
    if su != sv: ch.append(("breaking", "GLOBAL", f"servers changed {su} -> {sv}"))
    return {"operations_old": len(A), "operations_new": len(B),
            "changes": [{"severity": s, "operation": o, "change": c} for s, o, c in ch]}


def affected_tools(diff, manifest):
    if not manifest: return []
    keymap = {f"{t['http']['method']} {norm_path(t['http']['path'])}": t["name"] for t in manifest["tools"]}
    out = {}
    for c in diff["changes"]:
        if c["operation"] in keymap:
            e = out.setdefault(keymap[c["operation"]], {"tool": keymap[c["operation"]], "operation": c["operation"], "breaking": 0, "additive": 0, "other": 0, "changes": []})
            e["breaking" if c["severity"] == "breaking" else "additive" if c["severity"] == "additive" else "other"] += 1
            e["changes"].append(c["change"])
        elif c["operation"] == "GLOBAL":
            for name in keymap.values():
                e = out.setdefault(name, {"tool": name, "operation": "GLOBAL", "breaking": 0, "additive": 0, "other": 0, "changes": []})
                e["breaking"] += 1; e["changes"].append(c["change"])
    return sorted(out.values(), key=lambda x: (-x["breaking"], x["tool"]))


def report(vendor, old_meta, new_meta, diff, affected):
    cnt = {s: sum(1 for c in diff["changes"] if c["severity"] == s) for s in ("breaking", "additive", "deprecation", "info")}
    status = "unchanged" if old_meta["canonical_sha256"] == new_meta["canonical_sha256"] else ("breaking" if cnt["breaking"] else "changed")
    ch = {"vendor": vendor, "checked_at": time.strftime("%Y-%m-%d %H:%M %Z"), "status": status,
          "baseline": {k: old_meta.get(k) for k in ("source", "canonical_sha256", "operation_count", "original_format", "fetched_at")},
          "current": {k: new_meta.get(k) for k in ("source", "canonical_sha256", "operation_count", "original_format", "fetched_at")},
          "summary": cnt, "operations": {"old": diff["operations_old"], "new": diff["operations_new"]},
          "curated_tools_affected": affected, "regenerate_recommended": bool(affected) or cnt["breaking"] > 0, "changes": diff["changes"]}
    md = [f"# Spec changelog: {vendor}", "", f"Checked {ch['checked_at']}. Status: **{status.upper()}**.", "",
          f"- Baseline: `{(old_meta.get('canonical_sha256') or '')[:12]}…` ({old_meta.get('operation_count')} ops, {old_meta.get('original_format')})",
          f"- Current: `{(new_meta.get('canonical_sha256') or '')[:12]}…` ({new_meta.get('operation_count')} ops, {new_meta.get('original_format')})",
          f"- Changes: **{cnt['breaking']} breaking**, {cnt['additive']} additive, {cnt['deprecation']} deprecations, {cnt['info']} info", ""]
    if affected:
        md += ["## Curated tools affected", "| Tool | Operation | Breaking | Additive | Example |", "|---|---|---|---|---|"]
        md += [f"| `{a['tool']}` | {a['operation']} | {a['breaking']} | {a['additive']} | {a['changes'][0][:80]} |" for a in affected]
        md.append("")
    for sev in ("breaking", "deprecation", "additive", "info"):
        items = [c for c in diff["changes"] if c["severity"] == sev]
        if items:
            md += [f"## {sev.capitalize()} ({len(items)})"] + [f"- `{c['operation']}`: {c['change']}" for c in items[:300]]
            if len(items) > 300: md.append(f"- … {len(items) - 300} more in changelog.json")
            md.append("")
    return ch, "\n".join(md) + "\n"


def cmd_check(a):
    bdir = Path(a.baselines) / a.vendor
    spec, meta = load_spec(a.url, timeout=a.timeout)
    meta["fetched_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    manifest = json.loads(Path(a.manifest).read_text()) if a.manifest else None
    if not (bdir / "spec.json").exists():
        bdir.mkdir(parents=True, exist_ok=True)
        (bdir / "spec.json").write_text(json.dumps(spec)); (bdir / "meta.json").write_text(json.dumps(meta, indent=1))
        print(json.dumps({"vendor": a.vendor, "status": "baseline_created", **meta}, indent=1)); return 0
    old = json.loads((bdir / "spec.json").read_text()); old_meta = json.loads((bdir / "meta.json").read_text())
    return emit(a, old, old_meta, spec, meta, manifest, bdir)


def emit(a, old, old_meta, spec, meta, manifest, bdir=None):
    d = diff_specs(old, spec) if old_meta["canonical_sha256"] != meta["canonical_sha256"] else {"operations_old": old_meta.get("operation_count"), "operations_new": meta.get("operation_count"), "changes": []}
    ch, md = report(a.vendor, old_meta, meta, d, affected_tools(d, manifest))
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    (out / "changelog.json").write_text(json.dumps(ch, indent=1)); (out / "CHANGELOG.md").write_text(md)
    if bdir and getattr(a, "update_baseline", False) and ch["status"] != "unchanged":
        (bdir / "spec.json").write_text(json.dumps(spec)); (bdir / "meta.json").write_text(json.dumps(meta, indent=1))
    print(json.dumps({k: ch[k] for k in ("vendor", "status", "summary", "operations", "regenerate_recommended")} | {"curated_tools_affected": len(ch["curated_tools_affected"]), "out": str(out)}, indent=1))
    return 2 if ch["status"] == "breaking" else 0


def cmd_diff(a):
    old, om = load_spec(a.old); new, nm = load_spec(a.new)
    manifest = json.loads(Path(a.manifest).read_text()) if a.manifest else None
    return emit(a, old, om, new, nm, manifest)


def main():
    ap = argparse.ArgumentParser(prog="specdiff")
    sp = ap.add_subparsers(dest="cmd", required=True)
    c = sp.add_parser("check", help="fetch live spec, compare with stored baseline")
    c.add_argument("--vendor", required=True); c.add_argument("--url", required=True); c.add_argument("--baselines", default=str(Path(__file__).parent / "baselines"))
    c.add_argument("--manifest"); c.add_argument("--out", required=True); c.add_argument("--timeout", type=float, default=30); c.add_argument("--update-baseline", action="store_true")
    c.set_defaults(f=cmd_check)
    d = sp.add_parser("diff", help="diff two local/remote specs"); d.add_argument("old"); d.add_argument("new"); d.add_argument("--vendor", default="vendor")
    d.add_argument("--manifest"); d.add_argument("--out", required=True); d.set_defaults(f=cmd_diff)
    a = ap.parse_args()
    sys.exit(a.f(a))


if __name__ == "__main__":
    main()

"""mcpgen CLI: inspect a spec, scaffold a curation file, generate a curated MCP server repo."""
from __future__ import annotations
import argparse, json, sys
from pathlib import Path
import yaml
from .spec import load_spec
from .build import iter_operations, heuristic_score, suggest_name, build_manifest, manifest_stats, op_key, annotations_for, tier


def cmd_inspect(a):
    spec, meta = load_spec(a.spec)
    ops = sorted(iter_operations(spec), key=heuristic_score, reverse=True)
    print(json.dumps({k: v for k, v in meta.items()}, indent=1))
    for op in ops:
        print(f"{heuristic_score(op):5.1f}  {op_key(op):55s} {op.get('operationId') or '-':40s} -> {suggest_name(op)}")
    if a.scaffold:
        top = [op for op in ops if heuristic_score(op) > 0][: a.max_tools]
        cfg = {"name": a.name or "vendor-mcp", "display_name": a.name or "Vendor", "vendor": "", "env_prefix": "VENDOR", "tool_prefix": "vendor",
               "tools": [{"operation": op.get("operationId") or op_key(op), "name": suggest_name(op), "tier": tier(annotations_for(op["method"]))} for op in top]}
        Path(a.scaffold).write_text(yaml.safe_dump(cfg, sort_keys=False))
        print(f"wrote {a.scaffold}")


def cmd_generate(a):
    from .render import render_repo
    ctext = Path(a.curation).read_text() if a.curation else ""
    cfg = yaml.safe_load(ctext) if ctext else {"name": a.name or "vendor-mcp"}
    spec, meta = load_spec(a.spec or cfg["spec"])
    m = build_manifest(spec, meta, cfg)
    out = render_repo(m, a.out, cfg, ctext)
    st = manifest_stats(m)
    print(json.dumps({"out": str(out), **st, "compaction": m["source"]["compaction"], "operations_in_spec": m["source"]["total_operations"]}, indent=1))


def cmd_convert(a):
    spec, _ = load_spec(a.spec)
    Path(a.out).write_text(json.dumps(spec, indent=1))


def main(argv=None):
    ap = argparse.ArgumentParser(prog="mcpgen")
    sp = ap.add_subparsers(dest="cmd", required=True)
    i = sp.add_parser("inspect"); i.add_argument("spec"); i.add_argument("--scaffold"); i.add_argument("--name"); i.add_argument("--max-tools", type=int, default=20); i.set_defaults(f=cmd_inspect)
    g = sp.add_parser("generate"); g.add_argument("--spec"); g.add_argument("--curation"); g.add_argument("--out", required=True); g.add_argument("--name"); g.set_defaults(f=cmd_generate)
    c = sp.add_parser("convert"); c.add_argument("spec"); c.add_argument("--out", required=True); c.set_defaults(f=cmd_convert)
    a = ap.parse_args(argv)
    a.f(a)


if __name__ == "__main__":
    main()

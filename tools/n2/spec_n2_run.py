#!/usr/bin/env python3
"""Build the stage_tree.py spec for an N-2 / N-3 / N-4 run (two shards: tables + evidence).

  python3 -I spec_n2_run.py --run-id <id> --work <main out> --repro <repro out> --jobs <dir> --code <dir>
         --input-ref <input_ref.json> --verification <dir> --out spec.json

shard-0001  *.sqlite + files under --data prefixes (default tables/; N-4: graph/,product_view.jsonl.gz)
            (expected hash = OUTPUT_MANIFEST.sha256 of the build)
shard-0002  reports/, OUTPUT_MANIFEST.sha256, code/, input/, job/ (+ job/repro/), verification/ (+ repro/)
"""
import argparse
import json
import os


def main() -> int:
    ap = argparse.ArgumentParser()
    for k in ("run-id", "work", "repro", "jobs", "code", "input-ref", "verification", "out"):
        ap.add_argument(f"--{k}", required=True)
    ap.add_argument("--stage", default="n2")          # n2 | n3 …: names the shard kinds and the report file
    ap.add_argument("--version", default="er-v1.0")
    ap.add_argument("--data", default="tables/")      # comma-separated path prefixes of shard-0001 besides *.sqlite
    a = ap.parse_args()
    W, R = os.path.expanduser(a.work), os.path.expanduser(a.repro)
    man = {}
    with open(os.path.join(W, "OUTPUT_MANIFEST.sha256")) as fh:
        for line in fh:
            if line.strip():
                h, p = line.rstrip("\n").split("  ", 1); man[p] = h
    pre = tuple(x for x in a.data.split(",") if x)
    data = [[os.path.join(W, p), p, h] for p, h in sorted(man.items()) if p.endswith(".sqlite") or p.startswith(pre)]
    meta = [[os.path.join(W, p), p, h] for p, h in sorted(man.items()) if p.startswith("reports/")]
    meta += [[os.path.join(W, "OUTPUT_MANIFEST.sha256"), "OUTPUT_MANIFEST.sha256", None],
             [os.path.join(W, "reports", f"{a.stage}_report.json"), f"reports/{a.stage}_report.json", None],
             [os.path.join(W, "reports", "resources.json"), "reports/resources.json", None],
             [os.path.expanduser(a.input_ref), "input/input_ref.json", None]]
    C = os.path.expanduser(a.code)
    meta += [[os.path.join(C, f), f"code/{f}", None] for f in sorted(os.listdir(C)) if f.endswith(".py")]
    J = os.path.expanduser(a.jobs)
    for f in sorted(os.listdir(J)):
        sub = "job/repro/" if "repro" in f.split("__")[0] else "job/"
        meta.append([os.path.join(J, f), sub + f.split("__", 1)[1], None])
    V = os.path.expanduser(a.verification)
    for root, _, fs in os.walk(V):
        for f in sorted(fs):
            p = os.path.join(root, f); meta.append([p, "verification/" + os.path.relpath(p, V), None])
    for f in ("OUTPUT_MANIFEST.sha256", f"reports/{a.stage}_report.json", "reports/resources.json"):
        meta.append([os.path.join(R, f), f"verification/repro/{os.path.basename(f)}", None])
    spec = {"run_id": a.run_id, "shards": {
        "shard-0001": {"info": {"kind": f"{a.stage}_tables", "version": a.version, "files": len(data)},
                       "files": data},
        "shard-0002": {"info": {"kind": f"{a.stage}_reports_and_evidence", "version": a.version}, "files": meta}}}
    missing = [f[0] for s in spec["shards"].values() for f in s["files"] if not os.path.exists(f[0])]
    if missing:
        print(json.dumps({"error": "missing sources", "examples": missing[:5]})); return 2
    with open(a.out, "w") as fh:
        json.dump(spec, fh, indent=1)
    print(json.dumps({"data_files": len(data), "meta_files": len(meta)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

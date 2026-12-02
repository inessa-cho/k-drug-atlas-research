#!/usr/bin/env python3
"""Build the stage_tree.py spec for an H4 run (two shards).

  python3 -I spec_h4_run.py --run-id <id> --work <main out> --repro <repro out> --jobs <dir> --code <dir>
         --input-ref <input_ref.json> --verification <dir> --out spec.json

shard-0001  h4_tokens.sqlite + tokens/ (expected hash = OUTPUT_MANIFEST)
shard-0002  reports/, OUTPUT_MANIFEST.sha256, code/, input/, job/ (+ job/repro/), verification/ (+ repro/)
"""
import argparse
import json
import os


def main() -> int:
    ap = argparse.ArgumentParser()
    for k in ("run-id", "work", "repro", "jobs", "code", "input-ref", "verification", "out"):
        ap.add_argument(f"--{k}", required=True)
    a = ap.parse_args()
    W, R = os.path.expanduser(a.work), os.path.expanduser(a.repro)
    with open(os.path.join(W, "OUTPUT_MANIFEST.sha256")) as fh:
        man = dict(reversed(l.rstrip("\n").split("  ", 1)) for l in fh if l.strip())
    data = [[os.path.join(W, p), p, h] for p, h in sorted(man.items()) if p == "h4_tokens.sqlite" or p.startswith("tokens/")]
    meta = [[os.path.join(W, p), p, h] for p, h in sorted(man.items()) if p.startswith("reports/")]
    meta += [[os.path.join(W, f), f, None] for f in ("OUTPUT_MANIFEST.sha256", "reports/resources.json")]
    meta.append([os.path.expanduser(a.input_ref), "input/input_ref.json", None])
    C = os.path.expanduser(a.code)
    meta += [[os.path.join(C, f), f"code/{f}", None] for f in sorted(os.listdir(C)) if f.endswith((".py", ".sh", ".json", ".txt"))]
    J = os.path.expanduser(a.jobs)
    for f in sorted(os.listdir(J)):
        meta.append([os.path.join(J, f), ("job/repro/" if "repro" in f.split("__")[0] else "job/") + f.split("__", 1)[1], None])
    V = os.path.expanduser(a.verification)
    for root, _, fs in os.walk(V):
        for f in sorted(fs):
            p = os.path.join(root, f); meta.append([p, "verification/" + os.path.relpath(p, V), None])
    for f in ("OUTPUT_MANIFEST.sha256", "reports/h4_report.json", "reports/resources.json"):
        meta.append([os.path.join(R, f), f"verification/repro/{os.path.basename(f)}", None])
    spec = {"run_id": a.run_id, "shards": {
        "shard-0001": {"info": {"kind": "h4_token_counts", "version": "h4-v1", "files": len(data)}, "files": data},
        "shard-0002": {"info": {"kind": "h4_reports_and_evidence", "version": "h4-v1"}, "files": meta}}}
    missing = [f[0] for s in spec["shards"].values() for f in s["files"] if not os.path.exists(f[0])]
    if missing:
        print(json.dumps({"error": "missing sources", "examples": missing[:5]})); return 2
    with open(a.out, "w") as fh:
        json.dump(spec, fh, indent=1)
    print(json.dumps({k: len(v["files"]) for k, v in spec["shards"].items()}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

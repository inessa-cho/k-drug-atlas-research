#!/usr/bin/env python3
"""Build the stage_tree.py spec for the E2 run (two shards). Stdlib only.

  python3 -I spec_e2_run.py --run-id <id> --work <.work> --code <~/.local/lib/kda-e2> --e1-code <~/.local/lib/kda-e1>
         --kda-state <~/.local/state/kda> --out spec.json

shard-0001  collected lease outputs: <phase>/leases/<lid>/{vectors.npy, ids.txt, MANIFEST.sha256, LEASE.json} (+ smoke/)
shard-0002  run.json / run-attempt-N.json, driver.log, cooldown.json, orphans.json, worker stderr logs, transfer.json,
            code_check*.sha256, input/ (sample + report), reports/, code/ (kda-e2 + e1_lib/model_sources), job/ (kda log + json)
Not staged: node-parrot/ (the Ray actor's node-local lease copies, byte-identical to the collected leases) and the
Darek / Marek staging lease copies (same content, collected and verified at Parrot) -> cleanup candidates.
"""
import argparse
import json
import os


def main() -> int:
    ap = argparse.ArgumentParser()
    for k in ("run-id", "work", "code", "e1-code", "kda-state", "out"):
        ap.add_argument(f"--{k}", required=True)
    a = ap.parse_args()
    W = os.path.expanduser(a.work); vec, meta = [], []
    for d, dirs, fs in os.walk(W):
        rel_d = os.path.relpath(d, W)
        if rel_d.split(os.sep)[0] == "node-parrot":
            dirs[:] = []; continue
        dirs.sort()
        for f in sorted(fs):
            p = os.path.join(d, f); rel = os.path.relpath(p, W)
            (vec if f"{os.sep}leases{os.sep}" in os.sep + rel else meta).append([p, rel, None])
    for base, sub, files in ((a.code, "code/kda-e2", None), (a.e1_code, "code/kda-e1", ("e1_lib.py", "model_sources.json", "make_sample.py"))):
        B = os.path.expanduser(base)
        for f in sorted(os.listdir(B)):
            if f.endswith((".py", ".json", ".sh", ".txt")) and (files is None or f in files):
                meta.append([os.path.join(B, f), f"{sub}/{f}", None])
    S = os.path.expanduser(a.kda_state)
    for sub in ("logs", "jobs"):
        d = os.path.join(S, sub)
        for f in sorted(os.listdir(d)) if os.path.isdir(d) else []:
            if f.startswith(a.run_id):
                meta.append([os.path.join(d, f), f"job/{sub}/{f}", None])
    spec = {"run_id": a.run_id, "shards": {
        "shard-0001": {"info": {"kind": "e2_lease_vectors", "version": "e2-v1", "files": len(vec),
                                "format": "<phase>/leases/<lid>/vectors.npy float32 (n x 768, L2-normalised, ids.txt order) + MANIFEST.sha256"},
                       "files": vec},
        "shard-0002": {"info": {"kind": "e2_results_and_evidence", "version": "e2-v1"}, "files": meta}}}
    missing = [f[0] for s in spec["shards"].values() for f in s["files"] if not os.path.exists(f[0])]
    if missing:
        print(json.dumps({"error": "missing", "examples": missing[:5]})); return 2
    with open(a.out, "w") as fh:
        json.dump(spec, fh, indent=1)
    print(json.dumps({k: {"files": len(v["files"]), "bytes": sum(os.path.getsize(f[0]) for f in v["files"])} for k, v in spec["shards"].items()}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

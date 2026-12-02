#!/usr/bin/env python3
"""Build the stage_tree.py spec for an E1 run (two shards). Stdlib only.

  python3 -I spec_e1_run.py --run-id <id> --work <.work/main> --code <~/.local/lib/kda-e1> --derived <derived dir>
         --kda-state <~/.local/state/kda> --out spec.json

shard-0001  sample vectors: groups/<gid>/<rid>.npy + .ids.txt (Parrot) and remote/marek/groups/... (Marek)
shard-0002  results and evidence: group.json/result.json/error.json/stdout/stderr, reports/, input/ (sample), export/ logs,
            marek-exporttest/ logs, remote/marek queue logs (+ aborted-attempt-1), evidence/ (Marek download manifest,
            fetch record, Marek job record), derived/<key>/EXPORT.json + sens/SENSITIVITY.json, code/, job/ (kda logs + job JSON)
Not staged: tmp/ (torch inductor cache, partial report), the ONNX files themselves (regenerable, 14.8G, hashes in EXPORT.json).
"""
import argparse
import json
import os

SKIP_DIRS = {"tmp"}


def walk(root, rel_prefix=""):
    for d, dirs, fs in os.walk(root):
        dirs[:] = sorted(x for x in dirs if x not in SKIP_DIRS)
        for f in sorted(fs):
            p = os.path.join(d, f)
            yield p, rel_prefix + os.path.relpath(p, root)


def main() -> int:
    ap = argparse.ArgumentParser()
    for k in ("run-id", "work", "code", "derived", "kda-state", "out"):
        ap.add_argument(f"--{k}", required=True)
    a = ap.parse_args()
    W = os.path.expanduser(a.work)
    vec, meta = [], []
    for p, rel in walk(W):
        is_vec = rel.endswith((".npy", ".ids.txt")) and "/groups/" in "/" + rel
        (vec if is_vec else meta).append([p, rel, None])
    D = os.path.expanduser(a.derived)
    for key in sorted(os.listdir(D)):
        for f in ("EXPORT.json", "sens/SENSITIVITY.json"):
            p = os.path.join(D, key, f)
            if os.path.exists(p):
                meta.append([p, f"derived/{key}/{f}", None])
    C = os.path.expanduser(a.code)
    meta += [[os.path.join(C, f), f"code/{f}", None] for f in sorted(os.listdir(C)) if f.endswith((".py", ".sh", ".json", ".txt"))]
    S = os.path.expanduser(a.kda_state)
    for sub in ("logs", "jobs"):
        d = os.path.join(S, sub)
        for f in sorted(os.listdir(d)) if os.path.isdir(d) else []:
            if f.startswith(a.run_id):
                meta.append([os.path.join(d, f), f"job/{sub}/{f}", None])
    spec = {"run_id": a.run_id, "shards": {
        "shard-0001": {"info": {"kind": "e1_sample_vectors", "version": "e1-v1", "files": len(vec),
                                "format": "<rid>.npy float32 (n x dim, L2-normalised) + <rid>.ids.txt (input_id order)"}, "files": vec},
        "shard-0002": {"info": {"kind": "e1_results_and_evidence", "version": "e1-v1"}, "files": meta}}}
    missing = [f[0] for s in spec["shards"].values() for f in s["files"] if not os.path.exists(f[0])]
    if missing:
        print(json.dumps({"error": "missing sources", "examples": missing[:5]})); return 2
    with open(a.out, "w") as fh:
        json.dump(spec, fh, indent=1)
    print(json.dumps({k: {"files": len(v["files"]), "bytes": sum(os.path.getsize(f[0]) for f in v["files"])}
                      for k, v in spec["shards"].items()}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

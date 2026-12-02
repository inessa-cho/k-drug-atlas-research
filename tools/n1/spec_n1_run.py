#!/usr/bin/env python3
"""Build the stage_tree.py spec for an N-1 run (same 23-shard layout as k-drug-atlas-20261127-n1-normalize-01).

  python3 -I spec_n1_run.py --run-id <id> --work <main out> --repro <repro out> --jobs <dir with job files>
         --code <dir with code files> --snapshot <snapshot.json> --verification <dir> --out spec.json

shard-0001..0022  one dataset each: <dataset>/part-*.jsonl.gz (expected hash = the run's OUTPUT_MANIFEST.sha256)
shard-0023        reports/, OUTPUT_MANIFEST.sha256, code/, input/, job/ (+ job/repro/), verification/
"""
import argparse
import glob
import json
import os

DATASETS = ["dur_age", "dur_combination", "dur_dose", "dur_duplication", "dur_duration", "dur_elderly", "dur_extended_release",
            "dur_pregnancy", "dur_product", "easy_drug", "hira_drug_price", "hira_herbal_drug_price",
            "hira_ingredient_classification", "hira_ingredient_classification_alpha", "ingredient_detail", "permit_detail",
            "permit_list", "pill_identification", "recall_drug_detail", "recall_drug_list", "recall_etc_detail", "recall_etc_list"]


def main() -> int:
    ap = argparse.ArgumentParser()
    for k in ("run-id", "work", "repro", "jobs", "code", "snapshot", "verification", "out"):
        ap.add_argument(f"--{k}", required=True)
    ap.add_argument("--normalizer-version", default="norm-v1.1")
    ap.add_argument("--input-snapshot", default="k-drug-atlas-raw-20261127-v2")
    a = ap.parse_args()
    W = os.path.expanduser(a.work)
    man = {}
    with open(os.path.join(W, "OUTPUT_MANIFEST.sha256")) as fh:
        for line in fh:
            if line.strip():
                h, p = line.rstrip("\n").split("  ", 1); man[p] = h
    shards, listed = {}, set()
    for i, ds in enumerate(DATASETS, 1):
        parts = sorted(glob.glob(os.path.join(W, ds, "part-*.jsonl.gz")))
        files = []
        for p in parts:
            rel = os.path.relpath(p, W); listed.add(rel)
            files.append([p, rel, man[rel]])
        shards[f"shard-{i:04d}"] = {"info": {"kind": "n1_normalized", "dataset": ds, "parts": len(parts), "schema": "kda-norm/v1",
                                             "normalizer_version": a.normalizer_version, "input_snapshot": a.input_snapshot},
                                    "files": files}
    meta = []
    for rel, h in sorted(man.items()):
        if rel not in listed:
            meta.append([os.path.join(W, rel), rel, h])            # reports/* in the manifest
    meta.append([os.path.join(W, "OUTPUT_MANIFEST.sha256"), "OUTPUT_MANIFEST.sha256", None])
    meta.append([os.path.join(W, "reports", "resources.json"), "reports/resources.json", None])
    for f in sorted(os.listdir(os.path.expanduser(a.code))):
        if f.endswith(".py"):
            meta.append([os.path.join(os.path.expanduser(a.code), f), f"code/{f}", None])
    meta.append([os.path.expanduser(a.snapshot), f"input/{os.path.basename(a.snapshot)}", None])
    J = os.path.expanduser(a.jobs)
    for f in sorted(os.listdir(J)):
        sub = "job/repro/" if "repro" in f.split("__")[0] else "job/"
        meta.append([os.path.join(J, f), sub + f.split("__", 1)[1], None])
    V = os.path.expanduser(a.verification)
    for root, _, fs in os.walk(V):
        for f in sorted(fs):
            p = os.path.join(root, f); meta.append([p, "verification/" + os.path.relpath(p, V), None])
    R = os.path.expanduser(a.repro)
    for f in ("OUTPUT_MANIFEST.sha256", "reports/n1_report.json", "reports/resources.json"):
        meta.append([os.path.join(R, f), f"verification/repro/{os.path.basename(f)}", None])
    shards["shard-0023"] = {"info": {"kind": "n1_reports_and_evidence", "normalizer_version": a.normalizer_version,
                                     "shard_map": {f"shard-{i:04d}": ds for i, ds in enumerate(DATASETS, 1)}},
                            "files": meta}
    missing = [f[0] for s in shards.values() for f in s["files"] if not os.path.exists(f[0])]
    if missing:
        print(json.dumps({"error": "missing sources", "examples": missing[:5]})); return 2
    with open(a.out, "w") as fh:
        json.dump({"run_id": a.run_id, "shards": shards}, fh, indent=1)
    print(json.dumps({"shards": len(shards), "data_parts": len(listed), "meta_files": len(meta)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Independent verification of an N-1 output directory (read-only). Stdlib only.

  python3 -I verify_n1.py --out <n1 dir> [--repro <second n1 dir>] [--sample-every 997]

Checks
  1. OUTPUT_MANIFEST.sha256 re-hash of every listed output file + no unlisted files (except resources.json)
  2. per dataset: output records == input records == download-manifest records (from the report)
  3. provenance trace: every Nth record (deterministic) is re-located in its raw file by (raw_path, raw_sha256, index);
     the raw record must equal the record reconstructed from `fields[*].raw` (+ raw_keys)
  4. reproducibility: OUTPUT_MANIFEST of --repro must be byte-identical
"""
import argparse, glob, gzip, hashlib, json, os, sys
import xml.etree.ElementTree as ET

SRC = os.path.expanduser("~/kdrug-download")


def canon(o):
    return json.dumps(o, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def raw_records(path):
    if path.endswith(".xml"):
        root = ET.fromstring(open(path, "rb").read())
        return [{e.tag: (e.text if e.text is not None else "") for e in it} for it in root.findall("./body/items/item")]
    d = json.load(open(path, encoding="utf-8"))
    return [it["item"] if isinstance(it, dict) and list(it) == ["item"] else it for it in d["body"]["items"] or []]


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--out", required=True); ap.add_argument("--repro")
    ap.add_argument("--sample-every", type=int, default=997)
    a = ap.parse_args(); res = {"out": a.out}
    # 1. manifest
    man = [l.split("  ", 1) for l in open(os.path.join(a.out, "OUTPUT_MANIFEST.sha256")).read().splitlines() if l]
    bad = [p for h, p in man if hashlib.sha256(open(os.path.join(a.out, p), "rb").read()).hexdigest() != h]
    listed = {p for _, p in man}
    actual = {os.path.relpath(os.path.join(r, f), a.out) for r, _, fs in os.walk(a.out) for f in fs}
    res["manifest"] = {"files": len(man), "sha_mismatch": len(bad), "unlisted": sorted(actual - listed - {"OUTPUT_MANIFEST.sha256", "reports/resources.json"})}
    # 2. counts
    rep = json.load(open(os.path.join(a.out, "reports", "n1_report.json")))
    counted = {}
    for ds in rep["datasets"]:
        n = 0
        for p in sorted(glob.glob(os.path.join(a.out, ds, "part-*.jsonl.gz"))):
            with gzip.open(p, "rt", encoding="utf-8") as fh:
                for _ in fh:
                    n += 1
        d = rep["datasets"][ds]
        counted[ds] = {"counted_output": n, "report_output": d["output_records"], "input": d["input_records"],
                       "manifest": d["manifest_records"], "ok": n == d["output_records"] == d["input_records"] == d["manifest_records"]}
    res["counts"] = {"all_ok": all(v["ok"] for v in counted.values()), "total_counted": sum(v["counted_output"] for v in counted.values()),
                     "per_dataset": counted}
    # 3. provenance trace (deterministic sample)
    cache, traced, ok, fails = {}, 0, 0, []
    k = 0
    for ds in rep["datasets"]:
        for p in sorted(glob.glob(os.path.join(a.out, ds, "part-*.jsonl.gz"))):
            with gzip.open(p, "rt", encoding="utf-8") as fh:
                for line in fh:
                    k += 1
                    if k % a.sample_every:
                        continue
                    r = json.loads(line); pv = r["_prov"]; rp = os.path.join(SRC, pv["raw_path"])
                    if rp not in cache:
                        b = open(rp, "rb").read()
                        cache.clear(); cache[rp] = (hashlib.sha256(b).hexdigest(), raw_records(rp)); del b
                    sha, recs = cache[rp]
                    km = pv.get("raw_keys", {})
                    recon = {km.get(f, f): v["raw"] for f, v in r["fields"].items()}
                    good = sha == pv["raw_sha256"] and canon(recs[pv["index"]]) == canon(recon)
                    traced += 1; ok += good
                    if not good and len(fails) < 10:
                        fails.append(r["rec_uid"])
    res["provenance_trace"] = {"sampled": traced, "matched": ok, "failures": fails, "every_nth": a.sample_every}
    # 4. reproducibility
    if a.repro:
        m1 = open(os.path.join(a.out, "OUTPUT_MANIFEST.sha256"), "rb").read()
        m2 = open(os.path.join(a.repro, "OUTPUT_MANIFEST.sha256"), "rb").read()
        l1 = dict(reversed(x.split("  ", 1)) for x in m1.decode().splitlines() if x)
        l2 = dict(reversed(x.split("  ", 1)) for x in m2.decode().splitlines() if x)
        res["reproducibility"] = {"identical_manifest": m1 == m2, "manifest_sha256": hashlib.sha256(m1).hexdigest(),
                                  "files": len(l1), "differing_files": sorted(p for p in l1 if l1.get(p) != l2.get(p))[:20],
                                  "only_in_one": sorted(set(l1) ^ set(l2))[:20]}
    print(json.dumps(res, ensure_ascii=False, indent=1))
    ok_all = (not bad and not res["manifest"]["unlisted"] and res["counts"]["all_ok"] and ok == traced
              and (not a.repro or res["reproducibility"]["identical_manifest"]))
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(main())

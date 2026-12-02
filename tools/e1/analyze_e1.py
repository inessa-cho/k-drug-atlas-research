#!/usr/bin/env python3
"""E1 analysis: throughput, batch/thread sweeps, length buckets, load/RAM, numerical consistency, full-corpus estimate.

  ~/Venvs/kda-embed/bin/python -I analyze_e1.py --work <work dir> --h4 <H4 run dir> --sources model_sources.json
      --out <work>/reports/e1_report.json

Reads groups/<gid>/result.json (+ <rid>.npy) of the local node and remote/<node>/groups/... (pulled results).
Consistency is cosine between rows of the same input id (vectors are L2-normalised), and top-10 neighbour
overlap with the S2000 documents used as queries against themselves (self excluded).
Full-corpus estimate: H4 V1 distinct inputs (truncated at the model's max length) x measured seconds per real token
by padded-length bucket of the main run (batches are length-sorted, as they would be for the corpus).
"""
from __future__ import annotations

import argparse
import gzip
import json
import os

import numpy as np

BUCKETS = ((0, 128), (128, 256), (256, 512), (512, 1024), (1024, 10 ** 9))


def bname(lo, hi):
    return f"{lo}-{hi - 1}" if hi < 10 ** 9 else f"{lo}+"


def load_groups(work):
    out = {}
    roots = [os.path.join(work, "groups")]
    rr = os.path.join(work, "remote")
    if os.path.isdir(rr):
        roots += [os.path.join(rr, n, "groups") for n in sorted(os.listdir(rr))]
    for root in roots:
        if not os.path.isdir(root):
            continue
        for gid in sorted(os.listdir(root)):
            p = os.path.join(root, gid, "result.json")
            if os.path.exists(p):
                r = json.load(open(p)); r["_dir"] = os.path.join(root, gid); out[gid] = r
            elif os.path.exists(os.path.join(root, gid, "error.json")):
                out[gid] = {"_error": json.load(open(os.path.join(root, gid, "error.json"))), "_dir": os.path.join(root, gid)}
    return out


def vec(g, rid):
    p = os.path.join(g["_dir"], f"{rid}.npy")
    if not os.path.exists(p):
        return None, None
    ids = open(os.path.join(g["_dir"], f"{rid}.ids.txt")).read().split()
    return np.load(p), ids


def cos_stats(a, ia, b, ib):
    if a is None or b is None:
        return None
    pos = {k: i for i, k in enumerate(ib)}
    common = [(i, pos[k]) for i, k in enumerate(ia) if k in pos]
    if not common:
        return None
    x = a[[i for i, _ in common]].astype(np.float64); y = b[[j for _, j in common]].astype(np.float64)
    c = (x * y).sum(1) / (np.linalg.norm(x, axis=1) * np.linalg.norm(y, axis=1))
    return {"n": len(common), "cos_min": float(c.min()), "cos_mean": float(c.mean()), "cos_p01": float(np.quantile(c, 0.01)),
            "max_abs": float(np.abs(x - y).max())}


def topk_overlap(a, ia, b, ib, k=10):
    if a is None or b is None or len(ia) < 50:
        return None
    pos = {x: i for i, x in enumerate(ib)}
    keep = [i for i, x in enumerate(ia) if x in pos]
    A = a[keep].astype(np.float32); B = b[[pos[ia[i]] for i in keep]].astype(np.float32)

    def nn(M):
        s = M @ M.T; np.fill_diagonal(s, -np.inf)
        return np.argsort(-s, axis=1)[:, :k]
    na, nb = nn(A), nn(B)
    ov = np.array([len(set(na[i]) & set(nb[i])) / k for i in range(len(keep))])
    return {"queries": len(keep), "k": k, "mean": float(ov.mean()), "min": float(ov.min()), "share_ge_0.9": float((ov >= 0.9).mean())}


def bucket_spt(batches):
    """seconds per real token by padded-length bucket."""
    out = {}
    for lo, hi in BUCKETS:
        bs = [b for b in batches if lo <= b[1] < hi]
        if bs:
            tok = sum(b[2] for b in bs); sec = sum(b[3] for b in bs)
            out[bname(lo, hi)] = {"batches": len(bs), "real_tokens": tok, "s": round(sec, 3), "tok_per_s": round(tok / sec, 2),
                                  "s_per_tok": sec / tok}
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    for k in ("work", "h4", "sources", "out"):
        ap.add_argument(f"--{k}", required=True)
    a = ap.parse_args()
    G = load_groups(a.work)
    src = json.load(open(a.sources))
    maxlen = {}
    for gid, g in G.items():
        if "spec" in g:
            maxlen[g["spec"]["key"]] = g["spec"]["max_len"]
    # H4 V1 population tokens per model (truncated) by bucket
    pop = {k: {bname(lo, hi): 0 for lo, hi in BUCKETS} for k in ("M3", "M4", "M5")}
    pop_n = {k: {bname(lo, hi): 0 for lo, hi in BUCKETS} for k in ("M3", "M4", "M5")}
    with gzip.open(os.path.join(a.h4, "shard-0001/tokens/input.jsonl.gz"), "rt") as fh:
        for line in fh:
            r = json.loads(line)
            if r["variant"] != "V1":
                continue
            for k in pop:
                n = min(r["tokens"][k], maxlen.get(k, 10 ** 9))
                for lo, hi in BUCKETS:
                    if lo <= n < hi:
                        pop[k][bname(lo, hi)] += n; pop_n[k][bname(lo, hi)] += 1
                        break
    rep = {"groups": {}, "errors": {}, "population_V1": {k: {"tokens_by_bucket": pop[k], "inputs_by_bucket": pop_n[k],
                                                             "tokens": sum(pop[k].values()), "inputs": sum(pop_n[k].values())} for k in pop}}
    for gid, g in G.items():
        if "_error" in g:
            rep["errors"][gid] = {"rc": g["_error"]["rc"], "last": (g["_error"]["stderr_tail"].strip().splitlines() or [""])[-1][:300]}
            continue
        gg = g["group"]
        rec = {"node": gg["node"], "model": gg["model"], "backend": gg["backend"], "precision": gg["precision"],
               "load": {k: g["load"].get(k) for k in ("cold_s", "warm_s", "first_batch_s", "cold_to_first_vector_s", "weight_bytes",
                                                       "rss_after_load_mb", "page_cache_dropped_files")},
               "peak_rss_mb": g["resources"]["peak_rss_mb"], "elapsed_s": g["resources"]["elapsed_s"],
               "cpu": {"model": g["cpu"]["model"], "flags": g["cpu"]["flags"]}, "versions": g.get("versions"),
               "load_info": {k: g["load"].get("load_info", {}).get(k) for k in ("class", "attn_implementation", "missing_keys",
                                                                                 "unexpected_keys", "mismatched_keys")}
               if gg["backend"] == "torch" else None,
               "runs": {}}
        temps = [s["temp_c"] for s in g["resources"]["samples"] if s.get("temp_c")]
        mhz = [s["mhz"] for s in g["resources"]["samples"] if s.get("mhz")]
        rec["thermal"] = {"temp_max_c": max(temps) if temps else None, "mhz_mean": round(sum(mhz) / len(mhz)) if mhz else None,
                          "mhz_min": min(mhz) if mhz else None}
        for r in g["runs"]:
            x = {"subset": r["spec"]["subset"], "n": r["n"], "batch": r["batch"], "threads": r["threads"], **r["summary"],
                 "tokenize_tok_per_s": round(r["summary"]["real_tokens"] / r["tokenize_s"], 1) if r["tokenize_s"] else None,
                 "truncated_inputs": r["truncated_inputs"], "nan": r["nan"], "norm_min": r["norm_min"], "norm_max": r["norm_max"],
                 "buckets": {k: {kk: v[kk] for kk in ("batches", "real_tokens", "tok_per_s")} for k, v in bucket_spt(r["batches"]).items()}}
            if r.get("passes"):
                tp = [p["tok_per_s"] for p in r["passes"]]
                x["stability"] = {"passes": len(tp), "first": tp[0], "last": tp[-1], "min": min(tp), "max": max(tp),
                                  "change_last_vs_first": round(tp[-1] / tp[0] - 1, 4), "duration_s": r["passes"][-1]["t_end"] - r["passes"][0]["t_end"],
                                  "temp_c": [p["temp_c"] for p in r["passes"]], "mhz": [p["mhz"] for p in r["passes"]]}
            rec["runs"][r["rid"]] = x
        rep["groups"][gid] = rec

    # consistency (a failed group is replaced by its retry group "<gid>r", if that completed)
    C = {}
    GA = dict(G)
    for gid in list(G):
        if "_error" in G[gid] and gid + "r" in G and "_error" not in G[gid + "r"]:
            GA[gid] = G[gid + "r"]

    def add(name, g1, r1, g2, r2, topk=False):
        if g1 in GA and g2 in GA and "_error" not in GA[g1] and "_error" not in GA[g2]:
            va, ia = vec(GA[g1], r1); vb, ib = vec(GA[g2], r2)
            s = cos_stats(va, ia, vb, ib)
            if s:
                C[name] = {"a": f"{g1}/{r1}", "b": f"{g2}/{r2}", **s}
                if topk:
                    C[name]["top10_overlap"] = topk_overlap(va, ia, vb, ib)
    for k in ("M3", "M4", "M5"):
        for node in ("P", "M"):
            t = f"{node}-{k}-torch"
            if t in G and "_error" not in G[t]:
                rids = [r["rid"] for r in G[t]["runs"]]
                for rid in rids:
                    if rid.startswith("bs-") and rid != "bs-1" and "bs-1" in rids:
                        add(f"{node}-{k} torch batch {rid} vs bs-1", t, "bs-1", t, rid)
                    if rid.startswith("th-") and rid != "th-ref":
                        add(f"{node}-{k} torch threads {rid} vs th-ref", t, "th-ref", t, rid)
        add(f"P-{k} ort-fp32 vs torch-fp32 (S300)", f"P-{k}-torch", "bs-16", f"P-{k}-ort32", "bs-16", topk=True)
        add(f"P-{k} ort-fp32 vs torch-fp32 (S300 bs8)", f"P-{k}-torch", "bs-8", f"P-{k}-ort32", "bs-8", topk=True)
        add(f"P-{k} ort-int8rr vs torch-fp32 (S300)", f"P-{k}-torch", "bs-16", f"P-{k}-ort8", "bs-16", topk=True)
        add(f"P-{k} ort-int8rr vs ort-fp32 (S300)", f"P-{k}-ort32", "bs-16", f"P-{k}-ort8", "bs-16")
        add(f"P-{k} ort-fp32 th-8 vs th-ref (S100)", f"P-{k}-ort32", "th-ref", f"P-{k}-ort32", "th-8")
        add(f"Marek vs Parrot {k} torch-fp32 (S300 bs16)", f"P-{k}-torch", "bs-16", f"M-{k}-torch", "bs-16", topk=True)
        add(f"Marek vs Parrot {k} torch-fp32 (S300 bs8)", f"P-{k}-torch", "bs-8", f"M-{k}-torch", "bs-8")
        add(f"P-{k} torch-bf16 vs fp32", f"P-{k}-torch", "th-ref", f"P-{k}-bf16", "bf16")
        # FP16 storage of the FP32 main vectors
        t = f"P-{k}-torch"
        if t in G and "_error" not in G[t]:
            v, ids = vec(G[t], "main")
            if v is not None:
                h = v.astype(np.float16).astype(np.float32)
                C[f"P-{k} fp16 storage vs fp32 (S2000)"] = {"a": f"{t}/main", "b": "fp16 round-trip", **cos_stats(v, ids, h, ids),
                                                            "top10_overlap": topk_overlap(v, ids, h, ids)}
    rep["consistency"] = C

    # full-corpus estimate per (node, model, backend/precision): main run, else best S300 run
    est = {}
    for gid, g in G.items():
        if "_error" in g:
            continue
        gg = g["group"]; k = gg["model"]
        runs = {r["rid"]: r for r in g["runs"]}
        r = runs.get("main") or max((x for x in g["runs"] if x["spec"]["subset"] == "S300"), key=lambda x: x["summary"]["tok_per_s"] or 0, default=None)
        if not r:
            continue
        spt = bucket_spt(r["batches"])
        secs, missing = 0.0, []
        fallback = r["summary"]["model_s"] / r["summary"]["real_tokens"]
        for b, tok in pop[k].items():
            if not tok:
                continue
            if b in spt:
                secs += tok * spt[b]["s_per_tok"]
            else:
                longer = [spt[x]["s_per_tok"] for x in spt]
                secs += tok * (max(longer) if longer else fallback); missing.append(b)
        est[gid] = {"node": gg["node"], "model": k, "backend": f"{gg['backend']}-{gg['precision']}", "from_run": r["rid"],
                    "batch": r["batch"], "threads": r["threads"], "tok_per_s_run": r["summary"]["tok_per_s"],
                    "corpus_tokens": sum(pop[k].values()), "hours_bucketed": round(secs / 3600, 2),
                    "hours_mean_rate": round(sum(pop[k].values()) / r["summary"]["tok_per_s"] / 3600, 2),
                    "buckets_extrapolated": missing}
    rep["full_corpus_estimate"] = est
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    with open(a.out, "w") as fh:
        json.dump(rep, fh, indent=1, sort_keys=True)
    print(json.dumps({"groups": len(rep["groups"]), "errors": rep["errors"], "consistency": len(C), "estimates": len(est)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

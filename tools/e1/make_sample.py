#!/usr/bin/env python3
"""E1 input sample: 2,000 distinct H4 V1 inputs, stratified by XLM-R token length, with nested S300 / S100 subsets.

  ~/Venvs/kda-embed/bin/python -I make_sample.py --h4 <H4 run dir> --n5 <N-5 run dir> --h4-code <dir with build_h4.py>
      --sources model_sources.json --hf-home <dir> --out sample.jsonl.gz --report sample_report.json [--seed 20261128]
      [--extra 8000 --extra-name S10K]   (E2: S2000 unchanged + N more inputs drawn proportionally from the rest)
      [--check-models M3,M4,M5]          (models whose token counts are rebuilt and compared with H4)

Strata (M3 = XLM-R tokenizer, with special tokens, no truncation, from H4 tokens/input.jsonl.gz):
  b0 <128, b1 128-255, b2 256-511, b3 >=512. Allocation proportional to the H4 V1 distinct-input distribution
  (largest remainder). Within a stratum: random.Random(seed).sample over input ids in sorted order.
Texts are rebuilt from the N-5 chunks with the H4 V1 rule (build_h4.build_input); every rebuilt text must hash to its
input id, and its token count must equal the H4 count for M3/M4/M5 (tokenizers, no truncation). Read-only inputs.
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import random
import sys
from collections import Counter

BOUNDS = (128, 256, 512)
SIZES = {"S2000": 2000, "S300": 300, "S100": 100}


def stratum(n: int) -> str:
    for i, b in enumerate(BOUNDS):
        if n < b:
            return f"b{i}"
    return f"b{len(BOUNDS)}"


def allocate(counts: dict[str, int], n: int) -> dict[str, int]:
    tot = sum(counts.values())
    raw = {k: n * v / tot for k, v in counts.items()}
    alloc = {k: int(x) for k, x in raw.items()}
    for k in sorted(raw, key=lambda k: (-(raw[k] - alloc[k]), k))[: n - sum(alloc.values())]:
        alloc[k] += 1
    return alloc


def stratified(ids_by: dict[str, list[str]], n: int, rng: random.Random) -> list[str]:
    alloc = allocate({k: len(v) for k, v in ids_by.items()}, n)
    out = []
    for k in sorted(ids_by):
        out += rng.sample(sorted(ids_by[k]), alloc[k])
    return sorted(out)


def main() -> int:
    ap = argparse.ArgumentParser()
    for k in ("h4", "n5", "h4-code", "sources", "hf-home", "out", "report"):
        ap.add_argument(f"--{k}", required=True)
    ap.add_argument("--seed", type=int, default=20261128)
    ap.add_argument("--extra", type=int, default=0); ap.add_argument("--extra-name", default="S10K")
    ap.add_argument("--check-models", default="M3,M4,M5")
    a = ap.parse_args()
    sys.path.insert(0, os.path.abspath(a.h4_code))
    import build_h4 as B  # clean_title, build_input, hid, gz_lines, doc_group

    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import e1_lib as L

    rng = random.Random(a.seed)
    pop = {}
    for r in B.gz_lines(os.path.join(a.h4, "shard-0001/tokens/input.jsonl.gz")):
        if r["variant"] == "V1":
            pop[r["input_id"]] = r
    by = {}
    for k, r in pop.items():
        by.setdefault(stratum(r["tokens"]["M3"]), []).append(k)
    s2000 = stratified(by, SIZES["S2000"], rng)
    sub_by = {}
    for k in s2000:
        sub_by.setdefault(stratum(pop[k]["tokens"]["M3"]), []).append(k)
    s300 = stratified(sub_by, SIZES["S300"], rng)
    s300_by = {}
    for k in s300:
        s300_by.setdefault(stratum(pop[k]["tokens"]["M3"]), []).append(k)
    s100 = stratified(s300_by, SIZES["S100"], rng)
    extra = []
    if a.extra:     # drawn after the E1 subsets with the same generator, so S2000/S300/S100 are identical to E1
        taken = set(s2000)
        rest_by = {k: [x for x in v if x not in taken] for k, v in by.items()}
        extra = stratified(rest_by, a.extra, rng)
    want = set(s2000) | set(extra)
    big = sorted(want)

    # rebuild V1 texts from N-5 (same rule as H4)
    N5 = os.path.abspath(a.n5)
    texts = {r["text_id"]: r["text"] for r in B.gz_lines(f"{N5}/shard-0002/chunks/chunk_text.jsonl.gz")}
    rows = sorted(B.gz_lines(f"{N5}/shard-0002/chunks/chunk.jsonl.gz"), key=lambda r: r["chunk_id"])
    rebuilt, first = {}, {}
    pop_group = Counter()
    for r in rows:
        body = texts[r["text_id"]]
        s = B.build_input(body, [B.clean_title(r.get("section_title_raw")), B.clean_title(r.get("article_title_raw"))])
        i = r["text_id"] if s == body else B.hid(s)
        if i not in first:
            first[i] = (B.doc_group(r["doc_type"]), r["kind"])
            pop_group[first[i][0]] += 1
        if i in want and i not in rebuilt:
            rebuilt[i] = s
    missing = want - set(rebuilt)
    if missing:
        raise SystemExit(f"{len(missing)} sample inputs not rebuilt")
    if len(first) != len(pop):
        raise SystemExit(f"rebuilt V1 population {len(first)} != H4 {len(pop)}")

    # token counts must match H4 exactly (no truncation here)
    src = json.load(open(a.sources))
    tok_check = {}
    for m in [x for x in src["models"] if x["key"] in a.check_models.split(",")]:
        spec = L.model_spec(src, m["key"], a.hf_home)
        tk = L.load_tokenizer(spec); tk.no_truncation()
        ks = sorted(want)
        lens = [len(e.ids) for e in tk.encode_batch([rebuilt[k] for k in ks], add_special_tokens=True)]
        bad = sum(1 for k, n in zip(ks, lens) if n != pop[k]["tokens"][m["key"]])
        tok_check[m["key"]] = {"checked": len(ks), "mismatch": bad}
        if bad:
            raise SystemExit(f"{m['key']}: {bad} token counts differ from H4")

    subsets = {"S2000": set(s2000), "S300": set(s300), "S100": set(s100)}
    names = ["S100", "S300", "S2000"]
    if extra:
        subsets[a.extra_name] = want; names.append(a.extra_name)
    with gzip.GzipFile(a.out, "wb", mtime=0) as gz:
        for k in (big if extra else s2000):
            r = pop[k]
            rec = {"input_id": k, "text_id": r["text_id"], "text": rebuilt[k], "stratum": stratum(r["tokens"]["M3"]),
                   "doc_group": first[k][0], "kind": first[k][1], "n_chunks": r["n_chunks"],
                   "tokens": {mk: r["tokens"][mk] for mk in ("M3", "M4", "M5")},
                   "subsets": [s for s in names if k in subsets[s]]}
            gz.write((json.dumps(rec, ensure_ascii=False, sort_keys=True) + "\n").encode())

    def dist(keys):
        c = Counter(stratum(pop[k]["tokens"]["M3"]) for k in keys)
        return {s: c[s] for s in sorted(c)}

    def tokstats(keys, mk):
        v = sorted(pop[k]["tokens"][mk] for k in keys)
        return {"n": len(v), "mean": round(sum(v) / len(v), 2), "p50": v[len(v) // 2], "max": v[-1], "sum": sum(v)}

    rep = {"version": L.E1_VERSION, "seed": a.seed, "bounds_M3_tokens": BOUNDS, "population_V1_distinct": len(pop),
           "population_strata": dist(pop), "population_doc_group": dict(sorted(pop_group.items())),
           "subsets": {n: {"size": len(s), "strata": dist(s), "doc_group": dict(sorted(Counter(first[k][0] for k in s).items())),
                           "tokens": {mk: tokstats(s, mk) for mk in ("M3", "M4", "M5")}} for n, s in subsets.items()},
           "population_tokens": {mk: tokstats(pop, mk) for mk in ("M3", "M4", "M5")},
           "token_check_vs_h4": tok_check, "sample_sha256": L.sha256_file(a.out)}
    with open(a.report, "w") as fh:
        json.dump(rep, fh, ensure_ascii=False, indent=1, sort_keys=True)
    print(json.dumps({k: rep[k] for k in ("population_V1_distinct", "population_strata", "token_check_vs_h4")}, ensure_ascii=False))
    print(json.dumps({n: v["strata"] for n, v in rep["subsets"].items()}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

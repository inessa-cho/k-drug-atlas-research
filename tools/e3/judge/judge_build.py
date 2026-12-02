#!/usr/bin/env python3
"""Build the V1 pilot judging pairs (no network, no cost).

  python3 -I judge_build.py --root <source runs> --v3 <e3-v3 data dir> --v2 <e3-v2 data dir> --out pairs.jsonl [--seed 20261129]
  python3 -I judge_build.py ... --extra-sentinels <sentinels.jsonl from e3_v3 run with another seed> --out pairs_extra.jsonl
      30 fresh check items (12 known_positive incl. up to 4 English, 9 known_negative, 9 keyword_trap) whose products and
      passages do not occur in the pilot (v3 sentinels or pilot real pairs); pair_id X001.., chunk "X".
  python3 -I judge_build.py ... --main --out pairs_main.jsonl
      C1 main-judging set (plan C): all 660 positive candidates + a 300-pair stratified negative audit (the 173 pilot negatives
      + 127 new) + the 100 template-audit pairs = 1,060 pairs; the 300 pilot real pairs are reused (chunk "P", not submitted),
      the 760 new pairs get chunks M01..M08.

One row per pilot item (100 sentinels + 300 real pairs from pilot_plan.jsonl): pair_id, group, sentinel kind/expected or
real-pair labels (roles, s0, rel_product), query, lang, asked product line, passage text (H4 V1 input text), passage
products, chunk (A/B, 200 each, deterministic shuffle) and a smoke flag (2 per judge: one keyword trap + the longest
real passage). Rows carry everything the judge sees, so the request is reproducible from this file alone.
"""
from __future__ import annotations

import argparse
import collections
import gzip
import json
import os
import random
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE)); sys.path.insert(0, HERE)
import e3_lib as L  # noqa: E402
import judge_common as C  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    for k in ("root", "v3", "v2", "out"):
        ap.add_argument(f"--{k}", required=True)
    ap.add_argument("--seed", type=int, default=20261129)
    ap.add_argument("--extra-sentinels"); ap.add_argument("--prompt", default="v1"); ap.add_argument("--main", action="store_true")
    ap.add_argument("--neg-audit", type=int, default=300); ap.add_argument("--main-chunks", type=int, default=8)
    a = ap.parse_args()
    D = L.Data(a.root)
    plan = [json.loads(l) for l in open(os.path.join(a.v3, "pilot_plan.jsonl"))]
    sent = {s["sentinel_id"]: s for s in (json.loads(l) for l in open(os.path.join(a.v3, "sentinels.jsonl")))}
    queue = {x["pair_id"]: x for x in (json.loads(l) for l in open(os.path.join(a.v3, "judge_queue.jsonl")))}
    queries = {q["qid"]: q for qs in ("curated", "template")
               for q in (json.loads(l) for l in open(os.path.join(a.v3, f"queries_{qs}.jsonl")))}
    corpus = {}
    with gzip.open(os.path.join(a.v2, "corpus.jsonl.gz"), "rt", encoding="utf-8") as fh:
        for line in fh:
            r = json.loads(line); corpus[r["docid"]] = r

    def pline(s):
        p = D.products.get(s)
        if not p:
            return f"item {s}"
        return f"{L.short_name(p['name'])} (item {s}) | {p['eng'] or '-'} | main ingredients: {', '.join(p['main_labels'][:6]) or '-'} | form: {p['form']}"

    def passage_products(items):
        items = sorted(items)
        if not items:
            return "shared text (DUR / recall text, not linked to a single product)"
        names = [f"{L.short_name(D.products[s]['name'])} (item {s})" for s in items[:5] if s in D.products]
        return "; ".join(names) + (f"; and {len(items) - 5} more products" if len(items) > 5 else "")

    if a.extra_sentinels:
        return build_extra(a, D, sent, queue, plan, pline, passage_products)
    if a.main:
        return build_main(a, D, queue, queries, corpus, plan, pline, passage_products)
    rows = []
    for it in plan:
        if it["group"] == "sentinel":
            s = sent[it["pilot_id"]]
            rows.append({"pair_id": s["sentinel_id"], "group": "sentinel", "sentinel_kind": s["kind"], "expected": s["expected"],
                         "query": s["query"], "lang": s["lang"], "asked": pline(s["item_seq"]), "docid": s["docid"],
                         "passage": D.inputs[s["docid"]]["text"], "passage_products": passage_products(D.inputs[s["docid"]]["items"]),
                         "query_set": "sentinel", "type": s["cat"], "keyword": s.get("keyword")})
        else:
            x = queue[it["pilot_id"]]; q = queries[x["qid"]]; t = q.get("targets") or {}
            if t.get("item_seqs"):
                asked = " AND ".join(pline(s) for s in t["item_seqs"][:2])
            elif t.get("ingredient_group"):
                asked = f"none (ingredient query: {q.get('ingredient')})"
            else:
                asked = "none"
            rows.append({"pair_id": x["pair_id"], "group": "real", "qid": x["qid"], "query_set": "curated", "type": q["type"],
                         "roles": x["roles"], "s0_text": x["s0_text"], "s0_product": x["s0_product"], "rel_product": x["rel_product"],
                         "stratum": it["stratum"], "query": q["text"], "lang": q["lang"], "asked": asked, "docid": x["docid"],
                         "passage": corpus[x["docid"]]["text"], "passage_products": passage_products(corpus[x["docid"]]["item_seqs"]),
                         "evidence_for_query": x["docid"] in (q.get("evidence") or [])})
    r = random.Random(f"{a.seed}:pilot-chunks")
    order = sorted(rows, key=lambda z: z["pair_id"]); r.shuffle(order)
    for i, z in enumerate(order):
        z["chunk"] = "A" if i < len(order) // 2 else "B"
    trap = sorted((z for z in rows if z.get("sentinel_kind") == "keyword_trap"), key=lambda z: z["pair_id"])[0]
    longest = max((z for z in rows if z["group"] == "real"), key=lambda z: (len(z["passage"]), z["pair_id"]))
    for z in rows:
        z["smoke"] = z["pair_id"] in (trap["pair_id"], longest["pair_id"])
        z["input_tokens_est"] = C.est_input_tokens(z)
    rows.sort(key=lambda z: z["pair_id"])
    with open(a.out, "w", encoding="utf-8") as fh:
        for z in rows:
            fh.write(json.dumps(z, ensure_ascii=False, sort_keys=True) + "\n")
    meta = {"version": C.VERSION, "pairs": len(rows), "sentinel": sum(1 for z in rows if z["group"] == "sentinel"),
            "real": sum(1 for z in rows if z["group"] == "real"), "chunks": {c: sum(1 for z in rows if z["chunk"] == c) for c in "AB"},
            "smoke": [z["pair_id"] for z in rows if z["smoke"]], "prompt_sha256": C.PROMPT_SHA, "schema_sha256": C.SCHEMA_SHA,
            "pairs_sha256": L.sha256_file(a.out), "input_tokens_est": {"mean": round(sum(z["input_tokens_est"] for z in rows) / len(rows), 1),
                                                                         "max": max(z["input_tokens_est"] for z in rows)}}
    with open(a.out + ".meta.json", "w") as fh:
        json.dump(meta, fh, indent=1)
    print(json.dumps(meta))
    return 0


def stratum(x):
    """Same definition as e3_v3 (pilot strata)."""
    r = x["roles"]
    role = "evidence" if "evidence" in r else "grade2" if "grade2" in r else "grade1" if "grade1" in r else \
        next((z[4:] for z in r if z.startswith("neg:")), "other")
    return f"{role}/{x['lang']}"


def pair_class(x):
    if x["query_set"] == "template":
        return "template"
    return "pos" if any(not t.startswith("neg:") for t in x["roles"]) else "neg"


def neg_source(x):
    return "bm25" if "neg:bm25" in x["roles"] else "rule"


def select_neg_audit(negs, pilot_ids, n_total, seed):
    """Stratified audit sample: keep the pilot negatives, then fill each stratum (hard-negative type x language) toward its
    proportional share of n_total; inside a stratum rotate over (rel_product, source) cells so every cell is covered."""
    r = random.Random(f"{seed}:neg-audit")
    by = {}
    for x in negs:
        by.setdefault(stratum(x), []).append(x)
    N = len(negs)
    target = {k: max(1, round(n_total * len(v) / N)) for k, v in by.items()}
    have = {k: [x for x in v if x["pair_id"] in pilot_ids] for k, v in by.items()}
    need = n_total - sum(len(v) for v in have.values())
    picks = []
    order = sorted(by, key=lambda k: -(target[k] - len(have[k])))
    deficit = {k: max(0, target[k] - len(have[k])) for k in by}
    while need > 0 and any(len(have[k]) < len(by[k]) for k in by):
        progressed = False
        for k in order:
            if need <= 0:
                break
            if deficit[k] <= 0 or len(have[k]) >= len(by[k]):
                continue
            cells = {}
            for x in sorted(by[k], key=lambda x: x["pair_id"]):
                if x["pair_id"] not in pilot_ids and x not in picks:
                    cells.setdefault((x["rel_product"], neg_source(x)), []).append(x)
            if not cells:
                continue
            counts = {c: sum(1 for y in have[k] if (y["rel_product"], neg_source(y)) == c) for c in cells}
            c = min(sorted(cells), key=lambda c: (counts[c], r.random()))
            x = r.choice(cells[c]); picks.append(x); have[k].append(x); deficit[k] -= 1; need -= 1; progressed = True
        if not progressed:      # every stratum reached its target: spread the remainder proportionally
            for k in by:
                deficit[k] += 1
    return picks, {k: {"population": len(by[k]), "target": target[k], "audited": len(have[k])} for k in sorted(by)}


def build_main(a, D, queue, queries, corpus, plan, pline, passage_products) -> int:
    pilot_ids = {it["pilot_id"] for it in plan if it["group"] == "real"}
    qs = list(queue.values())
    pos = [x for x in qs if pair_class(x) == "pos"]
    negs = [x for x in qs if pair_class(x) == "neg"]
    tmpl = [x for x in qs if pair_class(x) == "template"]
    new_negs, neg_strata = select_neg_audit(negs, pilot_ids, a.neg_audit, a.seed)
    chosen = pos + [x for x in negs if x["pair_id"] in pilot_ids] + new_negs + tmpl
    rows = []
    for x in chosen:
        q = queries[x["qid"]]; t = q.get("targets") or {}
        if t.get("item_seqs"):
            asked = " AND ".join(pline(s) for s in t["item_seqs"][:2])
        elif t.get("ingredient_group"):
            asked = f"none (ingredient query: {q.get('ingredient')})"
        else:
            asked = "none"
        rows.append({"pair_id": x["pair_id"], "group": "real", "qid": x["qid"], "query_set": x["query_set"], "split": x["split"], "type": q["type"],
                     "cls": pair_class(x), "roles": x["roles"], "s0_text": x["s0_text"], "s0_product": x["s0_product"], "rel_product": x["rel_product"],
                     "cat_match": x.get("cat_match"), "stratum": stratum(x), "neg_source": neg_source(x) if pair_class(x) == "neg" else None,
                     "query": q["text"], "lang": q["lang"], "asked": asked, "docid": x["docid"], "propagate_to": x.get("propagate_to") or [],
                     "passage": corpus[x["docid"]]["text"], "passage_products": passage_products(corpus[x["docid"]]["item_seqs"]),
                     "evidence_for_query": x["docid"] in (q.get("evidence") or []), "pilot_reused": x["pair_id"] in pilot_ids, "smoke": False})
    new = sorted((z for z in rows if not z["pilot_reused"]), key=lambda z: z["pair_id"])
    random.Random(f"{a.seed}:main-chunks").shuffle(new)
    k = a.main_chunks
    for i, z in enumerate(new):
        z["chunk"] = f"M{i * k // len(new) + 1:02d}"
    for z in rows:
        if z["pilot_reused"]:
            z["chunk"] = "P"
        z["input_tokens_est"] = C.est_input_tokens(z)
    rows.sort(key=lambda z: z["pair_id"])
    with open(a.out, "w", encoding="utf-8") as fh:
        for z in rows:
            fh.write(json.dumps(z, ensure_ascii=False, sort_keys=True) + "\n")
    cnt = lambda f: dict(sorted(collections.Counter(f(z) for z in rows).items()))  # noqa: E731
    meta = {"version": C.VERSION, "pairs": len(rows), "new": len(new), "pilot_reused": sum(z["pilot_reused"] for z in rows),
            "by_class": cnt(lambda z: z["cls"]), "by_class_new": dict(collections.Counter(z["cls"] for z in new)),
            "negatives_population": len(negs), "negatives_audited": sum(1 for z in rows if z["cls"] == "neg"),
            "negatives_unaudited": len(negs) - sum(1 for z in rows if z["cls"] == "neg"), "neg_audit_strata": neg_strata,
            "neg_audit_cells": cnt(lambda z: f"{z['rel_product']}|{z['neg_source']}" if z["cls"] == "neg" else "-"),
            "chunks": cnt(lambda z: z["chunk"]), "lang": cnt(lambda z: z["lang"]), "query_set": cnt(lambda z: z["query_set"]),
            "seed": a.seed, "pairs_sha256": L.sha256_file(a.out)}
    with open(a.out + ".meta.json", "w") as fh:
        json.dump(meta, fh, indent=1)
    print(json.dumps(meta))
    return 0


def build_extra(a, D, sent_v3, queue, plan, pline, passage_products) -> int:
    used_items = {s["item_seq"] for s in sent_v3.values()} | {x for s in sent_v3.values() for x in (s.get("doc_item_seqs") or [])} \
        | {s["doc_item_seq"] for s in sent_v3.values() if s.get("doc_item_seq")}
    used_docs = {s["docid"] for s in sent_v3.values()} | {queue[it["pilot_id"]]["docid"] for it in plan if it["group"] == "real"}
    cand = [json.loads(l) for l in open(a.extra_sentinels)]
    fresh = [s for s in cand if s["item_seq"] not in used_items and s["docid"] not in used_docs and (not s.get("doc_item_seq") or s["doc_item_seq"] not in used_items)]
    r = random.Random(f"{a.seed}:extra-sentinels")
    pick = []
    pos = sorted((s for s in fresh if s["kind"] == "known_positive"), key=lambda s: s["sentinel_id"]); r.shuffle(pos)
    en = [s for s in pos if s["lang"] == "en"][:4]
    pick += en + [s for s in pos if s not in en][:12 - len(en)]
    for k, n in (("known_negative", 9), ("keyword_trap", 9)):
        ks = sorted((s for s in fresh if s["kind"] == k), key=lambda s: s["sentinel_id"]); r.shuffle(ks); pick += ks[:n]
    if len(pick) != 30:
        raise SystemExit(f"only {len(pick)} fresh sentinels available")
    rows = []
    for n, s in enumerate(sorted(pick, key=lambda s: (s["kind"], s["sentinel_id"])), 1):
        z = {"pair_id": f"X{n:03d}", "group": "sentinel", "extra": True, "source_sentinel_id": s["sentinel_id"], "sentinel_kind": s["kind"],
             "expected": s["expected"], "query": s["query"], "lang": s["lang"], "asked": pline(s["item_seq"]), "docid": s["docid"],
             "passage": D.inputs[s["docid"]]["text"], "passage_products": passage_products(D.inputs[s["docid"]]["items"]),
             "query_set": "sentinel", "type": s["cat"], "keyword": s.get("keyword"), "chunk": "X", "smoke": False}
        z["input_tokens_est"] = C.est_input_tokens(z, a.prompt)
        rows.append(z)
    with open(a.out, "w", encoding="utf-8") as fh:
        for z in rows:
            fh.write(json.dumps(z, ensure_ascii=False, sort_keys=True) + "\n")
    meta = {"version": C.VERSION, "extra_sentinels": len(rows), "source": a.extra_sentinels, "source_sha256": L.sha256_file(a.extra_sentinels),
            "kinds": {k: sum(1 for z in rows if z["sentinel_kind"] == k) for k in ("known_positive", "known_negative", "keyword_trap")},
            "lang": {l: sum(1 for z in rows if z["lang"] == l) for l in ("ko", "en")}, "fresh_available": len(fresh),
            "overlap_with_pilot": {"items": 0, "docs": 0}, "pairs_sha256": L.sha256_file(a.out)}
    with open(a.out + ".meta.json", "w") as fh:
        json.dump(meta, fh, indent=1)
    print(json.dumps(meta))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

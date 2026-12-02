#!/usr/bin/env python3
"""E3 evaluation data (draft): queries, graded qrels, hard negatives, sub-corpus, dev/test split, TREC files, provenance.

  python3 -I e3_build.py --root <dir with the source runs> --queries <dir: silver_queries.jsonl, gold_candidates.jsonl>
      --gold-drafts gold_drafts_v1.tsv --out <dir> [--corpus-size 10000] [--seed 20261129] [--review-md <path>]

Documents = distinct H4 V1 inputs (docid = V1 input id; text = H4 V1 rule). Grades (text level):
  2  sections of the target product(s) in the query's section categories (DUR / recall: the linked rule / reason text;
     ingredient queries: every product whose main ingredient set is that ingredient)
  1  same sections of other products with the identical main-ingredient set (often the same text -> already 2)
  0  everything else
Product level: target item_seq = 2, other products of the same ingredient set = 1 (text-level positives that are
product-level negatives are the "same ingredient, other product" hard case).
qrels_full = corpus independent (all 188,680 inputs); qrels (sub) = qrels_full restricted to the sub-corpus.
Sub-corpus: answer evidence first (gold evidence sets in full; up to G2_CAP other grade-2 and G1_CAP grade-1 texts per
query), then hard negatives (similar product name, similar warning, conflicting condition, BM25), then random
negatives stratified by document group until --corpus-size. Every document records why it is there (reasons).
BM25 = char-bigram BM25 (k1 1.2, b 0.75) over all V1 inputs; per query top 50 non-positives are kept in
hard_negatives.jsonl, the top BM25_IN go into the corpus.
Split: connected components of queries that share a target product, an ingredient set or a grade>=1 text; components
are assigned dev/test (60/40) so no product, ingredient set or positive text is on both sides. test files are hashed
(sha256) into split.json and must not be used for model / format selection.
"""
from __future__ import annotations

import argparse
import collections
import csv
import gzip
import json
import math
import os
import random
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import e3_lib as L  # noqa: E402

G2_CAP, G1_CAP = 4, 3
SIM_NAME_PRODUCTS, SIM_NAME_DOCS, SIM_NAME_J = 4, 2, 0.4        # v1: 2, 2, 0.5
SIM_WARN, CONFLICT, BM25_IN, BM25_KEEP = 3, 4, 8, 50           # v1 CONFLICT 3
OTHER_FORM = 3                                                 # v2: same ingredient set, incompatible form/route
SUBCORPUS_UNANSWERABLE = 30                                    # v2: silver queries whose positives are withheld from the sub-corpus
COND = {"pregnancy", "pediatric", "elderly", "contraindication", "caution", "renal_hepatic"}


def compatible(f1, f2) -> bool:
    """Same route (oral / injection / external); external subtypes (eye, nose, inhalation, patch, skin...) must match."""
    r1, r2 = L.ROUTE_OF_FORM.get(f1, "other"), L.ROUTE_OF_FORM.get(f2, "other")
    return r1 == r2 and (r1 != "external" or f1 == f2) and r1 != "other"


def bigrams(s: str) -> list[str]:
    out = []
    for tok in re.findall(r"\w+", s.lower()):
        if len(tok) == 1:
            out.append(tok)
        else:
            out.extend(tok[i:i + 2] for i in range(len(tok) - 1))
    return out


def jacc(a: str, b: str) -> float:
    x, y = set(bigrams(a)), set(bigrams(b))
    return len(x & y) / len(x | y) if x and y else 0.0


class BM25:
    def __init__(self, docs: dict[str, str], vocab: set[str], k1=1.2, b=0.75):
        self.k1, self.b = k1, b
        self.post: dict[str, list] = collections.defaultdict(list)
        self.dl, n = {}, 0
        for d, t in docs.items():
            bg = bigrams(t); self.dl[d] = len(bg); n += 1
            c = collections.Counter(x for x in bg if x in vocab)
            for term, tf in c.items():
                self.post[term].append((d, tf))
        self.N = n; self.avg = sum(self.dl.values()) / max(n, 1)

    def search(self, q: str, k: int, exclude=frozenset()):
        sc = collections.defaultdict(float)
        for term in set(bigrams(q)):
            p = self.post.get(term)
            if not p:
                continue
            idf = math.log(1 + (self.N - len(p) + 0.5) / (len(p) + 0.5))
            for d, tf in p:
                sc[d] += idf * tf * (self.k1 + 1) / (tf + self.k1 * (1 - self.b + self.b * self.dl[d] / self.avg))
        top = sorted(((s, d) for d, s in sc.items() if d not in exclude), key=lambda x: (-x[0], x[1]))[:k]
        return [(d, round(s, 4)) for s, d in top]


EVAL_PROTOCOL = """# E3 evaluation protocol ({version})

- Report **gold** (human-reviewed, `queries_gold.jsonl`) and **silver** (template, `queries_silver.jsonl`) results
  **separately**. Never pool them into one number; the headline number is gold test.
- dev = model / input-format / parameter selection. test = once, for the final decision; its files are hashed in
  `split.json` (locked after the gold review).
- Text level: `qrels_<group>_<split>.trec` (sub-corpus) and `qrels_full_<group>_<split>.trec` (full corpus, for E4).
  Product level: `qrels_product_<group>_<split>.tsv` (target product 2, same ingredient + compatible form 1).
- Unanswerable queries (`answerable_sub = false`) have no qrels in the sub-corpus file and are scored for abstention:
  - `unanswerable_scope = "dataset"`: no text in the whole corpus answers them (price, purchase, absent substances).
  - `unanswerable_scope = "subcorpus"`: answerable in the full corpus (see qrels_full) but their positives are withheld
    from the sub-corpus; they test evidence-sufficiency / stopping behaviour when the evidence is missing.
- Hard negatives are listed per query and type in `hard_negatives.jsonl`; documents record why they are in the corpus
  (`reasons`). Do not use `reasons` or `hard_negatives.jsonl` as retrieval features.
- Grade 1 requires the same main-ingredient set **and** a compatible dosage form; the same ingredient in another form or
  route is a graded-0 hard negative (`same_ingredient_other_form`).
"""


def main() -> int:
    ap = argparse.ArgumentParser()
    for k in ("root", "queries", "gold-drafts", "out"):
        ap.add_argument(f"--{k}", required=True)
    ap.add_argument("--corpus-size", type=int, default=10000); ap.add_argument("--seed", type=int, default=20261129)
    ap.add_argument("--review-md"); ap.add_argument("--code-commit", default="")
    a = ap.parse_args()
    rng = random.Random(a.seed)
    D = L.Data(a.root)
    if D.v1_mismatch:
        raise SystemExit(f"V1 rebuild mismatch {D.v1_mismatch}")
    silver = [json.loads(l) for l in open(os.path.join(a.queries, "silver_queries.jsonl"))]
    cand = {q["qid"]: json.loads(json.dumps(q)) for q in (json.loads(l) for l in open(os.path.join(a.queries, "gold_candidates.jsonl")))}
    gold = []
    for r in csv.DictReader(open(a.gold_drafts), delimiter="\t"):
        q = cand[r["qid"]]
        q.update({"text": r["text"].strip(), "lang": r["lang"], "template": None, "status": "draft", "drafted_by": "claude",
                  "reviewed_by": None, "evidence": [x for x in (r["evidence"] or "").split(",") if x]})
        gold.append(q)
    for q in silver:
        q["status"] = "auto"
    Q = gold + silver
    ingr_of = {s: tuple(p["main"]) for s, p in D.products.items() if p["main"]}

    # ---------------- graded qrels (corpus independent)
    errors = []
    for q in Q:
        t = q["targets"]; g2, g1, p2, p1, oth = set(), set(), set(), set(), set()
        q["answerable"] = t is not None
        q["answerable_full"] = q["answerable_sub"] = t is not None
        q["unanswerable_scope"] = None if t is not None else "dataset"
        q["eval_group"] = q["source"]
        if t:
            cats = t["cats"]
            if "texts" in t:
                g2 |= set(t["texts"]); p2 |= set(t.get("item_seqs", []))
                for s in t.get("item_seqs", []):
                    for c in t.get("grade1_cats", []):
                        g1 |= D.pcat.get(s, {}).get(c, set())
            elif "ingredient_group" in t:
                items = D.by_ingr.get(tuple(t["ingredient_group"]), set())
                p2 |= items
                for s in items:
                    for c in cats:
                        g2 |= D.pcat.get(s, {}).get(c, set())
            else:
                for s in t["item_seqs"]:
                    p2.add(s)
                    for c in cats:
                        g2 |= D.pcat.get(s, {}).get(c, set())
                    fs = D.products[s]["form"]
                    for o in D.by_ingr.get(ingr_of.get(s, ()), set()) - set(t["item_seqs"]):
                        if compatible(fs, D.products[o]["form"]):
                            p1.add(o)
                            for c in cats:
                                g1 |= D.pcat.get(o, {}).get(c, set())
                        else:
                            for c in cats:
                                oth |= D.pcat.get(o, {}).get(c, set())
            g1 -= g2
            if not g2:
                errors.append((q["qid"], "no grade-2 text"))
        q["_g2"], q["_g1"], q["_p2"], q["_p1"], q["_oth"] = g2, g1, p2, p1, oth - g2 - g1
        if q["source"] == "gold" and q["answerable"]:
            bad = [e for e in q["evidence"] if e not in g2]
            if bad or not q["evidence"]:
                errors.append((q["qid"], f"evidence not grade 2: {bad or 'none'}"))
            q["evidence_sets"] = [[e] for e in q["evidence"]]
            q["sufficiency"] = "any one evidence text answers the question (Claude draft; user review)"
        elif q["answerable"]:
            q["evidence_sets"] = None
            q["sufficiency"] = "approximate: any grade-2 text (template query, not reviewed)"
        else:
            q["evidence_sets"] = []; q["sufficiency"] = "unanswerable (dataset): no text in the full corpus answers it"
    for qid, why in errors:
        print("ERROR", qid, why)
    if errors:
        raise SystemExit(f"{len(errors)} qrel errors")

    # ---------------- v2: sub-corpus-unanswerable silver queries (positives withheld from the sub-corpus only)
    need_pos = collections.Counter()
    for q in Q:
        for d in q["_g2"] | q["_g1"] | set(q.get("evidence") or []):
            need_pos[d] += 1
    cand_su = [q for q in silver if q["answerable"] and q["type"] in ("efficacy", "dosage", "adverse", "interaction", "contraindication", "recall")
               and all(need_pos[d] == 1 for d in q["_g2"] | q["_g1"])]
    cand_su.sort(key=lambda q: q["qid"])
    withheld = set()
    for q in random.Random(f"{a.seed}:su").sample(cand_su, min(SUBCORPUS_UNANSWERABLE, len(cand_su))):
        q["answerable_sub"] = False; q["unanswerable_scope"] = "subcorpus"
        q["sufficiency"] = "unanswerable in the sub-corpus (its positives are withheld); answerable in the full corpus (qrels_full)"
        withheld |= q["_g2"] | q["_g1"]

    # ---------------- BM25 over all V1 inputs (vocabulary = query bigrams)
    vocab = {x for q in Q for x in bigrams(q["text"])}
    bm = BM25({d: i["text"] for d, i in D.inputs.items()}, vocab)

    # ---------------- sub-corpus
    reasons: dict[str, set] = collections.defaultdict(set)

    def take(docs, why, cap=None, order=None):
        docs = [d for d in (sorted(docs, key=order) if order else sorted(docs)) if d not in withheld]
        if cap is not None and len(docs) > cap:
            docs = rng.sample(docs, cap)
        for d in docs:
            reasons[d].add(why)
        return docs

    hard = {}
    by_first = collections.defaultdict(list)      # products with chunks, by first character of the short name
    for o in sorted(D.pcat):
        pr = D.products.get(o)
        on = L.short_name(pr["name"] or "") if pr else ""
        if on:
            by_first[on[0]].append((o, on, set(bigrams(on)), L.base_name(pr["name"])))
    for q in Q:
        ex = q["_g2"] | q["_g1"]
        if q["source"] == "gold" and q["answerable"]:
            take(q["evidence"], f"evidence:{q['qid']}")
            take(q["_g2"] - set(q["evidence"]), f"grade2:{q['qid']}", G2_CAP)
        elif q["answerable_sub"]:
            take(q["_g2"], f"grade2:{q['qid']}", G2_CAP)
        if q["answerable_sub"]:
            take(q["_g1"], f"hard:same_ingredient:{q['qid']}", G1_CAP)
        hn = {"same_ingredient": sorted(q["_g1"])[:50]}
        oth = take(q["_oth"], f"hard:same_ingredient_other_form:{q['qid']}", OTHER_FORM)
        hn["same_ingredient_other_form"] = oth
        t = q["targets"] or {}
        cats = t.get("cats", ["efficacy"]); items = t.get("item_seqs") or ([q["about_item_seq"]] if q.get("about_item_seq") else [])
        # similar product names (different ingredient set)
        sim = []
        for s in items:
            nm = L.short_name(D.products[s]["name"]); bn = L.base_name(D.products[s]["name"]); ig = ingr_of.get(s)
            cands = []; nb = set(bigrams(nm))
            for o, on, ob, obn in by_first.get(nm[:1], ()):
                if o in items or ingr_of.get(o) == ig:
                    continue
                j = 1.0 if obn == bn else (len(nb & ob) / len(nb | ob) if nb and ob else 0.0)
                if j < SIM_NAME_J and len(bn) >= 3 and obn[:3] == bn[:3]:
                    j = SIM_NAME_J                                   # same brand stem, different ingredients
                if j >= SIM_NAME_J:
                    cands.append((-j, o))
            for _, o in sorted(cands)[:SIM_NAME_PRODUCTS]:
                docs = sorted({v for c in cats for v in D.pcat[o].get(c, ())} or {v for vs in D.pcat[o].values() for v in vs})[:SIM_NAME_DOCS]
                sim += [(d, o) for d in docs if d not in ex]
        hn["similar_name"] = [{"docid": d, "item_seq": o} for d, o in sim]
        take([d for d, _ in sim], f"hard:similar_name:{q['qid']}")
        # BM25
        top = bm.search(q["text"], BM25_KEEP + len(ex), exclude=ex)[:BM25_KEEP]
        hn["bm25"] = [{"docid": d, "score": s} for d, s in top]
        take([d for d, _ in top[:BM25_IN]], f"hard:bm25:{q['qid']}", order=lambda d: [x[0] for x in top].index(d))
        # similar warning: BM25-ranked texts of the same section category, other ingredient set
        igs = {ingr_of.get(s) for s in items}
        sw = [d for d, _ in top if set(cats) & D.inputs[d]["cats"] and not ({ingr_of.get(s) for s in D.inputs[d]["items"]} & igs)][:SIM_WARN]
        hn["similar_warning"] = sw
        take(sw, f"hard:similar_warning:{q['qid']}")
        # conflicting conditions: other population (age, pregnancy, renal/hepatic) of the same product or of a same-ingredient,
        # same-form product; other route/form for dosage; another strength of the same ingredient and form for dosage
        conf = []
        if set(cats) & COND:
            for s in items:
                for c in sorted(COND - set(cats)):
                    conf += sorted(D.pcat.get(s, {}).get(c, ()))[:1]
                for o in sorted(D.by_ingr.get(ingr_of.get(s, ()), set()) - set(items)):
                    if compatible(D.products[s]["form"], D.products[o]["form"]):
                        for c in sorted(COND - set(cats)):
                            conf += sorted(D.pcat.get(o, {}).get(c, ()))[:1]
                    if len(conf) >= 2 * CONFLICT:
                        break
        if "dosage" in cats:
            for s in items:
                for o in sorted(D.by_ingr.get(ingr_of.get(s, ()), set()) - set(items)):
                    if not compatible(D.products[s]["form"], D.products[o]["form"]):
                        conf += sorted(D.pcat.get(o, {}).get("dosage", ()))[:1]
                    if len(conf) >= 2 * CONFLICT:
                        break
        conf = [d for d in dict.fromkeys(conf) if d not in ex][:CONFLICT]
        hn["conflicting_condition"] = conf
        take(conf, f"hard:conflicting_condition:{q['qid']}")
        hard[q["qid"]] = hn
    n_before_random = len(reasons)
    # random negatives, stratified by document group
    pool = [d for d in sorted(D.inputs) if d not in reasons and d not in withheld]
    groups = collections.defaultdict(list)
    for d in pool:
        groups[sorted(D.inputs[d]["doc_types"])[0].split(":")[0]].append(d)
    need = max(0, a.corpus_size - len(reasons)); tot = sum(len(v) for v in groups.values())
    for g, docs in sorted(groups.items()):
        k = round(need * len(docs) / tot)
        for d in rng.sample(docs, min(k, len(docs))):
            reasons[d].add("random")
    corpus = sorted(reasons)

    # ---------------- split (components)
    parent = {}

    def find(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]; x = parent[x]
        return x

    def union(x, y):
        parent[find(x)] = find(y)

    for q in Q:
        keys = [f"p:{s}" for s in q["_p2"]] + [f"i:{'|'.join(ingr_of[s])}" for s in q["_p2"] if s in ingr_of] + \
               [f"t:{d}" for d in q["_g2"] | q["_g1"]]
        if q.get("about_item_seq"):
            s0 = q["about_item_seq"]; keys += [f"p:{s0}"] + ([f"i:{'|'.join(ingr_of[s0])}"] if s0 in ingr_of else [])
        union(f"q:{q['qid']}", f"q:{q['qid']}")
        for k in keys:
            union(f"q:{q['qid']}", k)
    comps = collections.defaultdict(list)
    for q in Q:
        comps[find(f"q:{q['qid']}")].append(q)
    order = sorted(comps.values(), key=lambda c: (-len(c), c[0]["qid"]))
    cnt = {"dev": collections.Counter(), "test": collections.Counter()}
    share = {"dev": 0.6, "test": 0.4}
    tot_src = collections.Counter((q["source"], q["type"]) for q in Q)
    for c in order:
        comp = collections.Counter((q["source"], q["type"]) for q in c)

        def deficit(sp):
            return sum(v * (share[sp] * tot_src[k] - cnt[sp][k]) for k, v in comp.items())
        sp = max(("dev", "test"), key=lambda s: (deficit(s), s == "dev"))
        for q in c:
            q["split"] = sp
        cnt[sp].update(comp)

    # ---------------- write
    os.makedirs(a.out, exist_ok=True)
    cs = set(corpus)

    def qout(q):
        o = {k: v for k, v in q.items() if not k.startswith("_") and k not in ("evidence",)}
        o["evidence"] = q.get("evidence") if q["source"] == "gold" else None
        o["n_grade2_full"], o["n_grade1_full"] = len(q["_g2"]), len(q["_g1"])
        o["n_grade2_corpus"], o["n_grade1_corpus"] = len(q["_g2"] & cs), len(q["_g1"] & cs)
        o["target_products"] = sorted(q["_p2"])
        o["n_other_form_full"] = len(q["_oth"])
        return o

    files = {}

    def w(name, lines):
        p = os.path.join(a.out, name)
        op = gzip.open(p, "wt", encoding="utf-8") if name.endswith(".gz") else open(p, "w", encoding="utf-8")
        with op as fh:
            for x in lines:
                fh.write(x if isinstance(x, str) else json.dumps(x, ensure_ascii=False, sort_keys=True) + "\n")
        files[name] = p

    for src in ("gold", "silver"):
        qs = [q for q in Q if q["source"] == src]
        w(f"queries_{src}.jsonl", [qout(q) for q in qs])
        for sp in ("dev", "test"):
            sq = [q for q in qs if q["split"] == sp]
            w(f"qrels_{src}_{sp}.trec", [f"{q['qid']} 0 {d} {g}\n" for q in sq if q["answerable_sub"] for g, ds in ((2, q["_g2"]), (1, q["_g1"])) for d in sorted(ds & cs)])
            w(f"qrels_full_{src}_{sp}.trec", [f"{q['qid']} 0 {d} {g}\n" for q in sq for g, ds in ((2, q["_g2"]), (1, q["_g1"])) for d in sorted(ds)])
            w(f"qrels_product_{src}_{sp}.tsv", [f"{q['qid']}\t{s}\t{g}\n" for q in sq for g, ss in ((2, q["_p2"]), (1, q["_p1"])) for s in sorted(ss)])
    w("hard_negatives.jsonl", [{"qid": k, **v} for k, v in sorted(hard.items())])
    w("corpus.jsonl.gz", [{"docid": d, "text": D.inputs[d]["text"], "item_seqs": sorted(D.inputs[d]["items"]), "cats": sorted(D.inputs[d]["cats"]),
                           "doc_types": sorted(D.inputs[d]["doc_types"]), "n_chunks": D.inputs[d]["n_chunks"], "tokens": D.tokens[d],
                           "reasons": sorted(reasons[d])} for d in corpus])

    # ---------------- checks
    chk = {}
    miss = [(q["qid"], e) for q in Q for s in (q.get("evidence_sets") or []) for e in s if e not in cs]
    chk["evidence_in_corpus"] = {"ok": not miss, "missing": miss[:20]}
    no_pos = [q["qid"] for q in Q if q["answerable_sub"] and not (q["_g2"] & cs)]
    su_leak = [q["qid"] for q in Q if q["unanswerable_scope"] == "subcorpus" and ((q["_g2"] | q["_g1"]) & cs)]
    chk["subcorpus_unanswerable_have_no_positive_in_corpus"] = {"ok": not su_leak, "n": sum(1 for q in Q if q["unanswerable_scope"] == "subcorpus"), "leak": su_leak[:10]}
    g1_bad = [q["qid"] for q in Q if q["targets"] and q["targets"].get("item_seqs") and "texts" not in q["targets"] and "ingredient_group" not in q["targets"]
              and any(not compatible(D.products[q["targets"]["item_seqs"][0]]["form"], D.products[o]["form"]) for o in q["_p1"])]
    chk["grade1_products_form_compatible"] = {"ok": not g1_bad, "bad": g1_bad[:10]}
    chk["every_answerable_query_has_grade2_in_corpus"] = {"ok": not no_pos, "missing": no_pos[:20]}
    leak = [(q["qid"], d) for q in Q for d in (x["docid"] for x in hard[q["qid"]]["bm25"]) if d in q["_g2"] | q["_g1"]]
    chk["no_positive_in_bm25_negatives"] = {"ok": not leak, "examples": leak[:10]}
    side = collections.defaultdict(set)
    for q in Q:
        for s in q["_p2"] | ({q["about_item_seq"]} if q.get("about_item_seq") else set()):
            side[f"p:{s}"].add(q["split"])
            if s in ingr_of:
                side[f"i:{ingr_of[s]}"].add(q["split"])
        for d in q["_g2"] | q["_g1"]:
            side[f"t:{d}"].add(q["split"])
    both = [k for k, v in side.items() if len(v) > 1]
    chk["dev_test_disjoint_products_ingredients_texts"] = {"ok": not both, "shared": both[:20]}
    abs_q = [q for q in Q if q.get("absent_names")]
    blob = None
    if abs_q:
        blob = "\n".join(i["text"] for i in D.inputs.values()).lower() + "\n".join(f"{p['name']} {p['eng']}" for p in D.products.values()).lower()
    chk["absent_substances_absent"] = {"ok": all(n not in blob for q in abs_q for n in q["absent_names"]) if abs_q else True, "n": len(abs_q)}
    chk["corpus_size"] = len(corpus); chk["before_random"] = n_before_random
    chk["ok"] = all(v["ok"] for v in chk.values() if isinstance(v, dict))
    R = collections.Counter(r.split(":")[0] + (":" + r.split(":")[1] if r.startswith("hard") else "") for d in corpus for r in reasons[d])
    stats = {"queries": len(Q), "by_source": collections.Counter(q["source"] for q in Q),
             "by_split_source": {sp: dict(collections.Counter(q["source"] for q in Q if q["split"] == sp)) for sp in ("dev", "test")},
             "by_type": {src: dict(collections.Counter(q["type"] for q in Q if q["source"] == src)) for src in ("gold", "silver")},
             "by_lang": dict(collections.Counter(q["lang"] for q in Q)), "unanswerable": sum(1 for q in Q if not q["answerable"]),
             "unanswerable_scope": {src: dict(collections.Counter(str(q["unanswerable_scope"]) for q in Q if q["source"] == src)) for src in ("gold", "silver")},
             "by_lang_source": {src: dict(collections.Counter(q["lang"] for q in Q if q["source"] == src)) for src in ("gold", "silver")},
             "hard_negatives_per_query": {k: round(sum(len(h.get(k, [])) for h in hard.values()) / len(hard), 2)
                                          for k in ("same_ingredient", "same_ingredient_other_form", "similar_name", "similar_warning", "conflicting_condition", "bm25")},
             "components": len(comps), "largest_component": max(len(c) for c in comps.values()),
             "corpus": len(corpus), "corpus_reasons": dict(R), "corpus_doc_group": dict(collections.Counter(sorted(D.inputs[d]["doc_types"])[0].split(":")[0] for d in corpus)),
             "corpus_tokens_M4": sum(min(D.tokens[d]["M4"], 8192) for d in corpus),
             "grade2_full_median": sorted(len(q["_g2"]) for q in Q if q["answerable"])[len([q for q in Q if q["answerable"]]) // 2]}
    test_hash = {n: L.sha256_file(p) for n, p in files.items() if "_test." in n}
    split = {"rule": "connected components (shared product, ingredient set or grade>=1 text); dev 0.6 / test 0.4 by (source, type)",
             "seed": a.seed, "test_files_sha256": test_hash, "counts": {sp: dict(c) for sp, c in ((s, collections.Counter(f"{k[0]}:{k[1]}" for k in cnt[s].elements())) for s in cnt)}}
    prov = {"version": L.E3_VERSION, "status": "draft (gold not reviewed; silver automatic)", "seed": a.seed, "code_commit": a.code_commit,
            "sources": {k: {"run_id": v[0], "files": v[1]} for k, v in L.SRC.items()}, "source_sha256": D.source_hashes(),
            "chunk_set": "struct-article-v1:8c40818decf3", "input_rule": "H4 V1 (body + section > article titles), docid = V1 input id",
            "caps": {"G2_CAP": G2_CAP, "G1_CAP": G1_CAP, "SIM_NAME_PRODUCTS": SIM_NAME_PRODUCTS, "SIM_NAME_J": SIM_NAME_J, "SIM_WARN": SIM_WARN,
                     "CONFLICT": CONFLICT, "OTHER_FORM": OTHER_FORM, "SUBCORPUS_UNANSWERABLE": SUBCORPUS_UNANSWERABLE, "BM25_IN": BM25_IN, "BM25_KEEP": BM25_KEEP},
            "grading": "grade 1 = same main-ingredient set AND compatible dosage form (same route; external subtypes equal); "
                       "same ingredient with another form/route = hard negative (grade 0)",
            "previous_version": {"version": "e3-v1", "rsm_run": "k-drug-atlas-20261129-e3-data-draft-01", "code_commit": "66e2dca"}, "bm25": "char bigram, k1 1.2, b 0.75, all 188,680 V1 inputs",
            "files_sha256": {n: L.sha256_file(p) for n, p in files.items()}}
    for name, obj in (("CHECKS.json", chk), ("STATS.json", stats), ("split.json", split), ("PROVENANCE.json", prov)):
        with open(os.path.join(a.out, name), "w") as fh:
            json.dump(obj, fh, ensure_ascii=False, indent=1, sort_keys=True, default=lambda x: dict(x) if isinstance(x, collections.Counter) else sorted(x))
    # ---------------- evaluation protocol + gold review bundle (input of tools/e3/review_server.py; never edited in place)
    with open(os.path.join(a.out, "EVAL_PROTOCOL.md"), "w") as fh:
        fh.write(EVAL_PROTOCOL.format(version=L.E3_VERSION))
    def dinfo(d, grade):
        inp = D.inputs[d]
        return {"docid": d, "grade": grade, "in_corpus": d in cs, "withheld": d in withheld, "text": inp["text"][:6000],
                "items": [{"item_seq": x, "name": L.short_name(D.products[x]["name"]) if x in D.products else None} for x in sorted(inp["items"])[:8]],
                "n_items": len(inp["items"]), "cats": sorted(inp["cats"]), "doc_types": sorted(inp["doc_types"]), "chunk_ids": inp.get("chunk_ids", [])[:10],
                "n_chunks": inp["n_chunks"], "tokens_M4": D.tokens[d]["M4"]}
    bundle = {"version": L.E3_VERSION, "dataset": os.path.basename(os.path.abspath(a.out)), "source_sha256": prov["files_sha256"], "queries": []}
    for q in gold:
        ev = list(q.get("evidence") or [])
        g2o = sorted(q["_g2"] - set(ev), key=lambda d: (d not in cs, d))[:12]
        g1o = sorted(q["_g1"], key=lambda d: (d not in cs, d))[:8]
        hn = hard[q["qid"]]
        negs = {k: [x["docid"] if isinstance(x, dict) else x for x in hn.get(k, [])][:(6 if k == "bm25" else 5)]
                for k in ("same_ingredient_other_form", "similar_name", "similar_warning", "conflicting_condition", "bm25")}
        prods = [{"item_seq": x, "name": L.short_name(D.products[x]["name"]), "eng": D.products[x]["eng"], "entp": D.products[x]["entp"],
                  "form": D.products[x]["form"], "main_labels": D.products[x]["main_labels"]} for x in sorted(q["_p2"])[:4] if x in D.products]
        if q.get("about_item_seq") and q["about_item_seq"] in D.products:
            x = q["about_item_seq"]; prods.append({"item_seq": x, "name": L.short_name(D.products[x]["name"]), "eng": D.products[x]["eng"],
                                                  "entp": D.products[x]["entp"], "form": D.products[x]["form"], "main_labels": D.products[x]["main_labels"], "about": True})
        bundle["queries"].append({k: q.get(k) for k in ("qid", "type", "lang", "split", "text", "targets", "evidence", "answerable_full", "answerable_sub",
                                                         "unanswerable_scope", "unanswerable_reason", "ingredient", "sufficiency", "status")} |
                                 {"n_grade2_full": len(q["_g2"]), "n_grade1_full": len(q["_g1"]), "n_product2": len(q["_p2"]), "n_product1": len(q["_p1"]),
                                  "products": prods,
                                  "docs": [dinfo(d, 2) | {"role": "evidence"} for d in ev] + [dinfo(d, 2) | {"role": "grade2"} for d in g2o] +
                                          [dinfo(d, 1) | {"role": "grade1"} for d in g1o],
                                  "negatives": {k: [dinfo(d, 0) | {"role": k} for d in v] for k, v in negs.items()}})
    with open(os.path.join(a.out, "gold_review_bundle.json"), "w") as fh:
        json.dump(bundle, fh, ensure_ascii=False)
    if a.review_md:
        rows = ["| qid | split | 유형 | 언어 | 질의 (초안) | 대상 제품 | 근거 docid · 발췌 | 검토 |", "|---|---|---|---|---|---|---|---|"]
        for q in gold:
            prod = "; ".join(f"{L.short_name(D.products[s]['name'])} ({s})" for s in sorted(q["_p2"])[:2]) if q["answerable"] and q["targets"].get("item_seqs") \
                else (q.get("ingredient") or (f"(답 없음) {L.short_name(D.products[q['about_item_seq']]['name'])}" if q.get("about_item_seq") else "(답 없음)"))
            ev = "<br>".join(f"`{e}` {D.inputs[e]['text'][:90].replace(chr(10), ' ').replace('|', '/')}…" for e in q["evidence"][:2]) or "—"
            rows.append(f"| {q['qid']} | {q['split']} | {q['type']} | {q['lang']} | {q['text'].replace('|', '/')} | {prod.replace('|', '/')} | {ev} | ☐ 승인 ☐ 수정 ☐ 제외 |")
        with open(a.review_md, "w") as fh:
            fh.write("\n".join(rows) + "\n")
    print(json.dumps({"checks_ok": chk["ok"], **{k: v for k, v in chk.items() if isinstance(v, dict) and not v.get("ok", True)}}, ensure_ascii=False, default=str))
    print(json.dumps(stats, ensure_ascii=False, default=lambda x: dict(x)))
    return 0 if chk["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

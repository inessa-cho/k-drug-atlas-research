#!/usr/bin/env python3
"""E3 v3 (V0, no paid calls): relevance tiers, deterministic validation, judge queue, sentinels, pilot plan, light review.

  python3 -I e3_v3.py --root <source runs> --v2 <e3-v2 data dir> --out <dir> [--seed 20261129] [--code-commit C]

Input: the e3-v2 data (queries, qrels_full, product qrels, hard negatives, corpus, split) - unchanged - and the FINAL
source runs (products, ingredients, forms, permit status, chunk texts). Output (e3-v3, separate from v1/v2):

  queries_curated.jsonl / queries_template.jsonl   v2 "gold" / "silver" query sets renamed (query sets, not tiers)
  candidates.jsonl.gz      every (query, document) pair the evaluation knows about, with deterministic labels:
                           s0_text, s0_product, rel_product, cat_match, basis, deterministic_negative, roles
  qrels_s0_text_<set>_<split>.trec / qrels_s0_product_<set>_<split>.tsv   Tier S0 (structural relevance)
  judge_queue.jsonl        pairs that need a semantic (answer-bearing) judgment = future Tier S1 / U input
  sentinels.jsonl          100 pairs with a deterministically known answer (40 positive, 30 negative, 30 keyword traps)
  pilot_plan.jsonl         V1 pilot: the 100 sentinels + 300 stratified real pairs from the judge queue
  realism.jsonl            per query: export-only / permit status flags, realism subset membership
  light_review_bundle.json input of review_server.py --ui light (naturalness, realism, obvious errors, audits)
  DATASET_CARD.md, CHECKS.json, STATS.json, PROVENANCE.json

Tiers are different verification methods, not an accuracy ladder:
  S0 structural  relevance defined by official metadata links (product item_seq, ingredient codes, section category,
                 DUR rule id, recall record, form/route). Complete and reproducible; it answers "is this the labelled
                 section of the asked product?", not "does this text state the asked fact?".
  S1 LLM-assisted silver  answer-bearing relevance from >=2 independent judges of different model families that agree,
                 with the quoted span verified in the text (filled after the V1/V2 approvals; not produced here).
  U  unresolved  judges disagree, low confidence, or expert (medical) interpretation needed; kept, not scored.
There is no expert-verified gold standard in this dataset.
"""
from __future__ import annotations

import argparse
import collections
import gzip
import json
import os
import random
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import e3_lib as L  # noqa: E402
from e3_queries import josa  # noqa: E402

E3V3 = "e3-v3"
SETS = {"gold": "curated", "silver": "template"}
CAT_KO = {"efficacy": "효능·효과", "dosage": "용법·용량", "adverse": "이상반응"}
CAT_EN = {"efficacy": "indications", "dosage": "dosage", "adverse": "adverse reactions"}
NEG_TYPES = ("same_ingredient_other_form", "similar_name", "similar_warning", "conflicting_condition", "bm25")
BM25_JUDGE = 8           # bm25 negatives that are in the sub-corpus are the top ones (v2 BM25_IN = 8)
PILOT_REAL = 300
N_POS, N_NEG, N_TRAP = 40, 30, 30


def read_trec(path):
    out = collections.defaultdict(dict)
    for line in open(path):
        q, _, d, g = line.split()
        out[q][d] = int(g)
    return out


def read_tsv(path):
    out = collections.defaultdict(dict)
    for line in open(path):
        q, s, g = line.rstrip("\n").split("\t")
        out[q][s] = int(g)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    for k in ("root", "v2", "out"):
        ap.add_argument(f"--{k}", required=True)
    ap.add_argument("--seed", type=int, default=20261129); ap.add_argument("--code-commit", default="")
    a = ap.parse_args()
    rng = random.Random(f"{a.seed}:v3")
    D = L.Data(a.root)
    V = a.v2
    Q = []
    for old, new in SETS.items():
        for line in open(os.path.join(V, f"queries_{old}.jsonl")):
            q = json.loads(line); q["query_set"] = new; q["source_v2"] = old; Q.append(q)
    qrel, prod = {}, {}
    for old in SETS:
        for sp in ("dev", "test"):
            qrel.update(read_trec(os.path.join(V, f"qrels_full_{old}_{sp}.trec")))
            prod.update(read_tsv(os.path.join(V, f"qrels_product_{old}_{sp}.tsv")))
    hard = {json.loads(l)["qid"]: json.loads(l) for l in open(os.path.join(V, "hard_negatives.jsonl"))}
    corpus = {}
    with gzip.open(os.path.join(V, "corpus.jsonl.gz"), "rt", encoding="utf-8") as fh:
        for line in fh:
            r = json.loads(line); corpus[r["docid"]] = r
    ingr_of = {s: tuple(p["main"]) for s, p in D.products.items() if p["main"]}

    def compatible(f1, f2):
        r1, r2 = L.ROUTE_OF_FORM.get(f1, "other"), L.ROUTE_OF_FORM.get(f2, "other")
        return r1 == r2 and (r1 != "external" or f1 == f2) and r1 != "other"

    # ---------------- realism (deterministic)
    def realism(items):
        flags = set()
        for s in items:
            p = D.products.get(s)
            if not p:
                flags.add("not_in_products"); continue
            if "수출" in (p["name"] or ""):
                flags.add("export_only")
            st = (p.get("permit") or {}).get("status")
            if st not in ("정상",):
                flags.add(f"permit:{st}")
        return sorted(flags)

    # ---------------- candidates with deterministic labels
    cand_rows, queue, realism_rows = [], [], []
    stats = collections.Counter()
    for q in Q:
        t = q.get("targets") or {}
        T = set(t.get("item_seqs") or [])
        if "ingredient_group" in t:
            T |= D.by_ingr.get(tuple(t["ingredient_group"]), set())
        about = [q["about_item_seq"]] if q.get("about_item_seq") else []
        cats = set(t.get("cats") or []) | set(t.get("grade1_cats") or [])
        tingr = {ingr_of.get(s) for s in T | set(about) if ingr_of.get(s)}
        tforms = {D.products[s]["form"] for s in T | set(about) if s in D.products}
        rf = realism(list(t.get("item_seqs") or []) or about)       # ingredient queries name no product -> no product flags
        realism_rows.append({"qid": q["qid"], "query_set": q["query_set"], "flags": rf, "realism_subset": not rf,
                             "products": [{"item_seq": s, "permit": D.products[s].get("permit"), "export_only": "수출" in (D.products[s]["name"] or "")}
                                          for s in (sorted(T)[:4] or about) if s in D.products]})
        q["realism_flags"] = rf; q["realism_subset"] = not rf
        roles = collections.defaultdict(set)
        g = qrel.get(q["qid"], {})
        for d, gr in g.items():
            roles[d].add("grade2" if gr == 2 else "grade1")
        for d in q.get("evidence") or []:
            roles[d].add("evidence")
        h = hard.get(q["qid"], {})
        for k in NEG_TYPES:
            lst = h.get(k, [])
            if k == "bm25":
                lst = [x["docid"] for x in lst if x["docid"] in corpus][:BM25_JUDGE]
            elif k == "similar_name":
                lst = [x["docid"] for x in lst]
            for d in lst:
                roles[d].add(f"neg:{k}")
        for d, rs in sorted(roles.items()):
            if d not in corpus:
                continue                                    # sub-corpus evaluation; full-corpus pairs are judged in the pool step
            items = set(corpus[d]["item_seqs"])
            if items & T:
                relp = "target"
            elif any(ingr_of.get(s) in tingr for s in items):
                relp = "same_ingredient_compatible" if any(compatible(D.products[s]["form"], f) for s in items if s in D.products for f in tforms) \
                    else "same_ingredient_other_form"
            elif not items:
                relp = "shared_text_no_product"             # DUR / recall texts (linked by rule / record, not by item_seq)
            else:
                relp = "other_product"
            dcats = set(corpus[d]["cats"])
            cat_match = bool(dcats & cats)
            s0t = g.get(d, 0)
            s0p = max((prod.get(q["qid"], {}).get(s, 0) for s in items), default=0)
            det_neg = (s0t == 0 and relp == "other_product" and not cat_match)
            basis = ("S0:defined_by_" + ("dur_rule" if "dur_pair" in cats and s0t == 2 else "recall_record" if "recall" in cats and s0t == 2
                                         else "ingredient_group" if "ingredient_group" in t and s0t == 2 else
                                         "target_product_section" if s0t == 2 else "same_ingredient_compatible_form_section" if s0t == 1 else "no_link")
                     + ("|R-NEG-1:other_ingredient_and_other_section" if det_neg else ""))
            row = {"qid": q["qid"], "query_set": q["query_set"], "split": q["split"], "docid": d, "roles": sorted(rs), "s0_text": s0t,
                   "s0_product": s0p, "rel_product": relp, "cat_match": cat_match, "doc_cats": sorted(dcats), "deterministic_negative": det_neg,
                   "basis": basis, "body_text_id": D.inputs[d]["body_text_id"], "n_products": len(items)}
            cand_rows.append(row); stats[f"pairs:{q['query_set']}"] += 1
            if det_neg:
                stats[f"det_neg:{q['query_set']}"] += 1
    # ---------------- semantic judge queue (curated answerable only; template S0 is definitional) + template audit sample
    by_q = collections.defaultdict(list)
    for r in cand_rows:
        by_q[r["qid"]].append(r)
    qd = {q["qid"]: q for q in Q}
    pid = 0
    for q in Q:
        if q["query_set"] != "curated" or not q.get("answerable_sub"):
            continue
        groups = collections.defaultdict(list)              # same body text -> judge once, propagate (title prefix differs only)
        for r in by_q[q["qid"]]:
            if r["deterministic_negative"]:
                continue
            groups[r["body_text_id"]].append(r)
        for bt, rs in sorted(groups.items()):
            rs.sort(key=lambda r: (-("evidence" in r["roles"]), -r["s0_text"], r["docid"]))
            head = rs[0]; pid += 1
            queue.append({"pair_id": f"P{pid:05d}", "qid": q["qid"], "query_set": "curated", "split": q["split"], "lang": q["lang"],
                          "type": q["type"], "docid": head["docid"], "propagate_to": [r["docid"] for r in rs[1:]],
                          "roles": sorted({x for r in rs for x in r["roles"]}), "s0_text": head["s0_text"], "s0_product": head["s0_product"],
                          "rel_product": head["rel_product"], "cat_match": head["cat_match"], "reason": "curated: answer-bearing judgment"})
    n_curated_queue = len(queue)
    tmpl = [r for r in cand_rows if r["query_set"] == "template" and qd[r["qid"]].get("answerable_sub") and not r["deterministic_negative"]]
    strata = collections.defaultdict(list)
    for r in tmpl:
        strata["pos2" if r["s0_text"] == 2 else "pos1" if r["s0_text"] == 1 else "neg"].append(r)
    for k, n in (("pos2", 40), ("pos1", 30), ("neg", 30)):
        for r in sorted(rng.sample(sorted(strata[k], key=lambda r: (r["qid"], r["docid"])), min(n, len(strata[k]))), key=lambda r: (r["qid"], r["docid"])):
            pid += 1
            queue.append({"pair_id": f"P{pid:05d}", "qid": r["qid"], "query_set": "template", "split": r["split"], "lang": qd[r["qid"]]["lang"],
                          "type": qd[r["qid"]]["type"], "docid": r["docid"], "propagate_to": [], "roles": r["roles"], "s0_text": r["s0_text"],
                          "s0_product": r["s0_product"], "rel_product": r["rel_product"], "cat_match": r["cat_match"],
                          "reason": "template audit: is the definitional S0 label answer-consistent?"})

    # ---------------- sentinels (deterministically known answers; products not used by any evaluation query)
    used = set()
    for q in Q:
        t = q.get("targets") or {}
        used |= set(t.get("item_seqs") or [])
        if q.get("about_item_seq"):
            used.add(q["about_item_seq"])
    used_ingr = {ingr_of.get(s) for s in used}
    pool = sorted(s for s in D.pcat if s in D.products and s not in used and ingr_of.get(s) not in used_ingr
                  and "수출" not in (D.products[s]["name"] or "") and (D.products[s].get("permit") or {}).get("status") == "정상"
                  and 2 <= len(L.short_name(D.products[s]["name"])) <= 30)
    rng.shuffle(pool)
    sent = []

    def qtext(s, cat, en):
        p = D.products[s]
        if en and p["eng"] and re.fullmatch(r"[A-Za-z0-9 .,%()/+\-'&]+", p["eng"]):
            return f"What are the {CAT_EN[cat]} of {p['eng']}?", "en"
        n = L.short_name(p["name"]); return f"{n}의 {CAT_KO[cat]}{josa(CAT_KO[cat], ('은', '는'))} 무엇인가요?", "ko"

    i = 0
    for s in pool:
        if sum(1 for x in sent if x["kind"] == "known_positive") >= N_POS:
            break
        cats = [c for c in ("efficacy", "dosage", "adverse") if D.pcat[s].get(c)]
        if not cats:
            continue
        c = cats[i % len(cats)]; i += 1
        d = sorted(D.pcat[s][c])[0]
        if len(D.inputs[d]["text"]) < 40:
            continue
        txt, lang = qtext(s, c, en=len(sent) % 5 == 0)
        sent.append({"kind": "known_positive", "query": txt, "lang": lang, "item_seq": s, "cat": c, "docid": d, "expected": ">=1",
                     "rule": "the asked section of the asked product (structural), product unused by evaluation queries"})
    rest = [s for s in pool if s not in {x["item_seq"] for x in sent}]
    j = 0
    for s in rest:
        if sum(1 for x in sent if x["kind"] == "known_negative") >= N_NEG:
            break
        c = ("efficacy", "dosage", "adverse")[j % 3]
        if not D.pcat[s].get(c):
            continue
        other_cat = {"efficacy": "storage", "dosage": "pregnancy", "adverse": "storage"}[c]
        cands = [o for o in rest[::-1] if ingr_of.get(o) != ingr_of.get(s) and D.pcat[o].get(other_cat)]
        if not cands:
            continue
        o = cands[j % len(cands)]; d = sorted(D.pcat[o][other_cat])[0]
        nm = L.short_name(D.products[s]["name"]); lab = (D.products[s]["main_labels"] or [""])[0]
        if nm in D.inputs[d]["text"] or (lab and lab in D.inputs[d]["text"]):
            continue
        txt, lang = qtext(s, c, en=False); j += 1
        sent.append({"kind": "known_negative", "query": txt, "lang": lang, "item_seq": s, "cat": c, "docid": d, "doc_item_seq": o, "doc_cat": other_cat,
                     "expected": "0", "rule": "R-NEG-1: other ingredient set and other section category; no query term in the text"})
    # keyword traps: the text names the asked ingredient but is another product's other-section text
    k = 0
    lab_index = collections.defaultdict(list)
    for s in rest:
        for lab in D.products[s]["main_labels"][:1]:
            if len(lab) >= 4:
                lab_index[lab].append(s)
    traps_pool = []
    for v, inp in D.inputs.items():
        if not ({"interaction", "caution", "contraindication"} & inp["cats"]) or not inp["items"]:
            continue
        traps_pool.append(v)
        if len(traps_pool) > 60000:
            break
    rng.shuffle(traps_pool)
    labs = sorted(lab_index)
    rng.shuffle(labs)
    for lab in labs:
        if k >= N_TRAP:
            break
        s = lab_index[lab][0]
        if not D.pcat[s].get("efficacy"):
            continue
        hit = next((v for v in traps_pool if lab in D.inputs[v]["text"] and not ({ingr_of.get(x) for x in D.inputs[v]["items"]} & {ingr_of.get(s)})
                    and not D.inputs[v]["cats"] & {"efficacy", "dosage"}), None)
        if not hit:
            continue
        txt, lang = qtext(s, "efficacy", en=False); k += 1
        sent.append({"kind": "keyword_trap", "query": txt, "lang": lang, "item_seq": s, "cat": "efficacy", "docid": hit,
                     "doc_item_seqs": sorted(D.inputs[hit]["items"])[:5], "keyword": lab, "expected": "0",
                     "rule": "text contains the asked ingredient name but is another ingredient's interaction/caution/contraindication section"})
    for n, x in enumerate(sent, 1):
        x["sentinel_id"] = f"S{n:03d}"; x["text"] = D.inputs[x["docid"]]["text"][:6000]

    # ---------------- V1 pilot plan: 100 sentinels + 300 stratified real pairs
    cq = [x for x in queue if x["query_set"] == "curated"]
    def stratum(x):
        r = x["roles"]
        role = "evidence" if "evidence" in r else "grade2" if "grade2" in r else "grade1" if "grade1" in r else \
            next((z[4:] for z in r if z.startswith("neg:")), "other")
        return (role, x["lang"])
    st_ = collections.defaultdict(list)
    for x in cq:
        st_[stratum(x)].append(x)
    total = len(cq); pilot = []
    for key in sorted(st_):
        n = max(1, round(PILOT_REAL * len(st_[key]) / total))
        pilot += rng.sample(st_[key], min(n, len(st_[key])))
    chosen = {x["pair_id"] for x in pilot}
    rest_q = sorted((x for x in cq if x["pair_id"] not in chosen), key=lambda x: x["pair_id"])
    if len(pilot) < PILOT_REAL:                               # rounding shortfall: top up at random
        pilot += rng.sample(rest_q, min(PILOT_REAL - len(pilot), len(rest_q)))
    pilot = sorted(rng.sample(pilot, PILOT_REAL) if len(pilot) > PILOT_REAL else pilot, key=lambda x: x["pair_id"])
    pilot_rows = [{"pilot_id": x["sentinel_id"], "group": "sentinel", "sentinel_kind": x["kind"], "expected": x["expected"]} for x in sent] + \
                 [{"pilot_id": x["pair_id"], "group": "real", "stratum": "/".join(stratum(x))} for x in pilot]

    # ---------------- write
    os.makedirs(a.out, exist_ok=True)
    files = {}

    def w(name, rows):
        p = os.path.join(a.out, name)
        op = gzip.GzipFile(p, "wb", mtime=0) if name.endswith(".gz") else open(p, "wb")
        with op as fh:
            for r in rows:
                fh.write((r if isinstance(r, str) else json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8"))
        files[name] = p

    for qs in ("curated", "template"):
        w(f"queries_{qs}.jsonl", [q for q in Q if q["query_set"] == qs])
        for sp in ("dev", "test"):
            sq = [q for q in Q if q["query_set"] == qs and q["split"] == sp]
            w(f"qrels_s0_text_{qs}_{sp}.trec", [f"{q['qid']} 0 {r['docid']} {r['s0_text']}\n" for q in sq if q.get("answerable_sub")
                                                for r in sorted(by_q[q["qid"]], key=lambda r: r["docid"]) if r["s0_text"] > 0])
            w(f"qrels_s0_product_{qs}_{sp}.tsv", [f"{q['qid']}\t{s}\t{gv}\n" for q in sq for s, gv in sorted(prod.get(q["qid"], {}).items())])
    w("candidates.jsonl.gz", cand_rows)
    w("judge_queue.jsonl", queue)
    w("sentinels.jsonl", sent)
    w("pilot_plan.jsonl", pilot_rows)
    w("realism.jsonl", realism_rows)

    # light review bundle: curated 150 + 30 template (stratified by type) for naturalness / realism / obvious errors
    tpl_q = [q for q in Q if q["query_set"] == "template"]
    by_t = collections.defaultdict(list)
    for q in tpl_q:
        by_t[q["type"]].append(q)
    tsample = []
    for tname in sorted(by_t):
        tsample += rng.sample(sorted(by_t[tname], key=lambda q: q["qid"]), 3 if tname in ("efficacy", "dosage", "adverse") else 2)
    if len(tsample) < 30:
        left = sorted((q for q in tpl_q if q not in tsample), key=lambda q: q["qid"])
        tsample += rng.sample(left, 30 - len(tsample))
    tsample = sorted(rng.sample(tsample, 30) if len(tsample) > 30 else tsample, key=lambda q: q["qid"])

    def litem(q):
        t = q.get("targets") or {}
        items = (t.get("item_seqs") or []) or ([q["about_item_seq"]] if q.get("about_item_seq") else [])
        ev = (q.get("evidence") or [])[:1]
        return {"item_id": q["qid"], "kind": "query", "qid": q["qid"], "query_set": q["query_set"], "type": q["type"], "lang": q["lang"],
                "split": q["split"], "text": q["text"], "unanswerable_scope": q.get("unanswerable_scope"), "ingredient": q.get("ingredient"),
                "realism_flags": q.get("realism_flags", []),
                "products": [{"item_seq": s, "name": L.short_name(D.products[s]["name"]), "eng": D.products[s]["eng"], "form": D.products[s]["form"],
                              "permit": (D.products[s].get("permit") or {}).get("status"), "export_only": "수출" in (D.products[s]["name"] or "")}
                             for s in items[:2] if s in D.products],
                "context": [{"docid": d, "text": D.inputs[d]["text"][:600]} for d in ev]}
    bundle = {"version": E3V3, "ui": "light", "dataset": "e3-v3", "items": [litem(q) for q in Q if q["query_set"] == "curated"] + [litem(q) for q in tsample],
              "note": "Non-expert review: naturalness, realism/usefulness, obvious errors, needs-expert. No relevance grading. "
                      "Judgment-audit items (agreement sample, lay-resolvable disagreements) are appended after the paid judging step."}
    with open(os.path.join(a.out, "light_review_bundle.json"), "w") as fh:
        json.dump(bundle, fh, ensure_ascii=False)
    files["light_review_bundle.json"] = os.path.join(a.out, "light_review_bundle.json")

    # ---------------- checks
    chk = {}
    ev_missing = [q["qid"] for q in Q if q["query_set"] == "curated" and q.get("answerable_sub")
                  and not any(set(q.get("evidence") or []) & ({x["docid"]} | set(x["propagate_to"])) for x in queue if x["qid"] == q["qid"])]
    chk["every_curated_answerable_query_has_its_evidence_in_the_judge_queue"] = {"ok": not ev_missing, "missing": ev_missing[:10]}
    bad_neg = [(r["qid"], r["docid"]) for r in cand_rows if r["deterministic_negative"] and (r["s0_text"] > 0 or "evidence" in r["roles"])]
    chk["deterministic_negatives_are_never_positive"] = {"ok": not bad_neg, "examples": bad_neg[:10]}
    s_items = {x["item_seq"] for x in sent}
    leak = sorted(s_items & used)
    chk["sentinel_products_unused_by_evaluation_queries"] = {"ok": not leak, "leak": leak[:10]}
    trap_ok = all(x["keyword"] in x["text"] for x in sent if x["kind"] == "keyword_trap")
    chk["keyword_traps_contain_the_keyword"] = {"ok": trap_ok}
    chk["sentinel_counts"] = {"ok": [sum(1 for x in sent if x["kind"] == k) for k in ("known_positive", "known_negative", "keyword_trap")] == [N_POS, N_NEG, N_TRAP],
                              "counts": collections.Counter(x["kind"] for x in sent)}
    v2p = {(q, d): g for q, dd in qrel.items() for d, g in dd.items() if d in corpus}
    s0p = {(r["qid"], r["docid"]): r["s0_text"] for r in cand_rows if r["s0_text"] > 0}
    want = {k: v for k, v in v2p.items() if qd.get(k[0], {}).get("answerable_sub")}
    chk["s0_text_qrels_equal_v2_subcorpus_qrels"] = {"ok": want == {k: v for k, v in s0p.items() if qd[k[0]].get("answerable_sub")}}
    chk["pilot_size"] = {"ok": len(pilot) == PILOT_REAL and len(sent) == N_POS + N_NEG + N_TRAP, "real": len(pilot), "sentinels": len(sent)}
    chk["ok"] = all(v["ok"] for v in chk.values() if isinstance(v, dict))
    qtok = collections.Counter()
    for x in queue:
        qtok[x["query_set"]] += 1
    stats = {"queries": collections.Counter(q["query_set"] for q in Q), "candidate_pairs": dict(stats),
             "judge_queue": {"curated": n_curated_queue, "template_audit": len(queue) - n_curated_queue, "total": len(queue),
                             "propagated_docs": sum(len(x["propagate_to"]) for x in queue)},
             "curated_pairs_before_reduction": sum(1 for r in cand_rows if r["query_set"] == "curated" and qd[r["qid"]].get("answerable_sub")),
             "curated_deterministic_negatives": sum(1 for r in cand_rows if r["query_set"] == "curated" and qd[r["qid"]].get("answerable_sub") and r["deterministic_negative"]),
             "queue_by_stratum": collections.Counter("/".join(stratum(x)) for x in cq),
             "sentinels": collections.Counter(x["kind"] for x in sent), "sentinel_lang": collections.Counter(x["lang"] for x in sent),
             "pilot_real_by_stratum": collections.Counter("/".join(stratum(x)) for x in pilot),
             "realism": {qs: {"queries": sum(1 for q in Q if q["query_set"] == qs), "flagged": sum(1 for q in Q if q["query_set"] == qs and q["realism_flags"]),
                              "flags": collections.Counter(f for q in Q if q["query_set"] == qs for f in q["realism_flags"])} for qs in ("curated", "template")},
             "light_review_items": len(bundle["items"]),
             "queue_text_chars": {"mean": round(sum(len(D.inputs[x["docid"]]["text"]) for x in queue) / max(1, len(queue)), 1),
                                  "p95": sorted(len(D.inputs[x["docid"]]["text"]) for x in queue)[int(0.95 * len(queue))] if queue else 0}}
    prov = {"version": E3V3, "phase": "V0 (deterministic; no paid calls)", "seed": a.seed, "code_commit": a.code_commit,
            "input_v2": {"run": "k-drug-atlas-20261129-e3-data-draft-02", "files_sha256": {f: L.sha256_file(os.path.join(V, f)) for f in sorted(os.listdir(V))}},
            "corpus": "unchanged from e3-v2 (corpus.jsonl.gz, see input_v2)", "source_sha256": D.source_hashes(),
            "files_sha256": {n: L.sha256_file(p) for n, p in files.items()}}
    for name, obj in (("CHECKS.json", chk), ("STATS.json", stats), ("PROVENANCE.json", prov)):
        with open(os.path.join(a.out, name), "w") as fh:
            json.dump(obj, fh, ensure_ascii=False, indent=1, sort_keys=True, default=dict)
    with open(os.path.join(a.out, "DATASET_CARD.md"), "w") as fh:
        fh.write(CARD)
    print(json.dumps({"checks_ok": chk["ok"], **{k: v for k, v in chk.items() if isinstance(v, dict) and not v.get("ok", True)}}, ensure_ascii=False, default=dict))
    print(json.dumps(stats, ensure_ascii=False, default=dict))
    return 0 if chk["ok"] else 1


CARD = """# E3 evaluation data e3-v3 (V0) — dataset card

Query sets (who wrote the query)
- curated (150, formerly "gold"): written by Claude from the evidence text; reviewed by the user only for naturalness,
  realism and obvious errors. Not an expert gold standard.
- template (450, formerly "silver"): generated from structured metadata templates.
Results for the two query sets are reported separately and never pooled.

Relevance tiers (how a label was verified; different methods, not an accuracy ladder)
- S0 structural: defined by official metadata links (item_seq, ingredient codes, section category, DUR rule, recall
  record, dosage form / route). `basis` names the rule. For template queries S0 is the relevance definition
  ("the asked section of the asked product"); for curated queries it is the candidate set only.
- S1 LLM-assisted silver: answer-bearing relevance from >= 2 independent judges of different model families that
  agree, with the quoted span found verbatim in the text. Not produced in V0.
- U unresolved: disagreement, low confidence or expert interpretation needed. Kept and analysed, not scored.
- There is no expert-verified gold standard. Agreement of commercial LLMs is not treated as expert verification.

Evaluation levels: text level (qrels_s0_text_*, later qrels_s1_text_*) and product level (qrels_s0_product_*,
deterministic) are separate. Realism: `realism_flags` (export-only, permit not normal) define a realism subset for
user-scenario reporting; flagged queries stay valid for document retrieval.

Known limitations: S0 cannot tell whether a text states the asked fact; similar-name / conflicting-condition negatives
are sparse; product form for ~47 % of products comes from name rules; public label texts may be in model training data.
"""

if __name__ == "__main__":
    raise SystemExit(main())

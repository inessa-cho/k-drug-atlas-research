#!/usr/bin/env python3
"""Gemini 4 Argon re-judge (prompt v2) vs the V1 pilot (prompt v1). Stdlib, no network.

  python3 -I judge_compare.py --v1-work <e3-judge> --v2-work <e3-judge-v2> --pairs <pairs_v2.jsonl> --out compare_report.json

Same pass criteria as the V1 pilot (E3_V1_PILOT_CRITERIA.md, unchanged), computed on the same 400 pilot pairs; the 30 fresh
check items (chunk X) are reported separately. GPT-6.2 Astra and Claude Opus 5.5 judgments are the V1 pilot ones.
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import statistics as st
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import judge_analyze as A  # noqa: E402
import judge_common as C  # noqa: E402
import judge_run as R  # noqa: E402


def load(work, stage, judge):
    L = R.Ledger(work); b = L.batches(); chunk = {k: v["chunk"] for k, v in b.items()}
    res, att, tok = {}, set(), []
    for r in L.rows:
        if r["event"] != "result" or r["stage"] != stage or r["judge"] != judge or chunk.get(r["batch_id"]) in R.CHECK_CHUNKS:
            continue
        att.add(r["pair_id"])
        if r.get("prompt_tokens") is not None:
            tok.append(r)
        if r["valid"]:
            res[r["pair_id"]] = r
    cost = sum(v["actual_cost"] for v in b.values() if v["judge"] == judge and v["stage"] == stage and v["actual_cost"] is not None)
    return res, att, tok, round(cost, 6), L


def rate(xs):
    xs = list(xs)
    return (round(sum(xs) / len(xs), 4), sum(xs), len(xs)) if xs else (None, 0, 0)


def metrics(pairs, res, att, ids):
    g = lambda p: int(res[p]["judgment"]["grade"]) if p in res else None  # noqa: E731
    ids = [p for p in ids if p in pairs]
    kind = lambda k: [p for p in ids if pairs[p].get("sentinel_kind") == k and g(p) is not None]  # noqa: E731
    sent = [p for p in ids if pairs[p]["group"] == "sentinel" and g(p) is not None]
    real = [p for p in ids if pairs[p]["group"] == "real" and g(p) is not None]
    pos = [p for p in ids if g(p) is not None and g(p) >= 1]
    cond = [p for p in real if any(x in pairs[p]["roles"] for x in ("neg:conflicting_condition", "neg:same_ingredient_other_form"))]
    ev = [p for p in real if pairs[p].get("evidence_for_query")]
    a_ids = [p for p in ids if p in att]
    m = {"Q1_schema_success": rate(p in res for p in a_ids),
         "Q2_quote_verified": rate(bool(res[p].get("quote_verified")) for p in pos),
         "Q3_known_positive_recall": rate(g(p) >= 1 for p in kind("known_positive")),
         "Q4_known_negative_specificity": rate(g(p) == 0 for p in kind("known_negative")),
         "Q5_trap_false_positive": rate(g(p) >= 1 for p in kind("keyword_trap")),
         "Q6_sentinel_accuracy": rate((g(p) >= 1) == (pairs[p]["sentinel_kind"] == "known_positive") for p in sent),
         "Q7_positive_recall": {l: rate(g(p) >= 1 for p in kind("known_positive") if pairs[p]["lang"] == l) for l in ("ko", "en")},
         "Q8_condition_negatives_grade2": rate(g(p) == 2 for p in cond),
         "Q8_condition_mismatch_flagged": rate(res[p]["judgment"]["condition_mismatch"] != "none" for p in cond),
         "Q9_evidence_positive": rate(g(p) >= 1 for p in ev),
         "Q10_low_conf_or_expert": rate(res[p]["judgment"]["confidence"] == "low" or res[p]["judgment"]["needs_expert"] for p in ids if p in res),
         "quotes_per_positive": dict(collections.Counter(len(C.quotes_of(res[p]["judgment"])) for p in pos))}
    m["hard_pass"] = {"Q1": (m["Q1_schema_success"][0] or 0) >= 0.98, "Q2": (m["Q2_quote_verified"][0] or 0) >= 0.95,
                      "Q3": (m["Q3_known_positive_recall"][0] or 0) >= 0.90, "Q4": (m["Q4_known_negative_specificity"][0] or 0) >= 0.95,
                      "Q5": m["Q5_trap_false_positive"][0] is not None and m["Q5_trap_false_positive"][0] <= 0.10,
                      "Q6": (m["Q6_sentinel_accuracy"][0] or 0) >= 0.90}
    m["passes_all_hard"] = all(m["hard_pass"].values())
    return m


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--v1-work", required=True); ap.add_argument("--v2-work", required=True)
    ap.add_argument("--pairs", required=True); ap.add_argument("--out", required=True)
    ap.add_argument("--fee", type=float, default=0.055); ap.add_argument("--v1-report", help="default <v1-work>/pilot_report.json")
    a = ap.parse_args()
    pairs = R.load_pairs(a.pairs)
    pilot = sorted(p for p, z in pairs.items() if z["chunk"] in ("A", "B"))
    extra = sorted(p for p, z in pairs.items() if z["chunk"] == "X")
    real = [p for p in pilot if pairs[p]["group"] == "real"]
    v1, v1att, v1tok, v1cost, L1 = load(a.v1_work, "pilot", "argon")
    v2, v2att, v2tok, v2cost, L2 = load(a.v2_work, "pilot-v2", "argon")
    astra, *_ = load(a.v1_work, "pilot", "astra"); opus, *_ = load(a.v1_work, "pilot", "opus")
    G = lambda res: {p: int(r["judgment"]["grade"]) for p, r in res.items()}  # noqa: E731
    g1, g2, ga, go = G(v1), G(v2), G(astra), G(opus)
    rep = {"prompt_v1_sha256": C.PROMPTS["v1"]["prompt_sha"], "prompt_v2_sha256": C.PROMPTS["v2"]["prompt_sha"],
           "schema_v2_sha256": C.PROMPTS["v2"]["schema_sha"],
           "argon_v1_pilot400": metrics(pairs, v1, v1att, pilot), "argon_v2_pilot400": metrics(pairs, v2, v2att, pilot),
           "argon_v2_extra30": metrics(pairs, v2, v2att, extra)}
    # the 12 (or so) v1 quote failures
    fails = sorted(p for p, r in v1.items() if p in pairs and int(r["judgment"]["grade"]) >= 1 and not r.get("quote_verified"))
    rep["v1_quote_failures"] = [{"pair_id": p, "v1_grade": g1[p], "v2_grade": g2.get(p), "v2_quotes": len(C.quotes_of(v2[p]["judgment"])) if p in v2 else None,
                                 "v2_quote_verified": (v2[p].get("quote_verified") if p in v2 else None)} for p in fails]
    rep["v1_quote_failures_resolved"] = sum(1 for x in rep["v1_quote_failures"] if x["v2_grade"] is not None and (x["v2_grade"] == 0 or x["v2_quote_verified"]))
    # new v2 quote failures
    rep["v2_quote_failures"] = sorted(p for p, r in v2.items() if p in pilot and int(r["judgment"]["grade"]) >= 1 and not r.get("quote_verified"))
    # grade changes v1 -> v2
    both = [p for p in pilot if p in g1 and p in g2]
    ch = collections.Counter((g1[p], g2[p]) for p in both if g1[p] != g2[p])
    rep["grade_change"] = {"n": len(both), "exact_changed": round(sum(ch.values()) / len(both), 4) if both else None,
                           "binary_changed": round(sum(1 for p in both if (g1[p] >= 1) != (g2[p] >= 1)) / len(both), 4) if both else None,
                           "transitions": {f"{x}->{y}": n for (x, y), n in sorted(ch.items())},
                           "by_group": {grp: round(sum(1 for p in both if pairs[p]["group"] == grp and g1[p] != g2[p]) /
                                                   max(1, sum(1 for p in both if pairs[p]["group"] == grp)), 4) for grp in ("sentinel", "real")}}
    # agreement on the 300 real pairs
    ag = {}
    for name, gx in (("v1", g1), ("v2", g2)):
        for oname, gy in (("astra", ga), ("opus", go)):
            common = [p for p in real if p in gx and p in gy]
            ag[f"argon_{name}_vs_{oname}"] = {"kappa_binary": A.kappa([gx[p] >= 1 for p in common], [gy[p] >= 1 for p in common]),
                                              "exact": round(sum(gx[p] == gy[p] for p in common) / len(common), 4) if common else None, "n": len(common)}
        ag[f"alpha_3_with_argon_{name}"] = A.kripp_alpha_ordinal([[d[p] for d in (gx, ga, go) if p in d] for p in real])
    # semantic check: accuracy against the Astra+Opus consensus where they agree (binary)
    cons = [p for p in real if p in ga and p in go and (ga[p] >= 1) == (go[p] >= 1)]
    for name, gx in (("v1", g1), ("v2", g2)):
        xs = [p for p in cons if p in gx]
        ag[f"argon_{name}_vs_astra_opus_consensus"] = rate((gx[p] >= 1) == (ga[p] >= 1) for p in xs)
    dis = [p for p in real if p in g2 and p in ga and (g2[p] >= 1) != (ga[p] >= 1)]
    ag["primary_disagreement_v2_astra"] = rate(p in dis for p in real if p in g2 and p in ga)
    by = collections.Counter(); tot = collections.Counter()
    for p in real:
        if p in g2 and p in ga:
            k = f"{pairs[p]['stratum']}"; tot[k] += 1; by[k] += p in dis
    ag["primary_disagreement_v2_by_stratum"] = {k: f"{by[k]}/{tot[k]}" for k in sorted(tot)}
    rep["agreement"] = ag
    # tokens, cost
    def tk(rows):
        if not rows:
            return None
        rt = [r["reasoning_tokens"] for r in rows if r.get("reasoning_tokens") is not None]
        return {"n": len(rows), "prompt_mean": round(st.mean(r["prompt_tokens"] for r in rows), 1),
                "completion_mean": round(st.mean(r["completion_tokens"] for r in rows), 1), "completion_max": max(r["completion_tokens"] for r in rows),
                "reasoning_mean": round(st.mean(rt), 2) if rt else None, "reasoning_max": max(rt) if rt else None,
                "length_stops": sum(1 for r in rows if r.get("finish_reason") == "length")}
    v2b = {k: v for k, v in L2.batches().items() if v["stage"] == "pilot-v2"}
    rep["cost"] = {"argon_v1_pilot_actual": v1cost, "argon_v2_actual_total": round(sum(v["actual_cost"] or 0 for v in v2b.values()), 6),
                   "argon_v2_batches": {k: {x: v[x] for x in ("chunk", "n", "status", "actual_cost", "worst_cost", "max_tokens")} for k, v in v2b.items()},
                   "tokens_v1": tk(v1tok), "tokens_v2": tk(v2tok)}
    # C1 projection with Argon v2 (planning prices: post-promotion floor for Argon)
    pf = json.load(open(os.path.join(a.v2_work, "preflight.json")))
    pr = json.load(open(a.v1_report or os.path.join(a.v1_work, "pilot_report.json")))["cost"]["planning_per_pair"]
    t2 = rep["cost"]["tokens_v2"]
    pi, po = pf["judges"]["argon"]["batch_price_in"], pf["judges"]["argon"]["batch_price_out"]
    fl = R.PRICE_FLOOR["argon"]; pi, po = max(pi, fl[0]), max(po, fl[1])
    argon_pp = t2["prompt_mean"] * pi + t2["completion_mean"] * po
    d = ag["primary_disagreement_v2_astra"][0] or 0.25
    spent = sum(R.Ledger(w).committed(None)[0] for w in (a.v1_work, a.v2_work))
    new = 760
    main_api = new * (argon_pp + pr["astra"]) + new * d * pr["opus"]
    tot = spent + main_api * 1.10
    rep["projection_C1"] = {"spent_so_far": round(spent, 4), "planning_per_pair": {"argon_v2": round(argon_pp, 6), "astra": pr["astra"], "opus": pr["opus"]},
                            "arbiter_share": d, "main_api": round(main_api, 2), "main_with_retries": round(main_api * 1.10, 2),
                            "total": round(tot, 2), "total_with_fee": round(spent + main_api * 1.10 * (1 + a.fee), 2),
                            "under_34_2": spent + main_api * 1.10 * (1 + a.fee) <= 34.2,
                            "note": "fee applied to the main-stage top-up only; pilot spend already paid from the earlier top-up"}
    k = ag["argon_v2_vs_astra"]["kappa_binary"]
    rep["decision"] = {"argon_v2_passes_all_hard": rep["argon_v2_pilot400"]["passes_all_hard"], "kappa_C1_primaries": k,
                       "kappa_ok": k is not None and k >= 0.60, "cost_ok": rep["projection_C1"]["under_34_2"],
                       "C1_eligible": rep["argon_v2_pilot400"]["passes_all_hard"] and k is not None and k >= 0.60 and rep["projection_C1"]["under_34_2"]}
    with open(a.out, "w") as fh:
        json.dump(rep, fh, indent=1, ensure_ascii=False)
    print(json.dumps(rep["decision"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

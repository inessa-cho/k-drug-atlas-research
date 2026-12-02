#!/usr/bin/env python3
"""E3 V1 pilot analysis (stdlib, no network). Criteria: docs/data-audit/2026-11-29/E3_V1_PILOT_CRITERIA.md.

  python3 -I judge_analyze.py --work <dir> --pairs pairs_pilot.jsonl --out pilot_report.json [--fee 0.055]

Uses the latest valid non-smoke result per (judge, pair); smoke results are compared with them as a repeat check.
Projection for the main judging (plan C): 660 positive candidates + 300 negative audit + 100 template audit, minus the 300
real pilot pairs reused; arbiter share = observed primary disagreement rate; +10 % retries + OpenRouter fee.
"""
from __future__ import annotations

import argparse
import collections
import json
import math
import os
import statistics as st
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import judge_common as C  # noqa: E402
import judge_run as R  # noqa: E402

J = tuple(C.JUDGES)


def kappa(a, b):
    n = len(a)
    if not n:
        return None
    po = sum(x == y for x, y in zip(a, b)) / n
    pa = sum(a) / n; pb = sum(b) / n
    pe = pa * pb + (1 - pa) * (1 - pb)
    return round((po - pe) / (1 - pe), 4) if pe < 1 else None


def kripp_alpha_ordinal(units):
    """units: list of lists of ordinal values (0/1/2) per item (missing values omitted)."""
    vals = sorted({v for u in units for v in u})
    if len(vals) < 2:
        return None
    o = collections.Counter()
    for u in units:
        m = len(u)
        if m < 2:
            continue
        for i in range(m):
            for k in range(m):
                if i != k:
                    o[(u[i], u[k])] += 1 / (m - 1)
    nc = collections.Counter()
    for (c, _), w in o.items():
        nc[c] += w
    n = sum(nc.values())

    def d2(c, k):
        lo, hi = min(c, k), max(c, k)
        s = sum(nc[g] for g in vals if lo <= g <= hi) - (nc[c] + nc[k]) / 2
        return s * s
    do = sum(w * d2(c, k) for (c, k), w in o.items())
    de = sum(nc[c] * nc[k] * d2(c, k) for c in vals for k in vals) / (n - 1)
    return round(1 - do / de, 4) if de else None


def pct(xs, q):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(q * len(xs)))] if xs else None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", required=True); ap.add_argument("--pairs", required=True); ap.add_argument("--out", required=True)
    ap.add_argument("--fee", type=float, default=0.055); ap.add_argument("--stage", default="pilot")
    a = ap.parse_args()
    pairs = R.load_pairs(a.pairs); L = R.Ledger(a.work); batches = L.batches()
    chunk_of = {b: v["chunk"] for b, v in batches.items()}
    res = collections.defaultdict(dict); smoke = collections.defaultdict(dict); attempts = collections.Counter(); tokens = collections.defaultdict(list)
    for r in L.rows:
        if r["event"] != "result" or r["stage"] != a.stage:
            continue
        sm = chunk_of.get(r["batch_id"]) in R.CHECK_CHUNKS
        if not sm:
            attempts[(r["judge"], r["pair_id"])] += 1
        if r.get("prompt_tokens") is not None:
            tokens[r["judge"]].append(r)
        if r["valid"]:
            (smoke if sm else res)[r["judge"]][r["pair_id"]] = r
    rep = {"version": C.VERSION, "judges": {}, "agreement": {}, "bias": {}, "cost": {}, "projection": {}}
    real = sorted(p for p, z in pairs.items() if z["group"] == "real")
    for j in J:
        R_ = res[j]; g = lambda pid: int(R_[pid]["judgment"]["grade"]) if pid in R_ else None  # noqa: E731
        att = {p for (jj, p), n in attempts.items() if jj == j}
        valid = set(R_)
        sent = {k: [p for p, z in pairs.items() if z.get("sentinel_kind") == k] for k in ("known_positive", "known_negative", "keyword_trap")}
        def rate(ps, f):
            xs = [f(g(p)) for p in ps if g(p) is not None]
            return (round(sum(xs) / len(xs), 4) if xs else None, len(xs), len(ps))
        pos_ko = [p for p in sent["known_positive"] if pairs[p]["lang"] == "ko"]; pos_en = [p for p in sent["known_positive"] if pairs[p]["lang"] == "en"]
        allsent = sum(sent.values(), [])
        acc = [(g(p) >= 1) == (pairs[p]["sentinel_kind"] == "known_positive") for p in allsent if g(p) is not None]
        posj = [p for p in valid if g(p) >= 1]
        cond = [p for p in real if any(x in pairs[p]["roles"] for x in ("neg:conflicting_condition", "neg:same_ingredient_other_form"))]
        ev = [p for p in real if pairs[p].get("evidence_for_query")]
        lowc = [p for p in valid if R_[p]["judgment"]["confidence"] == "low" or R_[p]["judgment"]["needs_expert"]]
        trunc = sum(1 for r in L.rows if r["event"] == "result" and r["judge"] == j and r.get("error") == "length")
        q = {"Q1_schema_success": round(len(valid & att) / len(att), 4) if att else None,
             "Q2_quote_verified": round(sum(1 for p in posj if R_[p].get("quote_verified")) / len(posj), 4) if posj else None,
             "Q3_known_positive_recall": rate(sent["known_positive"], lambda x: x >= 1),
             "Q4_known_negative_specificity": rate(sent["known_negative"], lambda x: x == 0),
             "Q5_trap_false_positive": rate(sent["keyword_trap"], lambda x: x >= 1),
             "Q6_sentinel_accuracy": round(sum(acc) / len(acc), 4) if acc else None,
             "Q7_positive_recall_en_vs_ko": {"en": rate(pos_en, lambda x: x >= 1), "ko": rate(pos_ko, lambda x: x >= 1)},
             "Q8_condition_negatives": {"grade2_rate": rate(cond, lambda x: x == 2),
                                        "mismatch_flagged": round(sum(1 for p in cond if p in R_ and R_[p]["judgment"]["condition_mismatch"] != "none")
                                                                  / max(1, sum(1 for p in cond if p in R_)), 4)},
             "Q9_evidence_positive": rate(ev, lambda x: x >= 1),
             "Q10_low_conf_or_expert": round(len(lowc) / len(valid), 4) if valid else None,
             "length_truncations": trunc, "pairs_valid": len(valid), "pairs_attempted": len(att)}
        hard = {"Q1": (q["Q1_schema_success"] or 0) >= 0.98, "Q2": (q["Q2_quote_verified"] or 0) >= 0.95,
                "Q3": (q["Q3_known_positive_recall"][0] or 0) >= 0.90, "Q4": (q["Q4_known_negative_specificity"][0] or 0) >= 0.95,
                "Q5": q["Q5_trap_false_positive"][0] is not None and q["Q5_trap_false_positive"][0] <= 0.10, "Q6": (q["Q6_sentinel_accuracy"] or 0) >= 0.90}
        q["hard_pass"] = hard; q["passes_all_hard"] = all(hard.values())
        tk = tokens[j]
        rt = [r["reasoning_tokens"] for r in tk if r.get("reasoning_tokens") is not None]
        q["tokens"] = {"prompt_mean": round(st.mean(r["prompt_tokens"] for r in tk), 1) if tk else None,
                       "completion_mean": round(st.mean(r["completion_tokens"] for r in tk if r.get("completion_tokens") is not None), 1) if tk else None,
                       "reasoning": {"n": len(rt), "mean": round(st.mean(rt), 1) if rt else None, "p50": pct(rt, .5), "p90": pct(rt, .9), "max": max(rt) if rt else None},
                       "estimate_ratio_prompt": round(st.mean(r["prompt_tokens"] / pairs[r["pair_id"]]["input_tokens_est"] for r in tk if r["pair_id"] in pairs), 3) if tk else None}
        costs = [b["actual_cost"] for b in batches.values() if b["judge"] == j and b["stage"] == a.stage and b["actual_cost"] is not None]
        npairs = sum(b["n"] for b in batches.values() if b["judge"] == j and b["stage"] == a.stage and b["actual_cost"] is not None)
        q["cost"] = {"actual": round(sum(costs), 4), "requests": npairs, "per_pair": round(sum(costs) / npairs, 6) if npairs else None}
        q["repeat_check"] = [(p, smoke[j][p]["judgment"]["grade"], R_[p]["judgment"]["grade"]) for p in smoke[j] if p in R_]
        rc = q["repeat_check"]
        q["repeat_summary"] = {"n": len(rc), "exact": round(sum(x == y for _, x, y in rc) / len(rc), 4) if rc else None,
                               "binary": round(sum((x != "0") == (y != "0") for _, x, y in rc) / len(rc), 4) if rc else None}
        rep["judges"][j] = q
    # agreement on real pairs
    G = {j: {p: int(res[j][p]["judgment"]["grade"]) for p in res[j]} for j in J}
    for x, y in (("argon", "astra"), ("argon", "opus"), ("astra", "opus")):
        common = [p for p in real if p in G[x] and p in G[y]]
        rep["agreement"][f"kappa_{x}_{y}"] = {"kappa_binary": kappa([G[x][p] >= 1 for p in common], [G[y][p] >= 1 for p in common]), "n": len(common),
                                              "exact_grade_agreement": round(sum(G[x][p] == G[y][p] for p in common) / len(common), 4) if common else None}
    rep["agreement"]["kripp_alpha_ordinal_3"] = kripp_alpha_ordinal([[G[j][p] for j in J if p in G[j]] for p in real])
    dis = collections.Counter(); tot = collections.Counter()
    for p in real:
        if p in G["argon"] and p in G["astra"]:
            key = (pairs[p]["stratum"], pairs[p]["lang"]); tot[key] += 1
            if (G["argon"][p] >= 1) != (G["astra"][p] >= 1):
                dis[key] += 1
    rep["agreement"]["primary_disagreement_by_stratum"] = {f"{k[0]}|{k[1]}": f"{dis[k]}/{tot[k]}" for k in sorted(tot)}
    n_both = sum(tot.values()); rep["agreement"]["primary_disagreement_rate"] = round(sum(dis.values()) / n_both, 4) if n_both else None
    # author bias: (opus positive rate - mean of others) on curated real vs on sentinels
    def posrate(j, ps):
        xs = [G[j][p] >= 1 for p in ps if p in G[j]] if ps is real else [int(res[j][p]["judgment"]["grade"]) >= 1 for p in ps if p in res[j]]
        return sum(xs) / len(xs) if xs else None
    sents = [p for p, z in pairs.items() if z["group"] == "sentinel"]
    gaps = {}
    for name, ps in (("curated_real", real), ("sentinel", sents)):
        o = posrate("opus", ps); others = [posrate(j, ps) for j in ("argon", "astra")]
        gaps[name] = round(o - st.mean(others), 4) if o is not None and None not in others else None
    did = round(gaps["curated_real"] - gaps["sentinel"], 4) if None not in gaps.values() else None
    rep["bias"] = {"opus_minus_others_positive_rate": gaps, "difference_in_differences": did, "warning": did is not None and did > 0.10}
    # cost and projection
    act, pend = L.committed(a.stage)
    rep["cost"] = {"pilot_actual": act, "pilot_pending_worst": pend}
    # planning price per pair = observed mean tokens x max(preflight batch price, price floor) (Argon promo -> post-promo price)
    pf = json.load(open(os.path.join(a.work, "preflight.json")))
    per = {}
    for j in J:
        tk = rep["judges"][j]["tokens"]
        if tk["prompt_mean"] is None or tk["completion_mean"] is None:
            per[j] = None; continue
        pi, po = pf["judges"][j]["batch_price_in"], pf["judges"][j]["batch_price_out"]
        fl = R.PRICE_FLOOR.get(j)
        if fl:
            pi, po = max(pi, fl[0]), max(po, fl[1])
        per[j] = round(tk["prompt_mean"] * pi + tk["completion_mean"] * po, 6)
    rep["cost"]["planning_per_pair"] = per
    d = rep["agreement"]["primary_disagreement_rate"] or 0.25
    new = 760
    if None not in per.values():
        c1 = new * (per["argon"] + per["astra"]) + new * d * per["opus"]
        c2 = new * (per["argon"] + per["opus"]) + new * d * per["astra"]
        for name, c in (("C1", c1), ("C2", c2)):
            tot = act + c * 1.10
            rep["projection"][name] = {"main_api": round(c, 2), "with_pilot_and_retries": round(tot, 2), "with_fee": round(tot * (1 + a.fee), 2),
                                       "under_34_2": tot * (1 + a.fee) <= 34.2}
        rep["projection"]["assumptions"] = {"new_pairs": new, "arbiter_share": d, "retry_margin": 0.10, "fee": a.fee,
                                            "argon_price_note": "per-pair cost observed at the price billed during the pilot; if billed at the promotional rate, the main stage doubles Argon's cost"}
    # reproduction of results: re-derive every judgment from the stored raw responses and compare with the ledger
    led = {(r["batch_id"], r["pair_id"]): r for r in L.rows if r["event"] == "result"}
    same = diff = missing = 0
    for bid in batches:
        fp = os.path.join(a.work, "raw", f"{bid}.results.json")
        if not os.path.exists(fp):
            missing += 1; continue
        for x in json.load(open(fp)):
            body = ((x.get("response") or {}).get("body") or {})
            content = ((body.get("choices") or [{}])[0].get("message") or {}).get("content")
            jd, err = C.parse_judgment(content)
            lr = led.get((bid, x.get("custom_id")))
            ok = lr is not None and ((jd is None and not lr["valid"]) or (jd is not None and lr["valid"] and lr["judgment"] == jd))
            same += ok; diff += not ok
    rep["reproduction_from_raw"] = {"identical": same, "different": diff, "batches_without_raw": missing}
    with open(a.out, "w") as fh:
        json.dump(rep, fh, indent=1, ensure_ascii=False)
    print(json.dumps({j: {k: rep["judges"][j][k] for k in ("passes_all_hard", "hard_pass", "Q6_sentinel_accuracy", "cost")} for j in J}, ensure_ascii=False))
    print(json.dumps({"agreement": {k: v for k, v in rep["agreement"].items() if k != "primary_disagreement_by_stratum"}, "bias": rep["bias"],
                      "projection": rep["projection"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

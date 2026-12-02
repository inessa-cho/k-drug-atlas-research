#!/usr/bin/env python3
"""E3 C1 labels: combine the primary judges (Gemini 4 Argon v2, GPT-6.2 Astra) and the arbiter (Claude Opus 5.5) into
S1 / U tiers (stdlib, no network). Rules are the pre-approved ones (E3_VALIDATION_METHODOLOGY.md §113-114,
E3_V1_PILOT_CRITERIA.md §3, §5):

  vote        = binary relevance (grade >= 1) of one judge. A vote is usable only if the response was valid, the judge did not
                flag needs_expert or low confidence, and (for a positive vote) every evidence quote is verbatim in the passage.
  no arbiter  : both primaries usable and agree  -> S1 (grade = min of the positive grades; a 1/2 split is recorded)
  arbiter     : primaries disagree, or either primary vote is unusable (invalid, quote check failed, expert/low confidence)
  after arb.  : a side with >= 2 usable votes and more usable votes than the other side -> S1, else U
  negative-candidate states: neg_llm_confirmed (S1 grade 0) | pos_llm_found (S1 grade >= 1) | neg_unresolved (U)
                             | neg_unverified (not audited) | neg_deterministic (R-NEG-1, from the S0 candidates)

  python3 -I judge_labels.py --pairs pairs_main.jsonl --src argon=<W2>:pilot-v2 --src astra=<W1>:pilot --src opus=<W1>:pilot \
      --main <W3>:main --out <dir> [--arb-list arb.json]   # --arb-list only writes the pairs that still need the arbiter
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import judge_analyze as A  # noqa: E402
import judge_common as C  # noqa: E402
import judge_run as R  # noqa: E402

PRIMARY = ("argon", "astra")
ARBITER = "opus"


def results(work, stage, judge):
    """pair_id -> latest valid result row; plus pair_id -> number of attempts (non-check chunks)."""
    L = R.Ledger(work); chunk = {k: v["chunk"] for k, v in L.batches().items()}
    ok, att, last = {}, collections.Counter(), {}
    for r in L.rows:
        if r["event"] != "result" or r["stage"] != stage or r["judge"] != judge or chunk.get(r["batch_id"]) in R.CHECK_CHUNKS:
            continue
        att[r["pair_id"]] += 1; last[r["pair_id"]] = r
        if r["valid"]:
            ok[r["pair_id"]] = r
    return ok, att, last


def vote(rec, passage):
    """-> dict(state, pos, grade, ...) where state in usable | missing | invalid | quote_fail | flagged."""
    if rec is None:
        return {"state": "missing"}
    if not rec.get("valid"):
        return {"state": "invalid", "error": rec.get("error")}
    j = rec["judgment"]; g = int(j["grade"])
    v = {"pos": g >= 1, "grade": g, "quotes": C.quotes_of(j), "condition_mismatch": j["condition_mismatch"],
         "about_asked_product": j["about_asked_product"], "confidence": j["confidence"], "needs_expert": j["needs_expert"],
         "rationale": j["rationale"]}
    qok = C.quotes_verified(j, passage)
    v["quote_verified"] = qok
    if g >= 1 and not qok:
        v["state"] = "quote_fail"
    elif j["needs_expert"] or j["confidence"] == "low":
        v["state"] = "flagged"
    else:
        v["state"] = "usable"
    return v


def decide(votes, use_arbiter=True):
    a, b = votes["argon"], votes["astra"]
    if a["state"] == "usable" and b["state"] == "usable" and a["pos"] == b["pos"]:
        g = min(a["grade"], b["grade"]) if a["pos"] else 0
        return {"tier": "S1", "grade": g, "arbitrated": False, "split_1_2": a["pos"] and a["grade"] != b["grade"], "reason": "primaries agree"}
    why = "primaries disagree" if (a["state"] == "usable" and b["state"] == "usable") else \
        "primary vote unusable: " + ", ".join(f"{k}={votes[k]['state']}" for k in PRIMARY if votes[k]["state"] != "usable")
    if not use_arbiter:
        return {"tier": "pending_arbiter", "reason": why}
    usable = [votes[k] for k in (*PRIMARY, ARBITER) if votes.get(k, {}).get("state") == "usable"]
    npos = sum(v["pos"] for v in usable); nneg = len(usable) - npos
    if npos >= 2 and npos > nneg:
        return {"tier": "S1", "grade": min(v["grade"] for v in usable if v["pos"]), "arbitrated": True,
                "split_1_2": len({v["grade"] for v in usable if v["pos"]}) > 1, "reason": why + "; resolved positive"}
    if nneg >= 2 and nneg > npos:
        return {"tier": "S1", "grade": 0, "arbitrated": True, "split_1_2": False, "reason": why + "; resolved negative"}
    return {"tier": "U", "grade": None, "arbitrated": True, "reason": why + f"; unresolved (usable pos {npos}, neg {nneg}, arbiter "
            f"{votes.get(ARBITER, {}).get('state', 'missing')})"}


def neg_state(row, d):
    if row["cls"] != "neg":
        return None
    if d["tier"] == "U":
        return "neg_unresolved"
    return "pos_llm_found" if d["grade"] >= 1 else "neg_llm_confirmed"


def parse_src(s):
    k, rest = s.split("=", 1); w, st = rest.rsplit(":", 1)
    return k, (os.path.expanduser(w), st)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pairs", required=True); ap.add_argument("--src", action="append", required=True, help="judge=<work>:<stage> for pilot-reused pairs")
    ap.add_argument("--main", required=True, help="<work>:<stage> of the main judging"); ap.add_argument("--out", required=True)
    ap.add_argument("--arb-list", help="write the new pairs that need the arbiter to this file and exit")
    a = ap.parse_args()
    pairs = R.load_pairs(a.pairs)
    src = dict(parse_src(s) for s in a.src); mw, ms = a.main.rsplit(":", 1); mw = os.path.expanduser(mw)
    res = {}
    for j in (*PRIMARY, ARBITER):
        res[("pilot", j)] = results(*src[j], j)
        res[("main", j)] = results(mw, ms, j)
    out_rows = []
    for pid in sorted(pairs):
        z = pairs[pid]; origin = "pilot" if z["pilot_reused"] else "main"
        votes = {}
        for j in (*PRIMARY, ARBITER):
            ok, att, last = res[(origin, j)]
            votes[j] = vote(ok.get(pid) or last.get(pid), z["passage"])
            votes[j]["attempts"] = att.get(pid, 0)
        out_rows.append((z, votes, origin))
    if a.arb_list:
        need = [z["pair_id"] for z, v, o in out_rows if o == "main" and decide(v, use_arbiter=False)["tier"] == "pending_arbiter"]
        with open(a.arb_list, "w") as fh:
            json.dump({"pairs": need, "n": len(need)}, fh)
        print(json.dumps({"need_arbiter": len(need)})); return 0
    os.makedirs(a.out, exist_ok=True)
    labels = []
    for z, votes, origin in out_rows:
        d = decide(votes)
        labels.append({"pair_id": z["pair_id"], "qid": z["qid"], "docid": z["docid"], "propagate_to": z.get("propagate_to") or [],
                       "query_set": z["query_set"], "split": z["split"], "lang": z["lang"], "type": z["type"], "cls": z["cls"], "roles": z["roles"],
                       "stratum": z["stratum"], "rel_product": z["rel_product"], "neg_source": z.get("neg_source"), "s0_text": z["s0_text"],
                       "s0_product": z["s0_product"], "origin": origin, **d, "neg_state": neg_state(z, d),
                       "votes": {j: {k: v.get(k) for k in ("state", "grade", "quote_verified", "condition_mismatch", "confidence", "needs_expert",
                                                            "attempts", "error")} for j, v in votes.items()},
                       "quotes": {j: v.get("quotes") for j, v in votes.items() if v.get("quotes")},
                       "rationales": {j: v.get("rationale") for j, v in votes.items() if v.get("rationale")}})
    with open(os.path.join(a.out, "labels_c1.jsonl"), "w", encoding="utf-8") as fh:
        for r in labels:
            fh.write(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n")
    rep = report(labels, pairs, res, mw, ms)
    with open(os.path.join(a.out, "labels_report.json"), "w") as fh:
        json.dump(rep, fh, indent=1, ensure_ascii=False)
    write_qrels(labels, a.out)
    print(json.dumps({"tiers": rep["tiers"], "need_arbiter": rep["arbitration"]["sent"], "quote_fail": rep["quote_checks"]["by_judge_origin"]}, ensure_ascii=False))
    return 0


def write_qrels(labels, out):
    """Draft (not frozen) S1 text-level qrels per query set and split, the U list, and the negative-state table."""
    for qs in ("curated", "template"):
        for sp in ("dev", "test"):
            rows = []
            for r in labels:
                if r["query_set"] == qs and r["split"] == sp and r["tier"] == "S1":
                    for d in [r["docid"], *r["propagate_to"]]:
                        rows.append(f"{r['qid']} 0 {d} {r['grade']}\n")
            with open(os.path.join(out, f"qrels_s1_text_{qs}_{sp}.draft.trec"), "w") as fh:
                fh.writelines(sorted(set(rows)))
    with open(os.path.join(out, "u_pairs.draft.tsv"), "w") as fh:
        fh.write("pair_id\tqid\tdocid\tquery_set\tsplit\tcls\treason\n")
        for r in labels:
            if r["tier"] == "U":
                fh.write(f"{r['pair_id']}\t{r['qid']}\t{r['docid']}\t{r['query_set']}\t{r['split']}\t{r['cls']}\t{r['reason']}\n")


def report(labels, pairs, res, mw, ms):
    ct = lambda f, rows=labels: dict(sorted(collections.Counter(f(r) for r in rows).items()))  # noqa: E731
    rep = {"tiers": ct(lambda r: r["tier"]), "tiers_by_class": ct(lambda r: f"{r['cls']}|{r['tier']}"),
           "tiers_by_query_set": ct(lambda r: f"{r['query_set']}|{r['tier']}"), "tiers_by_lang": ct(lambda r: f"{r['lang']}|{r['tier']}"),
           "tiers_by_origin": ct(lambda r: f"{r['origin']}|{r['tier']}"),
           "grade_by_class": ct(lambda r: f"{r['cls']}|{r['grade']}" if r["tier"] == "S1" else f"{r['cls']}|U"),
           "split_1_2_recorded": sum(1 for r in labels if r.get("split_1_2"))}
    # text level: S1 grade vs the structural S0 text grade; product level: S1 relevance vs S0 product relevance
    s1 = [r for r in labels if r["tier"] == "S1"]
    rep["text_level_s0_vs_s1"] = ct(lambda r: f"s0_text={r['s0_text']} -> s1={r['grade']}", s1)
    rep["product_level_s0_vs_s1"] = ct(lambda r: f"s0_product={r['s0_product']} -> s1_relevant={r['grade'] >= 1}", s1)
    rep["text_level_agreement_binary"] = round(sum((r["s0_text"] >= 1) == (r["grade"] >= 1) for r in s1) / len(s1), 4) if s1 else None
    rep["by_query_set_lang"] = {}
    for qs in ("curated", "template"):
        for lg in ("ko", "en"):
            rr = [r for r in labels if r["query_set"] == qs and r["lang"] == lg]
            if rr:
                rep["by_query_set_lang"][f"{qs}|{lg}"] = {"n": len(rr), "S1": sum(r["tier"] == "S1" for r in rr), "U": sum(r["tier"] == "U" for r in rr),
                                                          "S1_relevant": sum(1 for r in rr if r["tier"] == "S1" and r["grade"] >= 1)}
    # negative audit
    negs = [r for r in labels if r["cls"] == "neg"]
    rep["neg_audit"] = {"audited": len(negs), "states": ct(lambda r: r["neg_state"], negs)}
    for key in ("stratum", "rel_product", "neg_source", "lang"):
        g = collections.defaultdict(collections.Counter)
        for r in negs:
            g[r[key]][r["neg_state"]] += 1
        rep["neg_audit"][f"by_{key}"] = {k: dict(v) | {"pos_found_rate": round(v["pos_llm_found"] / sum(v.values()), 4)} for k, v in sorted(g.items())}
    found = sum(1 for r in negs if r["neg_state"] == "pos_llm_found"); resolved = sum(1 for r in negs if r["neg_state"] != "neg_unresolved")
    rep["neg_audit"]["false_negative_rate_estimate"] = round(found / resolved, 4) if resolved else None
    # primary agreement and disagreement types
    both = [r for r in labels if r["votes"]["argon"]["state"] == "usable" and r["votes"]["astra"]["state"] == "usable"]
    for name, rows in (("all", both), ("main_new", [r for r in both if r["origin"] == "main"]), ("pilot", [r for r in both if r["origin"] == "pilot"])):
        rep.setdefault("agreement", {})[name] = {"n": len(rows), "kappa_binary": A.kappa([r["votes"]["argon"]["grade"] >= 1 for r in rows],
                                                                                           [r["votes"]["astra"]["grade"] >= 1 for r in rows]),
                                                 "exact_grade": round(sum(r["votes"]["argon"]["grade"] == r["votes"]["astra"]["grade"] for r in rows) / len(rows), 4) if rows else None}
    dis = [r for r in both if (r["votes"]["argon"]["grade"] >= 1) != (r["votes"]["astra"]["grade"] >= 1)]
    rep["disagreement"] = {"n": len(dis), "by_stratum": ct(lambda r: r["stratum"], dis), "by_class": ct(lambda r: r["cls"], dis),
                           "direction": ct(lambda r: "argon_pos_astra_neg" if r["votes"]["argon"]["grade"] >= 1 else "astra_pos_argon_neg", dis),
                           "condition_mismatch_flag_of_negative_voter": ct(lambda r: (r["votes"]["astra"] if r["votes"]["argon"]["grade"] >= 1 else r["votes"]["argon"])["condition_mismatch"], dis)}
    arb = [r for r in labels if r.get("arbitrated")]
    rep["arbitration"] = {"sent": len(arb), "reasons": ct(lambda r: r["reason"].split(";")[0].split(":")[0], arb),
                          "outcome": ct(lambda r: r["reason"].split("; ")[-1].split(" (")[0] if r["tier"] == "S1" else "unresolved -> U", arb),
                          "arbiter_state": ct(lambda r: r["votes"]["opus"]["state"], arb)}
    rep["u_reasons"] = ct(lambda r: r["reason"], [r for r in labels if r["tier"] == "U"])
    # quote checks per judge and origin (positive votes with a valid response)
    qc = {}
    for r in labels:
        for j, v in r["votes"].items():
            if v["state"] in ("usable", "quote_fail", "flagged") and (v["grade"] or 0) >= 1:
                if j == ARBITER and not r.get("arbitrated"):
                    continue
                k = f"{j}|{r['origin']}"; qc.setdefault(k, [0, 0]); qc[k][1] += 1; qc[k][0] += v["quote_verified"] is False
    rep["quote_checks"] = {"by_judge_origin": {k: {"fail": f, "positive_votes": n, "fail_rate": round(f / n, 4)} for k, (f, n) in sorted(qc.items())}}
    rep["invalid_after_retries"] = ct(lambda r: ",".join(sorted(j for j, v in r["votes"].items() if v["state"] in ("invalid", "missing") and
                                                              (j != ARBITER or r.get("arbitrated")))) or "none")
    # cost of the main stage
    L = R.Ledger(mw); b = [v for v in L.batches().values() if v["stage"] == ms]
    rep["main_cost"] = {"actual": round(sum(v["actual_cost"] or 0 for v in b), 6),
                        "by_judge": {j: round(sum(v["actual_cost"] or 0 for v in b if v["judge"] == j), 6) for j in (*PRIMARY, ARBITER)},
                        "batches": len(b)}
    rep["unaudited"] = {"negatives_not_audited": None}
    return rep


if __name__ == "__main__":
    raise SystemExit(main())

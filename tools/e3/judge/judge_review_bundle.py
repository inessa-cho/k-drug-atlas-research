#!/usr/bin/env python3
"""Light-review bundle after C1 judging (stdlib, no network): the 180 e3-v3 query items + 30 judgment-audit items.

  python3 -I judge_review_bundle.py --labels labels_c1.jsonl --pairs pairs_main.jsonl --light <e3-v3 light_review_bundle.json> --out bundle.json

Judgment-audit items (lay-checkable, the reviewer answers agree / disagree / unsure; needs-expert sends it to U):
  15 S1 positives (primaries agree), 5 S1 negatives, 5 arbitrated pairs, 5 U pairs that are not expert-flagged.
Selection is stratified by language and query set and seeded, so it is reproducible.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random

JUDGE_NAMES = {"argon": "Gemini 4 Argon", "astra": "GPT-6.2 Astra", "opus": "Claude Opus 5.5"}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--labels", required=True); ap.add_argument("--pairs", required=True); ap.add_argument("--light", required=True)
    ap.add_argument("--out", required=True); ap.add_argument("--seed", default="20261130")
    a = ap.parse_args()
    labels = [json.loads(l) for l in open(a.labels, encoding="utf-8")]
    pairs = {z["pair_id"]: z for z in (json.loads(l) for l in open(a.pairs, encoding="utf-8"))}
    light = json.load(open(a.light, encoding="utf-8"))
    qitems = [it for it in light["items"] if it.get("kind") != "judgment_audit"]
    prods = {it["qid"]: it.get("products", []) for it in qitems}
    r = random.Random(f"{a.seed}:light-audit")

    def pick(rows, n):
        rows = sorted(rows, key=lambda x: x["pair_id"]); r.shuffle(rows)
        out, seen = [], set()
        for key in (lambda x: (x["lang"], x["query_set"]), lambda x: None):      # first spread over lang x set, then fill
            for x in rows:
                if len(out) >= n:
                    break
                k = key(x)
                if x["pair_id"] in {y["pair_id"] for y in out} or (k is not None and k in seen):
                    continue
                out.append(x); seen.add(k)
        return out

    s1 = [x for x in labels if x["tier"] == "S1"]
    groups = [("S1 양성 (주 판정 일치)", pick([x for x in s1 if x["grade"] >= 1 and not x.get("arbitrated")], 15)),
              ("S1 음성 (주 판정 일치)", pick([x for x in s1 if x["grade"] == 0 and not x.get("arbitrated")], 5)),
              ("중재로 결정", pick([x for x in s1 if x.get("arbitrated")], 5)),
              ("U (미결정, 전문가 표시 없음)", pick([x for x in labels if x["tier"] == "U" and not any((v or {}).get("needs_expert") for v in x["votes"].values())], 5))]
    audit = []
    for gname, rows in groups:
        for x in rows:
            z = pairs[x["pair_id"]]
            js = []
            for j in ("argon", "astra", "opus"):
                v = x["votes"][j]
                if v["state"] in ("missing",) or (j == "opus" and not x.get("arbitrated")):
                    continue
                qs = (x.get("quotes") or {}).get(j) or []
                js.append({"judge": JUDGE_NAMES[j], "grade": v.get("grade"), "rationale": (x.get("rationales") or {}).get(j, ""),
                           "quote": qs[0] if qs else "", "quotes": qs, "quote_verified": v.get("quote_verified"), "state": v["state"]})
            audit.append({"item_id": f"J{len(audit) + 1:03d}", "kind": "judgment_audit", "qid": x["qid"], "pair_id": x["pair_id"],
                          "query_set": x["query_set"], "type": x["type"], "lang": x["lang"], "split": x["split"], "text": z["query"],
                          "products": prods.get(x["qid"], []), "realism_flags": [], "audit_group": gname, "tier": x["tier"],
                          "grade": x.get("grade"), "doc_text": z["passage"], "judgments": js})
    bundle = {"version": "e3-v3-c1", "ui": "light", "dataset": "e3-v3", "items": qitems + audit,
              "note": light.get("note", "") + " C1 judgment-audit items appended (30).",
              "source": {"labels_sha256": hashlib.sha256(open(a.labels, "rb").read()).hexdigest(),
                         "light_v3_sha256": hashlib.sha256(open(a.light, "rb").read()).hexdigest()}}
    with open(a.out, "w", encoding="utf-8") as fh:
        json.dump(bundle, fh, ensure_ascii=False, indent=1)
    print(json.dumps({"query_items": len(qitems), "audit_items": len(audit), "groups": {g: len(rows) for g, rows in groups}}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

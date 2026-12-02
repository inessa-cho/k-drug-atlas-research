#!/usr/bin/env python3
"""Independent verification of an N-3 output (read-only). Stdlib only.

  python3 -I verify_n3.py --out <n3 dir> --n1 <N-1 run dir> --n2-db <N-2 er.sqlite> [--repro <dir>] [--sample-every 997]
                          [--raw-root ~/research/k-drug-atlas] [--max-parts N]

V2 record coverage (rec_uid sets equal N-1)   V3 relation counts (P1/N-1 references)   V4 mirror status recomputed from
the output rows and compared with N-1's dur_rule_symmetry annotation   V5 codes unchanged, no D↔M crossing   V6 sqlite
integrity/FK + every item/ingredient present in N-2   V7 provenance trace to raw files   V8 reproducibility
V9 inputs opened   V10 status kinds equal their source counts, no sale-suspension status
"""
from __future__ import annotations

import argparse
import glob
import gzip
import hashlib
import json
import os
import sqlite3
import sys
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import build_n3 as bn  # noqa: E402

EXPECT = {"rules": 838, "product_pairs": 319657, "pairs_rows_sum": 789716, "pairs_with_multiple_ingr_pair_rules": 4347,
          "pairs_with_2_contents": 53305, "pairs_with_2_remarks": 29191, "pairs_with_2_content_remark": 72006,
          "name_variant_groups": 3480, "dur_duplication_groups": 268, "rule_mirror_status": {"exact": 676, "partial": 162},
          "rules_without_reverse": 0, "rules_with_multiple_contents": []}
DATASETS = {"dur_combination_row": ["dur_combination"], "dur_item_flag": bn.DUR_SINGLE,
            "recall_row": ["recall_drug_detail", "recall_etc_detail"], "recall_list_match": ["recall_drug_list", "recall_etc_list"]}


def rows(out, t):
    with gzip.open(os.path.join(out, "tables", f"{t}.jsonl.gz"), "rt", encoding="utf-8") as fh:
        for line in fh:
            yield json.loads(line)


def raw_records(path):
    if path.endswith(".xml"):
        root = ET.fromstring(open(path, "rb").read())
        return [{e.tag: (e.text if e.text is not None else "") for e in it} for it in root.findall("./body/items/item")]
    with open(path, encoding="utf-8") as fh:
        d = json.load(fh)
    return [it["item"] if isinstance(it, dict) and list(it) == ["item"] else it for it in d["body"]["items"] or []]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True); ap.add_argument("--n1", required=True); ap.add_argument("--n2-db", required=True)
    ap.add_argument("--repro"); ap.add_argument("--sample-every", type=int, default=997)
    ap.add_argument("--raw-root", default="~/research/k-drug-atlas"); ap.add_argument("--max-parts", type=int)
    a = ap.parse_args()
    out, n1 = os.path.expanduser(a.out), os.path.expanduser(a.n1)
    rep = json.load(open(os.path.join(out, "reports", "n3_report.json")))
    S = rep["summary"]
    res = {}

    # ---- scan N-1 inputs: rec_uid index and code values
    index, values = {}, set()
    used = sorted({d for ds in DATASETS.values() for d in ds} | {"dur_product"})
    for ds in used:
        for p in sorted(glob.glob(os.path.join(n1, "shard-*", ds, "part-*.jsonl.gz")))[: a.max_parts or None]:
            with gzip.open(p, "rt", encoding="utf-8") as fh:
                for i, line in enumerate(fh):
                    if not line.strip():
                        continue
                    r = json.loads(line)
                    index[r["rec_uid"]] = (ds, p, i)
                    for f, v in r["fields"].items():
                        val = v.get("value")
                        if isinstance(val, str):
                            values.add(val)
                        for x in v.get("items") or []:
                            values.add(x.get("code") if isinstance(x, dict) else x)
    # ---- V2 coverage
    cov = {}
    for t, dss in DATASETS.items():
        got = {r["rec_uid"] for r in rows(out, t)}
        want = {u for u, (ds, _, _) in index.items() if ds in dss}
        cov[t] = {"input": len(want), "output": len(got), "missing": len(want - got), "extra": len(got - want)}
    pt_src = {r["rec_uid"] for r in rows(out, "dur_product_type")}
    want = {u for u, (ds, _, _) in index.items() if ds == "dur_product"}
    cov["dur_product_type(sources)"] = {"input": len(want), "output": len(pt_src), "missing": len(want - pt_src), "extra": len(pt_src - want)}
    res["V2_coverage"] = {"ok": all(c["missing"] == 0 and c["extra"] == 0 for c in cov.values()), "tables": cov}

    # ---- V3 relation counts
    if a.max_parts:
        res["V3_relations"] = {"ok": True, "skipped": "partial build"}
    else:
        diff = {k: {"expected": v, "got": S.get(k)} for k, v in EXPECT.items() if S.get(k) != v}
        res["V3_relations"] = {"ok": not diff, "differences": diff}

    # ---- V4 mirror status recomputed from output rows, compared with N-1 annotation
    rp, ingr = defaultdict(set), {}
    for r in rows(out, "dur_combination_row"):
        rp[r["dur_seq"]].add((r["item_seq"], r["mixture_item_seq"])); ingr[r["dur_seq"]] = (r["ingr_code"], r["mixture_ingr_code"])
    by = defaultdict(set)
    for s, ip in ingr.items():
        by[ip].add(s)
    mine_status = {}
    for s, (i1, i2) in ingr.items():
        rev = by.get((i2, i1), set())
        m = {(y, x) for x, y in rp[s]}; u = set().union(*(rp[x] for x in rev)) if rev else set()
        mine_status[s] = "no_reverse" if not rev else "exact" if m == u else "partial" if m & u else "disjoint"
    out_status = {r["rule_id"]: r["mirror_status"] for r in rows(out, "dur_rule")}
    sym = json.load(open(glob.glob(os.path.join(n1, "shard-*", "reports", "dur_rule_symmetry.json"))[0]))
    n1_status = {r["rule_id"]: r["mirror_status"] for r in sym["rules"]}
    dis_out = sorted(s for s in mine_status if mine_status[s] != out_status.get(s))
    dis_n1 = sorted(s for s in mine_status if not a.max_parts and mine_status[s] != n1_status.get(s))
    res["V4_mirror"] = {"ok": not dis_out and not dis_n1, "recomputed": dict(Counter(mine_status.values())),
                        "differs_from_output": dis_out[:10], "differs_from_n1_annotation": dis_n1[:10]}

    # ---- V5 codes unchanged; no D/M crossing
    bad = []
    checks = {"dur_combination_row": ["dur_seq", "item_seq", "mixture_item_seq", "ingr_code", "mixture_ingr_code"],
              "dur_item_flag": ["item_seq", "ingr_code", "dur_seq"], "dur_product_type": ["item_seq", "type_code"],
              "recall_row": ["item_seq"], "recall_event": ["item_seq"]}
    for t, cols in checks.items():
        for r in rows(out, t):
            for c in cols:
                if r.get(c) is not None and r[c] not in values:
                    bad.append({"table": t, "col": c, "value": r[c]})
    cross = 0
    for r in rows(out, "dur_item_flag"):
        for m in r["mix_ingr"]:
            if m["code"] and m["code_system"] != ("D" if m["code"].startswith("D") else "M" if m["code"].startswith("M") else "other"):
                cross += 1
            if m["code"] and m["code"] not in values:
                bad.append({"table": "dur_item_flag.mix_ingr", "value": m["code"]})
    res["V5_codes"] = {"ok": not bad and cross == 0, "violations": len(bad), "examples": bad[:5], "code_system_mismatch": cross}

    # ---- V6 sqlite + references into N-2
    db = sqlite3.connect(f"file:{os.path.join(out, 'n3.sqlite')}?mode=ro", uri=True); db.execute("PRAGMA foreign_keys=ON")
    integ = db.execute("PRAGMA integrity_check").fetchone()[0]; fk = db.execute("PRAGMA foreign_key_check").fetchall()
    cm = {t: {"sqlite": db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0], "jsonl": sum(1 for _ in rows(out, t))} for t in bn.SCHEMA}
    cm = {t: v for t, v in cm.items() if v["sqlite"] != v["jsonl"]}
    db.close()
    n2 = sqlite3.connect(f"file:{os.path.expanduser(a.n2_db)}?mode=ro&immutable=1", uri=True)
    prod = {r[0] for r in n2.execute("SELECT item_seq FROM product")}
    ing = {r[0] for r in n2.execute("SELECT ingr_code FROM dur_ingredient")}
    n2.close()
    miss = Counter()
    for r in rows(out, "dur_combination_row"):
        miss["item"] += (r["item_seq"] not in prod) + (r["mixture_item_seq"] not in prod)
        miss["ingr"] += (r["ingr_code"] not in ing) + (r["mixture_ingr_code"] not in ing)
    for r in rows(out, "dur_item_flag"):
        miss["item"] += r["item_seq"] not in prod
    for r in rows(out, "recall_row"):
        miss["recall_item"] += bool(r["item_seq"]) and r["item_seq"] not in prod
    res["V6_integrity"] = {"ok": bool(integ == "ok" and not fk and not cm and (a.max_parts or not any(miss.values()))),
                           "integrity_check": integ, "foreign_key_violations": len(fk), "count_mismatch": cm,
                           "missing_in_n2": dict(miss)}

    # ---- V7 provenance
    raw_root = os.path.expanduser(a.raw_root)
    k = traced = ok = 0; fails = []; cache = {}
    for t in ("dur_combination_row", "dur_item_flag", "recall_row", "recall_list_match"):
        for r in rows(out, t):
            k += 1
            if k % a.sample_every:
                continue
            ds, p, i = index[r["rec_uid"]]
            with gzip.open(p, "rt", encoding="utf-8") as fh:
                for j, line in enumerate(fh):
                    if j == i:
                        n = json.loads(line); break
            pv = n["_prov"]; rp_ = os.path.join(raw_root, pv["run_id"], pv["shard"], pv["raw_path"])
            if rp_ not in cache:
                with open(rp_, "rb") as fh:
                    sha = hashlib.sha256(fh.read()).hexdigest()
                cache.clear(); cache[rp_] = (sha, raw_records(rp_))
            sha, recs = cache[rp_]
            km = pv.get("raw_keys", {})
            recon = {km.get(f, f): v["raw"] for f, v in n["fields"].items()}
            item = (n["fields"].get("ITEM_SEQ") or {}).get("value")
            good = sha == pv["raw_sha256"] and bn.canon(recs[pv["index"]]) == bn.canon(recon) and r.get("item_seq") == item
            traced += 1; ok += good
            if not good and len(fails) < 10:
                fails.append({"table": t, "rec_uid": r["rec_uid"]})
    res["V7_provenance"] = {"ok": traced > 0 and ok == traced, "sampled": traced, "matched": ok, "failures": fails}

    # ---- V8 reproducibility
    if a.repro:
        def man(d):
            with open(os.path.join(d, "OUTPUT_MANIFEST.sha256")) as fh:
                return dict(reversed(x.split("  ", 1)) for x in fh.read().splitlines() if x)
        m1, m2 = man(out), man(os.path.expanduser(a.repro))
        r2 = json.load(open(os.path.join(os.path.expanduser(a.repro), "reports", "n3_report.json")))
        logical = {p for p in set(m1) | set(m2) if p != "n3.sqlite"}
        differing = sorted(p for p in logical if m1.get(p) != m2.get(p))
        res["V8_reproducibility"] = {"ok": not differing and rep["table_digests"] == r2["table_digests"], "files_compared": len(logical),
                                     "differing": differing[:20], "sqlite_bytes_identical": m1.get("n3.sqlite") == m2.get("n3.sqlite")}

    # ---- V9 inputs
    op = json.load(open(os.path.join(out, "reports", "inputs_opened.json")))
    res["V9_inputs"] = {"ok": not op["forbidden_paths_opened"] and set(op["n2_tables_read"]) <= bn.N2_ALLOWED
                        and not [f for f in op["n1_files"] if f.startswith("..")],
                        "n1_files": op["n1_n"], "n2_tables_read": op["n2_tables_read"]}

    # ---- V10 status kinds
    kinds = Counter(r["kind"] for r in rows(out, "status_observation"))
    n2 = sqlite3.connect(f"file:{os.path.expanduser(a.n2_db)}?mode=ro&immutable=1", uri=True)
    permit_n = n2.execute("SELECT COUNT(*) FROM product WHERE product_category='in_permit'").fetchone()[0]
    claim_n = n2.execute("SELECT COUNT(*) FROM claim_code WHERE in_hira='1'").fetchone()[0]
    n2.close()
    ev_n = sum(1 for _ in rows(out, "recall_event"))
    want = {"permit": permit_n, "reimbursement": claim_n, "recall_event": ev_n}
    res["V10_status"] = {"ok": dict(kinds) == want, "got": dict(kinds), "expected": want,
                         "sale_suspension_status_rows": kinds.get("sale_suspension", 0)}

    res["all_ok"] = all(v["ok"] for k2, v in res.items() if k2.startswith("V"))
    print(json.dumps(res, ensure_ascii=False, indent=1))
    return 0 if res["all_ok"] else 1


if __name__ == "__main__":
    sys.exit(main())

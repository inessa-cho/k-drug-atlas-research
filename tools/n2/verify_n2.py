#!/usr/bin/env python3
"""Independent verification of an N-2 output (read-only). Stdlib only.

  python3 -I verify_n2.py --out <n2 dir> --input <N-1 run dir> [--repro <second n2 dir>] [--sample-every 997]
                          [--raw-root ~/research/k-drug-atlas]

V2 coverage      every input record of the used datasets is referenced by an output row (or listed in unlinked);
                 dur_combination is aggregated, so its per-side record counts must add up exactly
V3 no transform  every code value in the output equals some N-1 `value` of the corresponding input fields
V4 baselines     P1/N-1 reference numbers are reproduced
V5 sqlite        integrity_check ok, foreign_key_check empty, row counts = jsonl line counts
V6 provenance    every Nth output row with a rec_uid: row values equal the N-1 record, and the N-1 record's raw
                 source (run/shard/raw_path, raw_sha256, index) re-reads to the same raw values
V7 repro         tables/ and reports/ (except n2_report.json, resources.json) byte-identical; table digests equal
V8 inputs        only files inside the input run were opened; none on the restricted ATC path
"""
from __future__ import annotations

import argparse
import glob
import gzip
import hashlib
import json
import os
import re
import sqlite3
import sys
import xml.etree.ElementTree as ET
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import build_er as be  # noqa: E402

P1 = {"products": 78438, "permit_edi_codes": 21703, "permit_edi_in_hira": 21700, "price_gnl_codes": 14076,
      "price_gnl_linked": 12601, "p1_dur_class5_vs_hira": {"n_src": 107, "matched": 105},
      "dm_cooccurrence": {"pairs": 1545, "D_codes": 943, "M_codes": 1433}, "atc_distinct": 2226,
      "permit_detail_main_m": {"n_src": 5578, "defined": 5488}}
CODE_COLS = {"product": ["item_seq"], "claim_code": ["mds_cd", "gnl_nm_cd", "meft_div_no"], "gnl_code": ["gnl_nm_cd"],
             "material": ["mtral_code"], "dur_ingredient": ["ingr_code"], "atc_code": ["code"], "drug_class": ["code"],
             "product_claim_code": ["item_seq", "mds_cd"], "product_material": ["item_seq", "mtral_code"],
             "product_dur_ingredient": ["item_seq", "ingr_code"], "product_class": ["item_seq", "code"],
             "product_atc": ["item_seq", "atc_code"], "claim_code_gnl": ["mds_cd", "gnl_nm_cd"],
             "gnl_component": ["gnl_nm_cd", "meft_div_no"], "ingredient_row": ["item_seq", "mtral_code"],
             "dm_cooccurrence": ["ingr_code", "mtral_code"], "class_crosswalk_candidate": ["mfds_code", "hira_code"]}
CODE_FIELDS = {"ITEM_SEQ", "itemSeq", "MIXTURE_ITEM_SEQ", "mdsCd", "gnlNmCd", "MTRAL_CODE", "INGR_CODE", "MIXTURE_INGR_CODE",
               "ATC_CODE", "CLASS_CODE", "MIXTURE_CLASS_CODE", "CLASS_NO", "meftDivNo", "PRDUCT_TYPE"}
LIST_CODE_FIELDS = {"EDI_CODE", "MAIN_ITEM_INGR", "INGR_NAME", "MAIN_INGR", "MIXTURE_MAIN_INGR"}


def rows(out: str, table: str):
    with gzip.open(os.path.join(out, "tables", f"{table}.jsonl.gz"), "rt", encoding="utf-8") as fh:
        for line in fh:
            yield json.loads(line)


def raw_records(path: str):
    if path.endswith(".xml"):
        root = ET.fromstring(open(path, "rb").read())
        return [{e.tag: (e.text if e.text is not None else "") for e in it} for it in root.findall("./body/items/item")]
    with open(path, encoding="utf-8") as fh:
        d = json.load(fh)
    return [it["item"] if isinstance(it, dict) and list(it) == ["item"] else it for it in d["body"]["items"] or []]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True); ap.add_argument("--input", required=True); ap.add_argument("--repro")
    ap.add_argument("--sample-every", type=int, default=997)
    ap.add_argument("--raw-root", default="~/research/k-drug-atlas")
    ap.add_argument("--max-parts", type=int, help="smoke test: must match the build")
    a = ap.parse_args()
    out, inp = os.path.expanduser(a.out), os.path.expanduser(a.input)
    res, fail = {}, []
    rep = json.load(open(os.path.join(out, "reports", "n2_report.json")))

    # ---- scan input once: counts, code values, rec_uid index, dur_combination side counts
    values, index, n_in, combo = set(), {}, Counter(), Counter()
    for ds in be.USED:
        for p in sorted(glob.glob(os.path.join(inp, "shard-*", ds, "part-*.jsonl.gz")))[: a.max_parts or None]:
            with gzip.open(p, "rt", encoding="utf-8") as fh:
                for i, line in enumerate(fh):
                    if not line.strip():
                        continue
                    r = json.loads(line); n_in[ds] += 1
                    index[r["rec_uid"]] = (ds, p, i)
                    for f, v in r["fields"].items():
                        val = v.get("value")
                        if f in CODE_FIELDS and val is not None:
                            values.add(val["code"] if isinstance(val, dict) and "code" in val else val)
                        if f in LIST_CODE_FIELDS:
                            for x in v.get("items") or []:
                                values.add(x.get("code") if isinstance(x, dict) else x)
                    if ds == "dur_combination":
                        g = lambda f: (r["fields"].get(f) or {}).get("value")  # noqa: E731
                        combo["main"] += bool(g("ITEM_SEQ") and g("INGR_CODE"))
                        combo["mixture"] += bool(g("MIXTURE_ITEM_SEQ") and g("MIXTURE_INGR_CODE"))
    values.discard(None)

    # ---- V2 coverage
    ref = set()
    for t, col in (("product_source", "rec_uid"), ("claim_code", "rec_uid"), ("gnl_component", "rec_uid"),
                   ("ingredient_row", "rec_uid")):
        ref.update(r[col] for r in rows(out, t) if r.get(col))
    ref.update(r["code"] for r in rows(out, "unlinked") if r["kind"] == "record_without_item_seq")
    by_ds = Counter(index[u][0] for u in ref if u in index)
    pdi = Counter()
    for r in rows(out, "product_dur_ingredient"):
        if r["dataset"].startswith("dur_combination"):
            pdi["mixture" if r["dataset"].endswith(":mixture") else "main"] += r["n_records"]
    cov = {}
    for ds in be.USED:
        if ds == "dur_combination":
            cov[ds] = {"input": n_in[ds], "main_side_expected": combo["main"], "main_side_got": pdi["main"],
                       "mixture_side_expected": combo["mixture"], "mixture_side_got": pdi["mixture"],
                       "ok": combo["main"] == pdi["main"] and combo["mixture"] == pdi["mixture"]}
        else:
            cov[ds] = {"input": n_in[ds], "referenced": by_ds[ds], "ok": n_in[ds] == by_ds[ds]}
    res["V2_coverage"] = {"ok": all(c["ok"] for c in cov.values()), "per_dataset": cov,
                          "unknown_rec_uids": len(ref - set(index))}
    res["V2_coverage"]["ok"] &= res["V2_coverage"]["unknown_rec_uids"] == 0

    # ---- V3 no transformation of codes
    bad = []
    for t, cols in CODE_COLS.items():
        for r in rows(out, t):
            for c in cols:
                v = r.get(c)
                if v is not None and v not in values:
                    bad.append({"table": t, "column": c, "value": v})
    res["V3_codes_unchanged"] = {"ok": not bad, "violations": len(bad), "examples": bad[:10], "distinct_input_codes": len(values)}

    # ---- V4 baselines
    L = rep["links"]
    got = {"products": L["products"], "permit_edi_codes": L["permit_edi_codes"], "permit_edi_in_hira": L["permit_edi_in_hira"],
           "price_gnl_codes": L["price_gnl_codes"], "price_gnl_linked": L["price_gnl_linked"],
           "p1_dur_class5_vs_hira": L["p1_dur_class5_vs_hira"], "dm_cooccurrence": L["dm_cooccurrence"],
           "atc_distinct": rep["row_counts"]["atc_code"]}
    main_m = {r["mtral_code"]: r for r in rows(out, "material") if "permit_detail.MAIN_ITEM_INGR" in r["referenced_by"]}
    got["permit_detail_main_m"] = {"n_src": len(main_m), "defined": sum(1 for r in main_m.values() if r["defined"])}
    diff = {k: {"expected": v, "got": got[k]} for k, v in P1.items() if got[k] != v}
    res["V4_baselines"] = {"ok": not diff, "differences": diff, "values": got}

    # ---- V5 sqlite
    db = sqlite3.connect(f"file:{os.path.join(out, 'er.sqlite')}?mode=ro", uri=True)
    db.execute("PRAGMA foreign_keys=ON")
    integ = db.execute("PRAGMA integrity_check").fetchone()[0]
    fk = db.execute("PRAGMA foreign_key_check").fetchall()
    cnt_mismatch = {}
    for t in be.SCHEMA:
        n_db = db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        n_js = sum(1 for _ in rows(out, t))
        if n_db != n_js:
            cnt_mismatch[t] = {"sqlite": n_db, "jsonl": n_js}
    db.close()
    res["V5_sqlite"] = {"ok": integ == "ok" and not fk and not cnt_mismatch, "integrity_check": integ,
                        "foreign_key_violations": len(fk), "count_mismatch": cnt_mismatch}

    # ---- V6 provenance trace
    raw_root = os.path.expanduser(a.raw_root)
    traced = ok = 0; fails = []; k = 0; cache = {}
    checks = {"product_source": lambda r, n: n.get("content_hash") == r["content_hash"],
              "claim_code": lambda r, n: n["fields"]["mdsCd"]["value"] == r["mds_cd"],
              "gnl_component": lambda r, n: (n["fields"].get("gnlNmCd") or {}).get("value") == r["gnl_nm_cd"],
              "ingredient_row": lambda r, n: (n["fields"].get("MTRAL_CODE") or {}).get("value") == r["mtral_code"]}
    for t, chk in checks.items():
        for r in rows(out, t):
            if not r.get("rec_uid"):
                continue
            k += 1
            if k % a.sample_every:
                continue
            traced += 1
            ds, p, i = index[r["rec_uid"]]
            with gzip.open(p, "rt", encoding="utf-8") as fh:
                for j, line in enumerate(fh):
                    if j == i:
                        n = json.loads(line); break
            pv = n["_prov"]
            rp = os.path.join(raw_root, pv["run_id"], pv["shard"], pv["raw_path"])
            if rp not in cache:
                with open(rp, "rb") as fh:
                    sha = hashlib.sha256(fh.read()).hexdigest()
                cache.clear(); cache[rp] = (sha, raw_records(rp))
            sha, recs = cache[rp]
            km = pv.get("raw_keys", {})
            recon = {km.get(f, f): v["raw"] for f, v in n["fields"].items()}
            good = (chk(r, n) and n["rec_uid"] == r["rec_uid"] and sha == pv["raw_sha256"]
                    and be.canon(recs[pv["index"]]) == be.canon(recon))
            ok += good
            if not good and len(fails) < 10:
                fails.append({"table": t, "rec_uid": r["rec_uid"]})
    res["V6_provenance"] = {"ok": traced > 0 and ok == traced, "sampled": traced, "matched": ok, "failures": fails,
                            "every_nth": a.sample_every}

    # ---- V7 reproducibility
    if a.repro:
        def man(d):
            with open(os.path.join(d, "OUTPUT_MANIFEST.sha256")) as fh:
                return dict(reversed(x.split("  ", 1)) for x in fh.read().splitlines() if x)
        m1, m2 = man(out), man(os.path.expanduser(a.repro))
        r2 = json.load(open(os.path.join(os.path.expanduser(a.repro), "reports", "n2_report.json")))
        logical = {p for p in set(m1) | set(m2) if p != "er.sqlite"}
        differing = sorted(p for p in logical if m1.get(p) != m2.get(p))
        res["V7_reproducibility"] = {"ok": not differing and rep["table_digests"] == r2["table_digests"],
                                     "files_compared": len(logical), "differing": differing[:20],
                                     "table_digests_equal": rep["table_digests"] == r2["table_digests"],
                                     "sqlite_bytes_identical": m1.get("er.sqlite") == m2.get("er.sqlite")}

    # ---- V8 inputs opened
    op = json.load(open(os.path.join(out, "reports", "inputs_opened.json")))
    outside = [f for f in op["files"] if f.startswith("..") or os.path.isabs(f)]
    res["V8_inputs"] = {"ok": not op["forbidden_paths_opened"] and not outside and op["n"] > 0,
                        "files_opened": op["n"], "forbidden": op["forbidden_paths_opened"], "outside_input_run": outside[:5]}

    res["all_ok"] = all(v["ok"] for k2, v in res.items() if k2.startswith("V"))
    print(json.dumps(res, ensure_ascii=False, indent=1))
    return 0 if res["all_ok"] else 1


if __name__ == "__main__":
    sys.exit(main())

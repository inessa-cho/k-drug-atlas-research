#!/usr/bin/env python3
"""Independent verification of an N-4 output (read-only). Stdlib only.

  python3 -I verify_n4.py --out <n4 dir> --n1 <N-1 run dir> --n2-db <er.sqlite> --n3-db <n3.sqlite> [--repro <dir>]
                          [--sample-every 499] [--raw-root ~/research/k-drug-atlas] [--partial]

Expected counts are recomputed with SQL from the N-2/N-3 *sqlite* files (the builder read the JSONL tables).
V2 node/edge counts per type   V3 no dangling edges, unique and recomputable edge ids   V4 product_view blocks equal the
graph neighbourhood of each product   V5 official/unofficial separation   V6 keys unchanged, D/M kept apart, status kinds
separate   V7 provenance: node/edge → N-2/N-3 row → N-1 record → raw file   V8 reproducibility   V9 sqlite integrity, inputs
(V1 = `rsm verify` of the three input runs is recorded separately by the run procedure.)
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
from collections import Counter, defaultdict

FORBIDDEN = re.compile(r"hira[-_]atc|atc[-_]mapping|reference-hira-atc", re.I)
OFFICIAL_TYPES = {"HAS_CLAIM_CODE", "HAS_GENERIC_CODE", "HAS_COMPONENT", "CONTAINS_MATERIAL", "HAS_DUR_INGREDIENT", "IN_CLASS",
                  "HAS_ATC", "MADE_BY", "RULE_FROM", "RULE_TO", "REVERSE_OF", "SAME_INGREDIENT_PAIR_AS", "CONTRAINDICATED_WITH",
                  "DUR_COMBINATION_WITH", "FLAG_ON", "FLAG_INGREDIENT", "FLAG_CONDITION", "IN_CATEGORY", "IN_GROUP",
                  "LISTS_DUR_CATEGORY", "RECALL_OF"}
UNOFFICIAL_TYPES = {"CANDIDATE_SAME_SUBSTANCE", "CANDIDATE_SAME_CLASS"}
N2_OFFICIAL = {"atc_code", "claim_code", "claim_code_gnl", "drug_class", "dur_ingredient", "gnl_code", "gnl_component", "material",
               "product", "product_atc", "product_attr_variant", "product_claim_code", "product_class", "product_dur_ingredient",
               "product_material", "product_source", "unlinked"}
# column(s) holding rec_uids per source table (for V7)
RECUID_COLS = {"n2.product": ["canonical_rec_uids"], "n2.claim_code": ["rec_uid"], "n2.claim_code_gnl": ["rec_uid"],
               "n2.gnl_component": ["rec_uid"], "n2.product_claim_code": ["rec_uids"], "n2.product_material": ["rec_uids"],
               "n2.product_dur_ingredient": ["first_rec_uid"], "n2.product_class": ["rec_uids"], "n2.product_atc": ["rec_uids"],
               "n3.dur_item_flag": ["rec_uid"], "n3.dur_product_type": ["rec_uid"], "n3.recall_event": ["rec_uids"]}


def canon(o) -> str:
    return json.dumps(o, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def h16(*parts) -> str:
    return hashlib.sha256(canon(list(parts)).encode()).hexdigest()[:16]


def jl(path):
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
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
    ap.add_argument("--out", required=True); ap.add_argument("--n1", required=True)
    ap.add_argument("--n2-db", required=True); ap.add_argument("--n3-db", required=True)
    ap.add_argument("--repro"); ap.add_argument("--sample-every", type=int, default=499)
    ap.add_argument("--raw-root", default="~/research/k-drug-atlas"); ap.add_argument("--partial", action="store_true")
    a = ap.parse_args()
    out, n1 = os.path.expanduser(a.out), os.path.expanduser(a.n1)
    e2 = sqlite3.connect(f"file:{os.path.expanduser(a.n2_db)}?mode=ro&immutable=1", uri=True)
    e3 = sqlite3.connect(f"file:{os.path.expanduser(a.n3_db)}?mode=ro&immutable=1", uri=True)
    q2 = lambda s: e2.execute(s).fetchall()  # noqa: E731
    q3 = lambda s: e3.execute(s).fetchall()  # noqa: E731
    res = {}

    # ---------------------------------------------------------------- expected keys and counts from sqlite
    di = {r[0] for r in q2("SELECT ingr_code FROM dur_ingredient")}
    cond_d, flag_cond = set(), set()
    for uid, mi in q3("SELECT rec_uid, mix_ingr FROM dur_item_flag"):
        for m in json.loads(mi or "[]"):
            if m.get("code"):
                flag_cond.add((uid, m["code"]))
                if m["code"].startswith("D") and m["code"] not in di:
                    cond_d.add(m["code"])
    cats = {r[0] for r in q3("SELECT type_name FROM dur_item_flag")}
    for (tn,) in q3("SELECT type_names FROM dur_type") + q3("SELECT type_name FROM dur_rule"):
        cats.update(json.loads(tn))
    want_keys = {
        "Product": {r[0] for r in q2("SELECT item_seq FROM product")},
        "Company": {r[0] for r in q2("SELECT DISTINCT bizrno FROM product WHERE bizrno IS NOT NULL AND bizrno <> ''")},
        "ClaimCode": {r[0] for r in q2("SELECT mds_cd FROM claim_code")},
        "GenericCode": {r[0] for r in q2("SELECT gnl_nm_cd FROM gnl_code")},
        "GenericComponent": {r[0] for r in q2("SELECT rec_uid FROM gnl_component")},
        "Material": {r[0] for r in q2("SELECT mtral_code FROM material")},
        "DurIngredient": di | cond_d,
        "DrugClass": {f"{s}:{c}" for s, c in q2("SELECT system, code FROM drug_class")},
        "AtcCode": {r[0] for r in q2("SELECT code FROM atc_code")},
        "DurRule": {r[0] for r in q3("SELECT rule_id FROM dur_rule")},
        "DurFlag": {r[0] for r in q3("SELECT rec_uid FROM dur_item_flag")},
        "DurCategory": cats,
        "DurDuplicationGroup": {r[0] for r in q3("SELECT dur_seq FROM dur_duplication_group")},
        "RecallEvent": {r[0] for r in q3("SELECT event_id FROM recall_event")},
    }
    one = lambda c, s: c.execute(s).fetchone()[0]  # noqa: E731
    want_edges = {
        "HAS_CLAIM_CODE": one(e2, "SELECT COUNT(*) FROM (SELECT DISTINCT item_seq, mds_cd FROM product_claim_code)"),
        "HAS_GENERIC_CODE": one(e2, "SELECT COUNT(*) FROM claim_code_gnl"),
        "HAS_COMPONENT": one(e2, "SELECT COUNT(*) FROM gnl_component"),
        "CONTAINS_MATERIAL": one(e2, "SELECT COUNT(*) FROM (SELECT DISTINCT item_seq, mtral_code, role FROM product_material)"),
        "HAS_DUR_INGREDIENT": one(e2, "SELECT COUNT(*) FROM (SELECT DISTINCT item_seq, ingr_code FROM product_dur_ingredient)"),
        "IN_CLASS": one(e2, "SELECT COUNT(*) FROM (SELECT DISTINCT item_seq, system, code FROM product_class)"),
        "HAS_ATC": one(e2, "SELECT COUNT(*) FROM product_atc"),
        "MADE_BY": one(e2, "SELECT COUNT(*) FROM product WHERE bizrno IS NOT NULL AND bizrno <> ''"),
        "RULE_FROM": one(e3, "SELECT COUNT(*) FROM dur_rule"), "RULE_TO": one(e3, "SELECT COUNT(*) FROM dur_rule"),
        "REVERSE_OF": one(e3, "SELECT COUNT(*) FROM dur_rule_reverse"),
        "SAME_INGREDIENT_PAIR_AS": one(e3, "SELECT COUNT(*) FROM dur_rule_same_ingr_pair"),
        "CONTRAINDICATED_WITH": one(e3, "SELECT COUNT(*) FROM dur_ingredient_edge"),
        "DUR_COMBINATION_WITH": one(e3, "SELECT COUNT(*) FROM dur_product_pair"),
        "FLAG_ON": one(e3, "SELECT COUNT(*) FROM dur_item_flag"),
        "FLAG_INGREDIENT": one(e3, "SELECT COUNT(*) FROM dur_item_flag WHERE ingr_code IS NOT NULL AND ingr_code <> ''"),
        "FLAG_CONDITION": len(flag_cond),
        "IN_CATEGORY": one(e3, "SELECT COUNT(*) FROM dur_item_flag") + sum(len(json.loads(t)) for (t,) in q3("SELECT type_name FROM dur_rule")),
        "IN_GROUP": one(e3, "SELECT COUNT(*) FROM dur_item_flag WHERE dur_type='dur_duplication' AND dur_seq IS NOT NULL AND dur_seq <> ''"),
        "LISTS_DUR_CATEGORY": one(e3, "SELECT COUNT(*) FROM dur_product_type"),
        "RECALL_OF": one(e3, "SELECT COUNT(*) FROM recall_event"),
    }
    want_unoff = {"CANDIDATE_SAME_SUBSTANCE": one(e2, "SELECT COUNT(*) FROM dm_cooccurrence"),
                  "CANDIDATE_SAME_CLASS": one(e2, "SELECT COUNT(*) FROM class_crosswalk_candidate WHERE status='unofficial_candidate'")}

    # ---------------------------------------------------------------- read nodes
    G = os.path.join(out, "graph")
    keys, ids, node_props = defaultdict(set), set(), {}
    sample_items = []
    k = 0
    for n in jl(os.path.join(G, "nodes.jsonl.gz")):
        keys[n["type"]].add(n["key"]); ids.add(n["id"])
        if n["id"] != f"kda:{n['type']}:{n['key']}":
            res.setdefault("_bad_node_ids", []).append(n["id"])
        if n["type"] in ("Product", "ClaimCode"):
            node_props[n["id"]] = {"permit_status": n["props"].get("permit_status"), "reimbursement_status": n["props"].get("reimbursement_status"),
                                   "sale_suspension": n["props"].get("sale_suspension"), "has_reimb_key": "reimbursement_status" in n["props"],
                                   "has_permit_key": "permit_status" in n["props"]}
        k += 1
        if k % a.sample_every == 0:
            sample_items.append(("node", n["type"], n["prov"], n["key"]))

    # ---------------------------------------------------------------- read edges (streamed)
    ecount, ucount = Counter(), Counter()
    seen_ids, dup, dangling, bad_id, dm_cross = set(), 0, Counter(), 0, 0
    flag_official = {"core_unofficial_flag": 0, "core_candidate_types": 0, "unofficial_official_flag": 0, "unofficial_other_types": 0}
    nb = defaultdict(lambda: defaultdict(set))         # product id -> view block -> set
    k = 0

    def disc(e):
        return {"CONTAINS_MATERIAL": e["props"].get("role"), "IN_CLASS": e["props"].get("system"),
                "CONTRAINDICATED_WITH": e["props"].get("content_hash")}.get(e["type"], "")

    for fname, official in (("edges.jsonl.gz", True), ("edges_unofficial.jsonl.gz", False)):
        for e in jl(os.path.join(G, fname)):
            t = e["type"]
            (ecount if official else ucount)[t] += 1
            if e["id"] in seen_ids:
                dup += 1
            seen_ids.add(e["id"])
            if e["id"] != h16(t, e["src"], e["dst"], disc(e)):
                bad_id += 1
            for end in ("src", "dst"):
                if e[end] not in ids:
                    dangling[t] += 1
            if official:
                flag_official["core_unofficial_flag"] += e["official"] is not True
                flag_official["core_candidate_types"] += t not in OFFICIAL_TYPES
            else:
                flag_official["unofficial_official_flag"] += e["official"] is not False
                flag_official["unofficial_other_types"] += t not in UNOFFICIAL_TYPES
                continue
            s, d = e["src"], e["dst"]
            if t == "FLAG_CONDITION":
                code_sys = e["props"]["code_system"]
                dm_cross += not ((code_sys == "D" and d.startswith("kda:DurIngredient:D")) or (code_sys == "M" and d.startswith("kda:Material:M")))
            key = lambda x: x.split(":", 2)[2]  # noqa: E731
            if t == "HAS_CLAIM_CODE":
                nb[s]["claim"].add(key(d))
            elif t == "CONTAINS_MATERIAL":
                nb[s]["mat:" + e["props"]["role"]].add(key(d))
            elif t == "HAS_DUR_INGREDIENT":
                nb[s]["dur_ingr"].add(key(d))
            elif t == "IN_CLASS":
                nb[s]["class"].add(key(d))
            elif t == "HAS_ATC":
                nb[s]["atc"].add(key(d))
            elif t == "DUR_COMBINATION_WITH":
                nb[s]["partner"].add(d); nb[d]["partner"].add(s)
            elif t == "FLAG_ON":
                nb[d]["flag"].add(key(s))
            elif t == "LISTS_DUR_CATEGORY":
                nb[s]["listed"].add(e["props"]["type_code"])
            elif t == "RECALL_OF":
                nb[d]["recall"].add(key(s))
            elif t == "MADE_BY":
                nb[s]["company"].add(key(d))
            k += 1
            if k % a.sample_every == 0:
                sample_items.append(("edge", t, e["prov"], None))

    got_counts = {t: len(v) for t, v in keys.items()}
    want_counts = {t: len(v) for t, v in want_keys.items()}
    if a.partial:
        res["V2_counts"] = {"ok": True, "skipped": "partial build", "nodes": got_counts, "edges": dict(ecount)}
    else:
        nd = {t: {"expected": want_counts[t], "got": got_counts.get(t, 0)} for t in want_counts if want_counts[t] != got_counts.get(t, 0)}
        ed = {t: {"expected": v, "got": ecount.get(t, 0)} for t, v in want_edges.items() if v != ecount.get(t, 0)}
        ud = {t: {"expected": v, "got": ucount.get(t, 0)} for t, v in want_unoff.items() if v != ucount.get(t, 0)}
        res["V2_counts"] = {"ok": not nd and not ed and not ud and not set(ecount) - set(want_edges), "node_differences": nd,
                            "edge_differences": ed, "unofficial_differences": ud, "nodes": dict(sorted(got_counts.items())),
                            "nodes_total": sum(got_counts.values()), "edges": dict(sorted(ecount.items())), "edges_total": sum(ecount.values()),
                            "unofficial": dict(ucount)}
    res["V3_edges"] = {"ok": not dangling and dup == 0 and bad_id == 0 and not res.get("_bad_node_ids"),
                       "dangling": dict(dangling), "duplicate_ids": dup, "id_not_recomputable": bad_id,
                       "bad_node_ids": len(res.pop("_bad_node_ids", []))}

    # ---------------------------------------------------------------- V4 product view vs graph
    nv, mism, view_text_bad, status_bad = 0, Counter(), 0, Counter()
    examples = []
    for v in jl(os.path.join(out, "product_view.jsonl.gz")):
        nv += 1
        p = f"kda:Product:{v['item_seq']}"
        g = nb.get(p, {})
        cmp = {"claim": {c["mds_cd"] for c in v["claim_codes"]["codes"]},
               "dur_ingr": {d["ingr_code"] for d in v["ingredients"]["dur_ingredients"]},
               "class": {f"{s}:{c['code']}" for s, cs in v["classes"].items() for c in cs},
               "atc": {x["code"] for x in v["atc"]},
               "flag": {r["rec_uid"] for rs in v["dur"]["single_item"].values() for r in rs},
               "listed": {x["type_code"] for x in v["dur"]["listed_types"]},
               "recall": {x["event_id"] for x in v["recalls"]["events"]},
               "company": {v["identity"]["bizrno"]} if v["identity"]["bizrno"] else set()}
        for ro in ("main", "listed", "ingredient_detail", "dur_main_ingr"):
            cmp["mat:" + ro] = {x["mtral_code"] for x in v["ingredients"][ro]}
        for blk, s in cmp.items():
            if s != g.get(blk, set()):
                mism[blk] += 1
                if len(examples) < 5:
                    examples.append([v["item_seq"], blk])
        comb = v["dur"]["combination"]
        if (comb["n_partner_products"] if comb else 0) != len(g.get("partner", ())):
            mism["partner"] += 1
        if v["dur"]["n_single_item_records"] != len(cmp["flag"]):
            mism["flag_count"] += 1
        txt = canon(v)
        view_text_bad += ("CANDIDATE_" in txt) or ("unofficial_candidate" in txt)
        np_ = node_props.get(p, {})
        ps = np_.get("permit_status")
        status_bad["permit_mismatch"] += (v["status_summary"]["permit"] != (ps["value"] if ps else "not_in_permit"))
        status_bad["sale_suspension"] += v["status_summary"]["sale_suspension"] != "no_source_data"
    n_products = len(want_keys["Product"])
    res["V4_product_view"] = {"ok": (a.partial or nv == n_products) and not mism, "rows": nv, "expected_rows": n_products,
                              "block_mismatch": dict(mism), "examples": examples}

    # ---------------------------------------------------------------- V5 separation
    res["V5_official_separation"] = {"ok": not any(flag_official.values()) and view_text_bad == 0, **flag_official,
                                     "product_views_mentioning_candidates": view_text_bad}

    # ---------------------------------------------------------------- V6 keys, D/M, statuses
    key_diff = {t: {"missing": len(want_keys[t] - keys.get(t, set())), "extra": len(keys.get(t, set()) - want_keys[t])}
                for t in want_keys if want_keys[t] != keys.get(t, set())}
    permit_obs = {r[0]: r[1] for r in q3("SELECT subject_id, value FROM status_observation WHERE kind='permit'")}
    reimb_obs = {r[0]: r[1] for r in q3("SELECT subject_id, value FROM status_observation WHERE kind='reimbursement'")}
    other_kinds = q3("SELECT DISTINCT kind FROM status_observation WHERE kind NOT IN ('permit','reimbursement','recall_event')")
    pg = {i.split(":", 2)[2]: x["permit_status"]["value"] for i, x in node_props.items() if i.startswith("kda:Product:") and x["permit_status"]}
    rg = {i.split(":", 2)[2]: x["reimbursement_status"]["value"] for i, x in node_props.items() if i.startswith("kda:ClaimCode:") and x["reimbursement_status"]}
    cross = sum(x["has_reimb_key"] for i, x in node_props.items() if i.startswith("kda:Product:")) + \
        sum(x["has_permit_key"] for i, x in node_props.items() if i.startswith("kda:ClaimCode:"))
    sale = Counter(x["sale_suspension"] for i, x in node_props.items() if i.startswith("kda:Product:"))
    res["V6_codes_status"] = {
        "ok": (a.partial or not key_diff) and dm_cross == 0 and pg == permit_obs and rg == reimb_obs and cross == 0
        and set(sale) <= {"no_source_data"} and not other_kinds and not any(status_bad.values()),
        "key_differences": key_diff, "flag_condition_code_system_mismatch": dm_cross,
        "permit_status": {"graph": len(pg), "source": len(permit_obs), "equal": pg == permit_obs},
        "reimbursement_status": {"graph": len(rg), "source": len(reimb_obs), "equal": rg == reimb_obs},
        "cross_kind_properties": cross, "sale_suspension_values": dict(sale), "other_status_kinds_in_source": other_kinds,
        "product_view_status": dict(status_bad)}

    # ---------------------------------------------------------------- V7 provenance
    uid_sets: dict[str, set] = {}

    def uids_of(table):
        if table not in uid_sets:
            db, t = (e2, table[3:]) if table.startswith("n2.") else (e3, table[3:])
            s = set()
            for c in RECUID_COLS.get(table, []):
                for (v,) in db.execute(f"SELECT {c} FROM {t}"):
                    if v:
                        s.update(json.loads(v) if v.startswith("[") else [v])
            uid_sets[table] = s
        return uid_sets[table]

    row_ok = row_n = uid_ok = uid_n = 0
    fails, trace = [], {}
    for kind, t, pv, key in sample_items:
        table = pv["table"]
        db, tn = (e2, table[3:]) if table.startswith("n2.") else (e3, table[3:])
        kv = pv.get("key") or {}
        if kv:
            row_n += 1
            where = " AND ".join(f"{c} = ?" for c in kv)
            hit = db.execute(f"SELECT 1 FROM {tn} WHERE {where} LIMIT 1", [str(v) for v in kv.values()]).fetchone()
            row_ok += bool(hit)
            if not hit and len(fails) < 10:
                fails.append({"kind": kind, "type": t, "table": table, "key": kv})
        for u in pv.get("rec_uids", [])[:3]:
            uid_n += 1
            good = u in uids_of(table)
            uid_ok += good
            if good:
                trace.setdefault(u, (t, kv.get("item_seq") or (key if t == "Product" else None)))
            elif len(fails) < 10:
                fails.append({"kind": kind, "type": t, "table": table, "rec_uid": u})
    # trace the referenced rec_uids to N-1 records and raw files
    found = {}
    pat = re.compile(r'"rec_uid":"([0-9a-f]+)"')
    for p in sorted(glob.glob(os.path.join(n1, "shard-*", "*", "part-*.jsonl.gz"))):
        if FORBIDDEN.search(p):
            continue
        with gzip.open(p, "rt", encoding="utf-8") as fh:
            for line in fh:
                ms = pat.findall(line[-200:]) or pat.findall(line)
                if ms and ms[-1] in trace:
                    r = json.loads(line)
                    if r["rec_uid"] in trace:
                        found[r["rec_uid"]] = r
    raw_root = os.path.expanduser(a.raw_root)
    traced = raw_ok = item_ok = item_n = 0
    cache = {}
    for u, (t, item) in sorted(trace.items()):
        r = found.get(u)
        if r is None:
            fails.append({"rec_uid": u, "error": "not in N-1"}) if len(fails) < 10 else None
            continue
        pvv = r["_prov"]; rp = os.path.join(raw_root, pvv["run_id"], pvv["shard"], pvv["raw_path"])
        if rp not in cache:
            with open(rp, "rb") as fh:
                sha = hashlib.sha256(fh.read()).hexdigest()
            cache.clear(); cache[rp] = (sha, raw_records(rp))
        sha, recs = cache[rp]
        km = pvv.get("raw_keys", {})
        recon = {km.get(f, f): v["raw"] for f, v in r["fields"].items()}
        good = sha == pvv["raw_sha256"] and canon(recs[pvv["index"]]) == canon(recon)
        traced += 1; raw_ok += good
        if item:
            item_n += 1
            item_ok += any(v.get("value") == item for v in r["fields"].values())
        if not good and len(fails) < 10:
            fails.append({"rec_uid": u, "error": "raw mismatch"})
    res["V7_provenance"] = {"ok": row_n > 0 and row_ok == row_n and uid_ok == uid_n and traced == len(trace) and raw_ok == traced
                            and item_ok == item_n and traced > 0,
                            "sampled": len(sample_items), "source_rows": [row_ok, row_n], "rec_uids_in_source": [uid_ok, uid_n],
                            "traced_to_raw": [raw_ok, traced, len(trace)], "item_seq_matches_n1": [item_ok, item_n], "failures": fails}

    # ---------------------------------------------------------------- V8 reproducibility
    if a.repro:
        def man(d):
            with open(os.path.join(d, "OUTPUT_MANIFEST.sha256")) as fh:
                return dict(reversed(x.split("  ", 1)) for x in fh.read().splitlines() if x)
        m1, m2 = man(out), man(os.path.expanduser(a.repro))
        differing = sorted(p for p in set(m1) | set(m2) if m1.get(p) != m2.get(p))
        res["V8_reproducibility"] = {"ok": not differing, "files_compared": len(set(m1) | set(m2)), "differing": differing[:20],
                                     "sqlite_bytes_identical": m1.get("n4.sqlite") == m2.get("n4.sqlite")}

    # ---------------------------------------------------------------- V9 sqlite + inputs
    db = sqlite3.connect(f"file:{os.path.join(out, 'n4.sqlite')}?mode=ro", uri=True)
    integ = db.execute("PRAGMA integrity_check").fetchone()[0]
    sq = {"node": one(db, "SELECT COUNT(*) FROM node"), "edge": one(db, "SELECT COUNT(*) FROM edge"),
          "edge_unofficial": one(db, "SELECT COUNT(*) FROM edge_unofficial"), "product_view": one(db, "SELECT COUNT(*) FROM product_view")}
    dang_sql = one(db, "SELECT COUNT(*) FROM edge e LEFT JOIN node a ON a.id=e.src LEFT JOIN node b ON b.id=e.dst WHERE a.id IS NULL OR b.id IS NULL")
    db.close()
    op = json.load(open(os.path.join(out, "reports", "inputs_opened.json")))
    jsonl = {"node": sum(got_counts.values()), "edge": sum(ecount.values()), "edge_unofficial": sum(ucount.values()), "product_view": nv}
    res["V9_sqlite_inputs"] = {
        "ok": integ == "ok" and sq == jsonl and dang_sql == 0 and not op["forbidden_paths_opened"]
        and set(op["n2_tables_core"]) <= N2_OFFICIAL and set(op["n2_tables_unofficial_only"]) <= {"dm_cooccurrence", "class_crosswalk_candidate"}
        and all("/permit_detail/" in f for f in op["n1_files"]),
        "integrity_check": integ, "sqlite_counts": sq, "jsonl_counts": jsonl, "sqlite_dangling_edges": dang_sql,
        "n1_files": op["n1_n"], "n2_tables_core": op["n2_tables_core"], "n2_tables_unofficial_only": op["n2_tables_unofficial_only"],
        "n3_tables": op["n3_tables"], "forbidden_paths_opened": op["forbidden_paths_opened"]}

    res["all_ok"] = all(v["ok"] for k2, v in res.items() if k2.startswith("V"))
    print(json.dumps(res, ensure_ascii=False, indent=1))
    return 0 if res["all_ok"] else 1


if __name__ == "__main__":
    sys.exit(main())

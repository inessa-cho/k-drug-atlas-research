#!/usr/bin/env python3
"""N-3: DUR and recall models for K-Drug Atlas (n3-v1.0). Stdlib only.

  python3 -I build_n3.py --n1 <N-1 run dir> --n2-db <N-2 er.sqlite> --out <dir> --job-id <id> [--max-parts N]

Inputs (read-only): N-1 norm-v1.1 run (dur_*, recall_*, permit_detail and pill for barcodes) and the N-2 SQLite
(official tables only: product, claim_code, dur_ingredient, material — the unofficial D2/D3 tables are never read).
Outputs: <out>/n3.sqlite, <out>/tables/<table>.jsonl.gz (canonical), <out>/reports/*.json, <out>/OUTPUT_MANIFEST.sha256

Policy (docs/data-audit/2026-11-28/N3_PLAN.md, approved 2026-11-28 with defaults F1–F5):
  • every raw DUR / recall record stays one row (rec_uid → N-1 `_prov` → raw file); derived views never replace them
  • rule (DUR_SEQ, directed) and product pair (undirected view) are different tables; all rules, warnings and remarks
    of a pair are listed, none is chosen; partial mirror rules are not merged and missing pairs are not filled
  • links only by exact equality of official codes (DUR_SEQ, ITEM_SEQ, D codes, M codes as written, barcodes);
    D and M codes are never converted into each other
  • permit status, reimbursement status and recall events are separate kinds; sale suspension has no source data,
    so it is never a status (recall text that literally says 판매중지 is only flagged)
  • recall list↔detail: linked only when the exact key gives one detail row; otherwise ambiguous/unmatched
"""
from __future__ import annotations

import argparse
import glob
import gzip
import hashlib
import json
import os
import re
import resource
import sqlite3
import sys
import time
from collections import Counter, defaultdict

sys.path.insert(0, os.path.expanduser("~/.local/lib/kda"))
try:
    import kda_state  # noqa: E402
except ImportError:
    kda_state = None

N3_VERSION = "n3-v1.0"
FORBIDDEN = re.compile(r"hira[-_]atc|atc[-_]mapping|reference-hira-atc", re.I)
N2_ALLOWED = {"product", "claim_code", "dur_ingredient", "material"}
DUR_SINGLE = ["dur_age", "dur_dose", "dur_duplication", "dur_duration", "dur_elderly", "dur_extended_release", "dur_pregnancy"]
RECALL_DETAIL = {"recall_drug_detail": "drug", "recall_etc_detail": "etc"}
RECALL_LIST = {"recall_drug_list": "drug", "recall_etc_list": "etc"}
DATE_F = {"drug": "RECALL_COMMAND_DATE", "etc": "RTRVL_CMMND_DT"}
SALE_STOP = re.compile(r"판매\s*중지")
HARD_REFERENCES = {"combination_item", "combination_ingr", "flag_item", "flag_ingr", "product_type_item", "recall_item_missing_in_n2_product"}


def canon(o) -> str:
    return json.dumps(o, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def h16(*parts) -> str:
    return hashlib.sha256(canon(list(parts)).encode()).hexdigest()[:16]


def intkey(x):
    return (0, int(x)) if isinstance(x, str) and x.isdigit() else (1, str(x))


class N1:
    def __init__(self, root: str, max_parts: int | None):
        if FORBIDDEN.search(root):
            raise SystemExit("refusing restricted path")
        self.root, self.max_parts, self.opened, self.counts = root, max_parts, [], Counter()

    def records(self, ds: str):
        ps = sorted(glob.glob(os.path.join(self.root, "shard-*", ds, "part-*.jsonl.gz")))
        for p in ps[: self.max_parts] if self.max_parts else ps:
            if FORBIDDEN.search(p):
                raise SystemExit(f"refusing restricted path {p}")
            self.opened.append(os.path.relpath(p, self.root))
            with gzip.open(p, "rt", encoding="utf-8") as fh:
                for line in fh:
                    if line.strip():
                        self.counts[ds] += 1
                        yield json.loads(line)


class N2:
    def __init__(self, path: str):
        if FORBIDDEN.search(path):
            raise SystemExit("refusing restricted path")
        self.path = path
        self.db = sqlite3.connect(f"file:{path}?mode=ro&immutable=1", uri=True)
        self.tables_read: set[str] = set()

    def q(self, table: str, cols: str, where: str = ""):
        if table not in N2_ALLOWED:                     # unofficial D2/D3 tables and anything else: refused
            raise SystemExit(f"N-2 table {table} is not allowed in N-3")
        self.tables_read.add(table)
        return self.db.execute(f"SELECT {cols} FROM {table} {where}").fetchall()


def F(r, f):
    x = r["fields"].get(f)
    return None if x is None else x.get("value")


def ITEMS(r, f):
    x = r["fields"].get(f)
    return [] if not x else (x.get("items") or [])


def coded(items):
    out = []
    for x in items:
        if isinstance(x, dict):
            c = x.get("code")
            out.append({"code": c, "label": x.get("label"),
                        "code_system": None if not c else "D" if c.startswith("D") else "M" if c.startswith("M") else "other"})
    return out


class Build:
    def __init__(self, n1: N1, n2: N2, job=None):
        self.n1, self.n2, self.job = n1, n2, job
        self.T: dict[str, dict] = defaultdict(dict)
        self.stats: dict = {}
        self.step = 0

    def progress(self, stage):
        self.step += 1
        if self.job:
            self.job.progress(done=self.step, stage=stage)

    # ------------------------------------------------------------------ DUR combination
    def combination(self):
        self.progress("load:dur_combination")
        T = self.T
        rows = []                                   # compact tuples
        rule = {}                                   # dur_seq -> info
        rule_pairs = defaultdict(set)               # dur_seq -> {(item, mixture)}
        key_n = Counter()
        for r in self.n1.records("dur_combination"):
            s, it, mi = F(r, "DUR_SEQ"), F(r, "ITEM_SEQ"), F(r, "MIXTURE_ITEM_SEQ")
            i1, i2 = F(r, "INGR_CODE"), F(r, "MIXTURE_INGR_CODE")
            content, remark, notif = F(r, "PROHBT_CONTENT"), F(r, "REMARK"), F(r, "NOTIFICATION_DATE")
            R = rule.setdefault(s, {"ingr": set(), "content": set(), "notif": set(), "type": set(), "names": set(), "n": 0})
            R["ingr"].add((i1, i2)); R["content"].add((content, remark)); R["notif"].add(notif)
            R["type"].add(F(r, "TYPE_NAME")); R["n"] += 1
            for nm in (F(r, "INGR_KOR_NAME"), F(r, "INGR_ENG_NAME"), F(r, "MIXTURE_INGR_KOR_NAME"), F(r, "MIXTURE_INGR_ENG_NAME")):
                if nm:
                    R["names"].add(nm)
            rule_pairs[s].add((it, mi))
            key_n[(s, it, mi)] += 1
            a, b = sorted([it or "", mi or ""])
            rows.append((r["rec_uid"], s, it, mi, i1, i2, F(r, "MIXTURE_DUR_SEQ"), F(r, "INGR_KOR_NAME"), F(r, "INGR_ENG_NAME"),
                         F(r, "MIXTURE_INGR_KOR_NAME"), F(r, "MIXTURE_INGR_ENG_NAME"), F(r, "CHANGE_DATE"),
                         F(r, "MIXTURE_CHANGE_DATE"), F(r, "ITEM_PERMIT_DATE"), F(r, "MIX"), F(r, "MIXTURE_MIX"),
                         a, b, "A→B" if it == a else "B→A", r.get("content_hash")))
        self.progress("build:dur_rule")
        # rules
        for s, R in rule.items():
            single = len(R["content"]) == 1 and len(R["notif"]) == 1 and len(R["ingr"]) == 1
            (content, remark) = next(iter(R["content"])) if len(R["content"]) == 1 else (None, None)
            i1, i2 = sorted(R["ingr"])[0]
            T["dur_rule"][(s,)] = {"rule_id": s, "dur_type": "combination", "type_name": sorted(x for x in R["type"] if x),
                                   "ingr_code": i1, "mixture_ingr_code": i2, "prohbt_content": content, "remark": remark,
                                   "content_hash": h16(content, remark) if single else None,
                                   "notification_date": next(iter(R["notif"])) if len(R["notif"]) == 1 else None,
                                   "single_content": int(single), "n_rows": R["n"], "n_ordered_product_pairs": len(rule_pairs[s]),
                                   "ingr_names": sorted(R["names"])}
            if not single:
                self.stats.setdefault("rules_with_multiple_contents", []).append(s)
        by_ingr = defaultdict(set)
        for s, R in rule.items():
            for ip in R["ingr"]:
                by_ingr[ip].add(s)
        status_count = Counter()
        for s, R in rule.items():
            i1, i2 = sorted(R["ingr"])[0]
            rev = sorted(by_ingr.get((i2, i1), set()), key=intkey)
            mine = {(y, x) for x, y in rule_pairs[s]}
            union = set().union(*(rule_pairs[x] for x in rev)) if rev else set()
            status = "no_reverse" if not rev else "exact" if mine == union else "partial" if mine & union else "disjoint"
            T["dur_rule"][(s,)].update(mirror_status=status, reverse_rule_ids=rev,
                                       pairs_only_here=len(mine - union), pairs_only_in_reverse=len(union - mine))
            status_count[status] += 1
            for x in rev:
                rx = {(y, z) for y, z in rule_pairs[x]}
                T["dur_rule_reverse"][(s, x)] = {
                    "rule_id": s, "reverse_rule_id": x,
                    "same_content": int(R["content"] == rule[x]["content"]), "same_notification_date": int(R["notif"] == rule[x]["notif"]),
                    "pairs_only_here": len(mine - rx), "pairs_only_in_reverse": len(rx - mine),
                    "edge_mirror": "exact" if mine == rx else "partial" if mine & rx else "disjoint"}
            for o in sorted(by_ingr[(i1, i2)] - {s}, key=intkey):
                T["dur_rule_same_ingr_pair"][(s, o)] = {"rule_id": s, "other_rule_id": o, "ingr_code": i1, "mixture_ingr_code": i2}
        self.stats["rule_mirror_status"] = dict(status_count)
        # rows + pair view + ingredient edges
        self.progress("build:dur_product_pair")
        pair = {}
        edge = {}
        for (uid, s, it, mi, i1, i2, mds, ik, ie, mk, me, cd, mcd, ipd, mix, mmix, a, b, d, ch) in rows:
            nvg = h16(s, it, mi) if key_n[(s, it, mi)] > 1 else None
            T["dur_combination_row"][(uid,)] = {
                "rec_uid": uid, "dur_seq": s, "item_seq": it, "mixture_item_seq": mi, "ingr_code": i1, "mixture_ingr_code": i2,
                "mixture_dur_seq": mds, "ingr_kor_name": ik, "ingr_eng_name": ie, "mixture_ingr_kor_name": mk,
                "mixture_ingr_eng_name": me, "change_date": cd, "mixture_change_date": mcd,
                "item_permit_date_not_permit_date": ipd, "mix": mix, "mixture_mix": mmix, "item_a": a, "item_b": b,
                "direction": d, "content_hash": ch, "name_variant_group": nvg}
            P = pair.get((a, b))
            if P is None:
                P = pair[(a, b)] = {"rules": set(), "ingr_pairs": set(), "contents": set(), "remarks": set(), "n": 0, "ab": 0, "ba": 0}
            content, remark = next(iter(rule[s]["content"]))
            P["rules"].add(s); P["ingr_pairs"].add(tuple(sorted([i1 or "", i2 or ""]))); P["contents"].add(content or "")
            P["remarks"].add(remark or ""); P["n"] += 1; P["ab" if d == "A→B" else "ba"] += 1
            lo, hi = sorted([i1 or "", i2 or ""])
            ek = (lo, hi, h16(content, remark))
            E = edge.get(ek)
            if E is None:
                E = edge[ek] = {"rules": set(), "notif": set(), "content": content, "remark": remark, "n": 0}
            E["rules"].add(s); E["notif"].update(x for x in rule[s]["notif"] if x); E["n"] += 1
        self.stats["name_variant_groups"] = sum(1 for v in key_n.values() if v > 1)
        for (a, b), P in pair.items():
            T["dur_product_pair"][(a, b)] = {
                "item_a": a, "item_b": b, "rule_ids": sorted(P["rules"], key=intkey), "n_rules": len(P["rules"]),
                "n_ingr_pair_rules": len(P["ingr_pairs"]), "prohbt_contents": sorted(P["contents"]),
                "remarks": sorted(P["remarks"]), "n_distinct_contents": len(P["contents"]), "n_distinct_remarks": len(P["remarks"]),
                "n_distinct_content_remark": None, "n_rows": P["n"], "n_rows_a_to_b": P["ab"], "n_rows_b_to_a": P["ba"],
                "pair_mirror": "both_directions" if P["ab"] and P["ba"] else "one_direction"}
        # distinct (content, remark) per pair: recompute from rules (each rule has one)
        for (a, b), row in T["dur_product_pair"].items():
            row["n_distinct_content_remark"] = len({next(iter(rule[s]["content"])) for s in row["rule_ids"]})
        for (lo, hi, chs), E in edge.items():
            T["dur_ingredient_edge"][(lo, hi, chs)] = {
                "ingr_min": lo, "ingr_max": hi, "content_hash": chs, "rule_ids": sorted(E["rules"], key=intkey),
                "prohbt_content": E["content"], "remark": E["remark"], "notification_dates": sorted(E["notif"]), "n_rows": E["n"]}
        del rows

    # ------------------------------------------------------------------ other DUR types
    def item_flags(self):
        T = self.T
        hashes = Counter()
        buf = []
        for ds in DUR_SINGLE:
            self.progress(f"load:{ds}")
            for r in self.n1.records(ds):
                hashes[(ds, r.get("content_hash"))] += 1
                buf.append((ds, r))
        for ds, r in buf:
            ch = r.get("content_hash")
            mix = coded(ITEMS(r, "MIX_INGR"))
            T["dur_item_flag"][(r["rec_uid"],)] = {
                "rec_uid": r["rec_uid"], "dur_type": ds, "type_name": F(r, "TYPE_NAME"), "item_seq": F(r, "ITEM_SEQ"),
                "ingr_code": F(r, "INGR_CODE"), "dur_seq": F(r, "DUR_SEQ"), "effect_name": F(r, "EFFECT_NAME"),
                "sers_name": F(r, "SERS_NAME"), "prohbt_content": F(r, "PROHBT_CONTENT"), "remark": F(r, "REMARK"),
                "notification_date": F(r, "NOTIFICATION_DATE"), "mix_type": F(r, "MIX_TYPE") or F(r, "MIX"),
                "mix_ingr": mix, "mix_ingr_code_systems": sorted({m["code_system"] for m in mix if m["code_system"]}),
                "content_hash": ch, "dup_group": ch if hashes[(ds, ch)] > 1 else None}
            if ds == "dur_duplication":
                g = T["dur_duplication_group"].get((F(r, "DUR_SEQ"),))
                if g is None:
                    g = T["dur_duplication_group"][(F(r, "DUR_SEQ"),)] = {
                        "dur_seq": F(r, "DUR_SEQ"), "effect_names": [], "sers_names": [], "prohbt_contents": [],
                        "ingr_codes": [], "n_items": 0, "n_rows": 0, "_items": set()}
                for k, v in (("effect_names", F(r, "EFFECT_NAME")), ("sers_names", F(r, "SERS_NAME")),
                             ("prohbt_contents", F(r, "PROHBT_CONTENT")), ("ingr_codes", F(r, "INGR_CODE"))):
                    if v is not None and v not in g[k]:
                        g[k].append(v)
                g["_items"].add(F(r, "ITEM_SEQ")); g["n_rows"] += 1
        for g in T["dur_duplication_group"].values():
            g["n_items"] = len(g.pop("_items"))
            for k in ("effect_names", "sers_names", "prohbt_contents", "ingr_codes"):
                g[k].sort()
        self.stats["dur_item_flag_mix_code_systems"] = dict(Counter(
            f"{r['dur_type']}:{','.join(r['mix_ingr_code_systems']) or '-'}" for r in T["dur_item_flag"].values()))

    def product_types(self):
        self.progress("load:dur_product")
        T = self.T
        self.barcodes = defaultdict(set)
        names_by_type = defaultdict(set)
        mism = 0
        for r in self.n1.records("dur_product"):
            it = F(r, "ITEM_SEQ")
            codes = [c for c in ITEMS(r, "TYPE_CODE")]
            names = [x.strip() for x in (F(r, "TYPE_NAME") or "").split(",")] if F(r, "TYPE_NAME") else []
            paired = len(codes) == len(names)
            mism += not paired
            for k, c in enumerate(codes):
                nm = names[k] if paired else None
                T["dur_product_type"][(it, c)] = {"item_seq": it, "type_code": c, "type_name": nm, "rec_uid": r["rec_uid"],
                                                  "paired_by_position": int(paired)}
                if nm:
                    names_by_type[c].add(nm)
            for b in ITEMS(r, "BAR_CODE"):
                self.barcodes[b].add(it)
        self.stats["dur_product_type_unpaired_records"] = mism
        detail_type_names = {}
        for row in T["dur_item_flag"].values():
            detail_type_names.setdefault(row["type_name"], row["dur_type"])
        detail_type_names["병용금기"] = "dur_combination"
        n_items = Counter(k[1] for k in T["dur_product_type"])
        for c in sorted(set(n_items) | set(names_by_type)):
            nms = sorted(names_by_type.get(c, []))
            det = sorted({detail_type_names[n] for n in nms if n in detail_type_names})
            T["dur_type"][(c,)] = {"type_code": c, "type_names": nms, "n_products": n_items.get(c, 0), "detail_datasets": det}
        # consistency: per detail dataset matched by type name, items with detail rows vs items listing the type
        cons = {}
        flag_items = defaultdict(set)
        for row in T["dur_item_flag"].values():
            flag_items[row["dur_type"]].add(row["item_seq"])
        combo_items = {row["item_seq"] for row in T["dur_combination_row"].values()} | \
                      {row["mixture_item_seq"] for row in T["dur_combination_row"].values()}
        flag_items["dur_combination"] = combo_items
        for (c,), t in T["dur_type"].items():
            listed = {k[0] for k in T["dur_product_type"] if k[1] == c}
            for det in t["detail_datasets"]:
                cons[f"{c}:{det}"] = {"listed_items": len(listed), "detail_items": len(flag_items[det]),
                                      "listed_without_detail": len(listed - flag_items[det]),
                                      "detail_without_listing": len(flag_items[det] - listed)}
        self.stats["dur_type_consistency"] = cons

    # ------------------------------------------------------------------ recall
    def recalls(self):
        T = self.T
        self.progress("load:barcodes")
        for r in self.n1.records("permit_detail"):
            for b in ITEMS(r, "BAR_CODE"):
                self.barcodes[b].add(F(r, "ITEM_SEQ"))
        for r in self.n1.records("pill_identification"):
            for b in ITEMS(r, "STD_CD"):
                self.barcodes[b].add(F(r, "ITEM_SEQ"))
        self.progress("build:recall")
        detail_index = defaultdict(list)
        events = {}
        cov = {}
        for ds, dom in RECALL_DETAIL.items():
            dates, opens = [], []
            n = 0
            for r in self.n1.records(ds):
                n += 1
                it, date = F(r, "ITEM_SEQ"), F(r, DATE_F[dom])
                mno_items = [x for x in ITEMS(r, "MNFCTUR_NO")]
                reason = F(r, "RTRVL_RESN")
                text = " ".join(str(x) for x in (reason, F(r, "RM")) if x)
                row = {"rec_uid": r["rec_uid"], "domain": dom, "item_seq": it, "entrps": F(r, "ENTRPS"), "bizrno": F(r, "BIZRNO"),
                       "product_name": F(r, "PRDUCT"), "recall_command_date": F(r, "RECALL_COMMAND_DATE"),
                       "rtrvl_cmmnd_dt": F(r, "RTRVL_CMMND_DT"), "event_date_field": DATE_F[dom], "reason": reason,
                       "mnfctur_no_raw": (r["fields"].get("MNFCTUR_NO") or {}).get("raw"), "mnfctur_no_items": mno_items,
                       "mnfctur_dt": F(r, "MNFCTUR_DT"), "open_end_date": F(r, "OPEN_END_DATE"), "usgpd": F(r, "USGPD"),
                       "packng_unit": F(r, "PACKNG_UNIT"), "rm": F(r, "RM"), "std_cd_items": ITEMS(r, "STD_CD"),
                       "reason_mentions_sale_suspension": int(bool(SALE_STOP.search(text))), "content_hash": r.get("content_hash")}
                key = (dom, it, date, tuple(sorted(mno_items)), reason)
                eid = h16(*key)
                row["event_id"] = eid
                T["recall_row"][(r["rec_uid"],)] = row
                E = events.setdefault(eid, {"event_id": eid, "domain": dom, "item_seq": it, "event_date": date,
                                            "event_date_field": DATE_F[dom], "mnfctur_no_items": sorted(mno_items),
                                            "reason": reason, "rec_uids": [], "_hashes": set()})
                E["rec_uids"].append(r["rec_uid"]); E["_hashes"].add(r.get("content_hash"))
                detail_index[self._list_key(dom, r)].append(r["rec_uid"])
                if date:
                    dates.append(date)
                if F(r, "OPEN_END_DATE"):
                    opens.append(F(r, "OPEN_END_DATE"))
                for sc in ITEMS(r, "STD_CD"):
                    m = sorted(self.barcodes.get(sc, set()))
                    T["recall_std_cd_link"][(r["rec_uid"], sc)] = {
                        "rec_uid": r["rec_uid"], "std_cd": sc, "matched_item_seqs": m,
                        "status": "matched" if m else "no_barcode_match", "consistent": None if not m else int(it in m)}
            cov[ds] = {"rows": n, "min_date": min(dates) if dates else None, "max_date": max(dates) if dates else None,
                       "rows_without_date": n - len(dates), "min_open_end_date": min(opens) if opens else None,
                       "max_open_end_date": max(opens) if opens else None}
        for eid, E in events.items():
            hs = E.pop("_hashes")
            E["n_rows"] = len(E["rec_uids"]); E["conflict"] = int(len(hs) > 1)
            T["recall_event"][(eid,)] = E
        for ds, dom in RECALL_LIST.items():
            n = 0
            for r in self.n1.records(ds):
                n += 1
                cands = detail_index.get(self._list_key(dom, r), [])
                T["recall_list_match"][(r["rec_uid"],)] = {
                    "rec_uid": r["rec_uid"], "domain": dom, "item_seq": F(r, "ITEM_SEQ"), "enfrc_yn": F(r, "ENFRC_YN"),
                    "status": "matched" if len(cands) == 1 else "ambiguous" if cands else "unmatched",
                    "detail_rec_uid": cands[0] if len(cands) == 1 else None, "candidate_rec_uids": sorted(cands)}
            cov[ds] = {"rows": n}
        notes = {"recall_drug_list": "API totalCount = 1,000 = rows collected. P0-c: most likely every recall inside the "
                                     "3-year public window; a hard cap is not fully excluded (unresolved).",
                 "recall_drug_detail": "OPEN_END_DATE ≈ command date + 3 years: recalls older than the public window are not "
                                       "provided by this API. Absence of a recall record does not mean no recall.",
                 "recall_etc_list": "quasi-drug recalls; list rows have no ITEM_SEQ",
                 "recall_etc_detail": "quasi-drug recalls; some rows without a command date"}
        for ds, c in cov.items():
            T["recall_coverage"][(ds,)] = {"dataset": ds, **{k: c.get(k) for k in ("rows", "min_date", "max_date", "rows_without_date",
                                           "min_open_end_date", "max_open_end_date")}, "note": notes[ds]}

    @staticmethod
    def _list_key(dom, r):
        # quasi-drug (etc) list rows carry no ITEM_SEQ / STD_CD, so those fields are not part of its key
        if dom == "etc":
            return (dom, F(r, DATE_F[dom]), F(r, "RTRVL_RESN"), F(r, "BIZRNO"), F(r, "PRDUCT"))
        return (dom, F(r, "ITEM_SEQ"), F(r, DATE_F[dom]), F(r, "RTRVL_RESN"), F(r, "BIZRNO"), F(r, "PRDUCT"),
                tuple(sorted(ITEMS(r, "STD_CD"))))

    # ------------------------------------------------------------------ status observations (separate kinds)
    def statuses(self, snapshot_id: str):
        self.progress("build:status_observation")
        T = self.T
        for it, cat, cn, cd, src, uids in self.n2.q("product", "item_seq, product_category, cancel_name, cancel_date, canonical_source, canonical_rec_uids"):
            if cat != "in_permit":
                continue
            ref = json.loads(uids)[0] if uids else None
            T["status_observation"][("product", it, "permit", ref)] = {
                "subject_type": "product", "subject_id": it, "kind": "permit", "value": cn, "value_date": cd,
                "source": f"{src}.CANCEL_NAME", "source_ref": ref, "as_of": snapshot_id}
        for code, source, pay, uid in self.n2.q("claim_code", "mds_cd, source, pay_tp_nm, rec_uid", "WHERE in_hira='1'"):
            T["status_observation"][("claim_code", code, "reimbursement", uid)] = {
                "subject_type": "claim_code", "subject_id": code, "kind": "reimbursement", "value": pay, "value_date": None,
                "source": f"{source}.payTpNm", "source_ref": uid, "as_of": snapshot_id}
        for (eid,), E in T["recall_event"].items():
            T["status_observation"][("product", E["item_seq"] or "", "recall_event", eid)] = {
                "subject_type": "product", "subject_id": E["item_seq"], "kind": "recall_event", "value": "recall_event",
                "value_date": E["event_date"], "source": f"recall_{E['domain']}_detail", "source_ref": eid, "as_of": snapshot_id}

    def references(self):
        """Every item / ingredient code used here must exist in N-2 (official tables)."""
        prod = {r[0] for r in self.n2.q("product", "item_seq")}
        ingr = {r[0] for r in self.n2.q("dur_ingredient", "ingr_code")}
        mat = {r[0] for r in self.n2.q("material", "mtral_code")}
        miss = Counter()
        T = self.T
        for r in T["dur_combination_row"].values():
            miss["combination_item"] += (r["item_seq"] not in prod) + (r["mixture_item_seq"] not in prod)
            miss["combination_ingr"] += (r["ingr_code"] not in ingr) + (r["mixture_ingr_code"] not in ingr)
        for r in T["dur_item_flag"].values():
            miss["flag_item"] += r["item_seq"] not in prod
            miss["flag_ingr"] += bool(r["ingr_code"]) and r["ingr_code"] not in ingr
            for m in r["mix_ingr"]:
                if m["code_system"] == "D":
                    miss["flag_mix_D"] += m["code"] not in ingr
                elif m["code_system"] == "M":
                    miss["flag_mix_M"] += m["code"] not in mat
        for r in T["dur_product_type"].values():
            miss["product_type_item"] += r["item_seq"] not in prod
        for r in T["recall_row"].values():
            miss["recall_item_missing_in_n2_product"] += bool(r["item_seq"]) and r["item_seq"] not in prod
        self.stats["references_missing_in_n2"] = dict(miss)
        return miss


SCHEMA = {
    "dur_combination_row": (["rec_uid", "dur_seq", "item_seq", "mixture_item_seq", "ingr_code", "mixture_ingr_code", "mixture_dur_seq",
                             "ingr_kor_name", "ingr_eng_name", "mixture_ingr_kor_name", "mixture_ingr_eng_name", "change_date",
                             "mixture_change_date", "item_permit_date_not_permit_date", "mix", "mixture_mix", "item_a", "item_b",
                             "direction", "content_hash", "name_variant_group"], ["rec_uid"], [("dur_seq", "dur_rule")]),
    "dur_rule": (["rule_id", "dur_type", "type_name", "ingr_code", "mixture_ingr_code", "prohbt_content", "remark", "content_hash",
                  "notification_date", "single_content", "n_rows", "n_ordered_product_pairs", "ingr_names", "mirror_status",
                  "reverse_rule_ids", "pairs_only_here", "pairs_only_in_reverse"], ["rule_id"], []),
    "dur_rule_reverse": (["rule_id", "reverse_rule_id", "same_content", "same_notification_date", "pairs_only_here",
                          "pairs_only_in_reverse", "edge_mirror"], ["rule_id", "reverse_rule_id"],
                         [("rule_id", "dur_rule"), ("reverse_rule_id", "dur_rule")]),
    "dur_rule_same_ingr_pair": (["rule_id", "other_rule_id", "ingr_code", "mixture_ingr_code"], ["rule_id", "other_rule_id"],
                                [("rule_id", "dur_rule"), ("other_rule_id", "dur_rule")]),
    "dur_ingredient_edge": (["ingr_min", "ingr_max", "content_hash", "rule_ids", "prohbt_content", "remark", "notification_dates",
                             "n_rows"], ["ingr_min", "ingr_max", "content_hash"], []),
    "dur_product_pair": (["item_a", "item_b", "rule_ids", "n_rules", "n_ingr_pair_rules", "prohbt_contents", "remarks",
                          "n_distinct_contents", "n_distinct_remarks", "n_distinct_content_remark", "n_rows", "n_rows_a_to_b",
                          "n_rows_b_to_a", "pair_mirror"], ["item_a", "item_b"], []),
    "dur_item_flag": (["rec_uid", "dur_type", "type_name", "item_seq", "ingr_code", "dur_seq", "effect_name", "sers_name",
                       "prohbt_content", "remark", "notification_date", "mix_type", "mix_ingr", "mix_ingr_code_systems",
                       "content_hash", "dup_group"], ["rec_uid"], []),
    "dur_duplication_group": (["dur_seq", "effect_names", "sers_names", "prohbt_contents", "ingr_codes", "n_items", "n_rows"],
                              ["dur_seq"], []),
    "dur_product_type": (["item_seq", "type_code", "type_name", "rec_uid", "paired_by_position"], ["item_seq", "type_code"],
                         [("type_code", "dur_type")]),
    "dur_type": (["type_code", "type_names", "n_products", "detail_datasets"], ["type_code"], []),
    "recall_row": (["rec_uid", "domain", "item_seq", "entrps", "bizrno", "product_name", "recall_command_date", "rtrvl_cmmnd_dt",
                    "event_date_field", "reason", "mnfctur_no_raw", "mnfctur_no_items", "mnfctur_dt", "open_end_date", "usgpd",
                    "packng_unit", "rm", "std_cd_items", "reason_mentions_sale_suspension", "content_hash", "event_id"],
                   ["rec_uid"], [("event_id", "recall_event")]),
    "recall_event": (["event_id", "domain", "item_seq", "event_date", "event_date_field", "mnfctur_no_items", "reason", "n_rows",
                      "conflict", "rec_uids"], ["event_id"], []),
    "recall_list_match": (["rec_uid", "domain", "item_seq", "enfrc_yn", "status", "detail_rec_uid", "candidate_rec_uids"], ["rec_uid"],
                          [("detail_rec_uid", "recall_row")]),
    "recall_std_cd_link": (["rec_uid", "std_cd", "matched_item_seqs", "status", "consistent"], ["rec_uid", "std_cd"],
                           [("rec_uid", "recall_row")]),
    "status_observation": (["subject_type", "subject_id", "kind", "value", "value_date", "source", "source_ref", "as_of"],
                           ["subject_type", "subject_id", "kind", "source_ref"], []),
    "recall_coverage": (["dataset", "rows", "min_date", "max_date", "rows_without_date", "min_open_end_date", "max_open_end_date",
                         "note"], ["dataset"], []),
    "build_meta": (["key", "value"], ["key"], []),
}


def sortkey(row, pk):
    return tuple(intkey(row.get(k)) if k in ("rule_id", "reverse_rule_id", "other_rule_id", "dur_seq") else
                 ("" if row.get(k) is None else str(row[k])) for k in pk)


def write_outputs(T, out, meta):
    os.makedirs(os.path.join(out, "tables"), exist_ok=True); os.makedirs(os.path.join(out, "reports"), exist_ok=True)
    T["build_meta"] = {(k,): {"key": k, "value": v if isinstance(v, str) else canon(v)} for k, v in meta.items()}
    dbp = os.path.join(out, "n3.sqlite")
    if os.path.exists(dbp):
        os.remove(dbp)
    db = sqlite3.connect(dbp)
    db.execute("PRAGMA journal_mode=OFF"); db.execute("PRAGMA synchronous=OFF")
    digests, counts = {}, {}
    for t, (cols, pk, fks) in SCHEMA.items():
        fk_sql = "".join(f", FOREIGN KEY({c}) REFERENCES {rt}({SCHEMA[rt][1][0]})" for c, rt in fks)
        db.execute(f"CREATE TABLE {t} ({', '.join(c + ' TEXT' for c in cols)}, PRIMARY KEY({', '.join(pk)}){fk_sql})")
        rows = sorted(T.get(t, {}).values(), key=lambda r: sortkey(r, pk))
        h = hashlib.sha256()
        with gzip.GzipFile(os.path.join(out, "tables", f"{t}.jsonl.gz"), "wb", mtime=0) as gz:
            for r in rows:
                line = (canon({c: r.get(c) for c in cols}) + "\n").encode()
                gz.write(line); h.update(line)
        db.executemany(f"INSERT INTO {t} VALUES ({', '.join('?' for _ in cols)})",
                       ([None if r.get(c) is None else (canon(r[c]) if isinstance(r[c], (list, dict)) else str(r[c])) for c in cols]
                        for r in rows))
        digests[t], counts[t] = h.hexdigest(), len(rows)
    for t, (cols, pk, fks) in SCHEMA.items():
        for c, _ in fks:
            db.execute(f"CREATE INDEX idx_{t}_{c} ON {t}({c})")
    for t, c in (("dur_combination_row", "item_a"), ("dur_combination_row", "item_seq"), ("dur_item_flag", "item_seq"),
                 ("recall_row", "item_seq"), ("status_observation", "subject_id")):
        db.execute(f"CREATE INDEX idx_{t}_{c}_q ON {t}({c})")
    db.commit()
    db.execute("PRAGMA foreign_keys=ON")
    fk = db.execute("PRAGMA foreign_key_check").fetchall()
    integ = db.execute("PRAGMA integrity_check").fetchone()[0]
    db.execute("VACUUM"); db.close()
    return {"row_counts": counts, "table_digests": digests, "foreign_key_violations": len(fk),
            "foreign_key_examples": [list(x) for x in fk[:20]], "integrity_check": integ}


def summary(b: Build) -> dict:
    T = b.T
    pairs = T["dur_product_pair"].values()
    return {
        "rules": len(T["dur_rule"]), "rule_mirror_status": b.stats.get("rule_mirror_status"),
        "rules_with_multiple_contents": b.stats.get("rules_with_multiple_contents", []),
        "rules_without_reverse": sum(1 for r in T["dur_rule"].values() if not r["reverse_rule_ids"]),
        "rules_with_same_ingr_pair_rule": len({k[0] for k in T["dur_rule_same_ingr_pair"]}),
        "product_pairs": len(T["dur_product_pair"]), "pairs_rows_sum": sum(p["n_rows"] for p in pairs),
        "pairs_by_n_rules": dict(Counter(p["n_rules"] for p in pairs)),
        "pairs_with_multiple_ingr_pair_rules": sum(1 for p in pairs if p["n_ingr_pair_rules"] > 1),
        "pairs_with_2_contents": sum(1 for p in pairs if p["n_distinct_contents"] > 1),
        "pairs_with_2_remarks": sum(1 for p in pairs if p["n_distinct_remarks"] > 1),
        "pairs_with_2_content_remark": sum(1 for p in pairs if p["n_distinct_content_remark"] > 1),
        "pair_mirror": dict(Counter(p["pair_mirror"] for p in pairs)),
        "ingredient_edges": len(T["dur_ingredient_edge"]),
        "ingredient_pairs_unordered": len({(k[0], k[1]) for k in T["dur_ingredient_edge"]}),
        "name_variant_groups": b.stats.get("name_variant_groups"),
        "dur_item_flag_by_type": dict(Counter(r["dur_type"] for r in T["dur_item_flag"].values())),
        "dur_item_flag_mix_code_systems": b.stats.get("dur_item_flag_mix_code_systems"),
        "dur_duplication_groups": len(T["dur_duplication_group"]),
        "dur_types": {c: t["type_names"] for (c,), t in sorted(T["dur_type"].items())},
        "dur_type_detail_datasets": {c: t["detail_datasets"] for (c,), t in sorted(T["dur_type"].items())},
        "dur_type_consistency": b.stats.get("dur_type_consistency"),
        "dur_product_type_unpaired_records": b.stats.get("dur_product_type_unpaired_records"),
        "recall_rows_by_domain": dict(Counter(r["domain"] for r in T["recall_row"].values())),
        "recall_events_by_domain": dict(Counter(e["domain"] for e in T["recall_event"].values())),
        "recall_events_with_conflict": sum(e["conflict"] for e in T["recall_event"].values()),
        "items_with_multiple_recall_events": sum(1 for v in Counter((e["domain"], e["item_seq"]) for e in T["recall_event"].values()).values() if v > 1),
        "recall_list_match": dict(Counter(f"{r['domain']}:{r['status']}" for r in T["recall_list_match"].values())),
        "recall_std_cd_link": dict(Counter(f"{r['status']}:{r['consistent']}" for r in T["recall_std_cd_link"].values())),
        "recall_reason_mentions_sale_suspension": sum(r["reason_mentions_sale_suspension"] for r in T["recall_row"].values()),
        "status_observation_by_kind": dict(Counter(r["kind"] for r in T["status_observation"].values())),
        "status_values": {k: dict(Counter(r["value"] for r in T["status_observation"].values() if r["kind"] == k))
                          for k in ("permit", "reimbursement")},
        "references_missing_in_n2": b.stats.get("references_missing_in_n2"),
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n1", required=True); ap.add_argument("--n2-db", required=True); ap.add_argument("--out", required=True)
    ap.add_argument("--job-id", required=True); ap.add_argument("--max-parts", type=int); ap.add_argument("--code-sha", default="unknown")
    a = ap.parse_args(argv)
    t0 = time.time()
    job = kda_state.Job(a.job_id, kind="n3-dur", run_id=a.job_id, heartbeat_s=60) if kda_state else None
    if job:
        job.start(total=16, unit="steps", summary=f"N-3 DUR + recall models {N3_VERSION}")
    try:
        n1, n2 = N1(os.path.expanduser(a.n1), a.max_parts), N2(os.path.expanduser(a.n2_db))
        b = Build(n1, n2, job)
        b.combination(); b.item_flags(); b.product_types(); b.recalls()
        snap = "k-drug-atlas-raw-20261127-v2"
        b.statuses(snap)
        miss = b.references()
        meta = {"n3_version": N3_VERSION, "input_n1_run": os.path.basename(os.path.normpath(a.n1)),
                "input_n2_run": os.path.basename(os.path.dirname(os.path.dirname(os.path.abspath(a.n2_db)))),
                "code_git_sha": a.code_sha, "partial": bool(a.max_parts), "snapshot_id": snap,
                "input_records": dict(sorted(n1.counts.items()))}
        b.progress("export")
        res = write_outputs(b.T, a.out, meta)
        sm = summary(b)
        R = os.path.join(a.out, "reports")
        rep = {"schema": "kda-n3-report/v1", "n3_version": N3_VERSION, "job_id": a.job_id, **meta, **res, "summary": sm}
        for name, obj in (("n3_report", rep), ("n3_summary", sm),
                          ("inputs_opened", {"n1_files": sorted(set(n1.opened)), "n1_n": len(set(n1.opened)),
                                             "n2_tables_read": sorted(n2.tables_read),
                                             "forbidden_paths_opened": [p for p in n1.opened if FORBIDDEN.search(p)]})):
            with open(os.path.join(R, f"{name}.json"), "w", encoding="utf-8") as fh:
                json.dump(obj, fh, ensure_ascii=False, indent=1, sort_keys=True)
        ru = resource.getrusage(resource.RUSAGE_SELF)
        with open(os.path.join(R, "resources.json"), "w") as fh:
            json.dump({"job_id": a.job_id, "elapsed_s": round(time.time() - t0, 1), "peak_rss_mb": ru.ru_maxrss // 1024,
                       "cpu_user_s": round(ru.ru_utime, 1), "cpu_sys_s": round(ru.ru_stime, 1)}, fh, indent=1, sort_keys=True)
        lines = []
        for root, _, files in os.walk(a.out):
            for f in files:
                rel = os.path.relpath(os.path.join(root, f), a.out)
                if rel in ("OUTPUT_MANIFEST.sha256", "reports/resources.json", "reports/n3_report.json"):
                    continue
                with open(os.path.join(root, f), "rb") as fh:
                    lines.append(f"{hashlib.sha256(fh.read()).hexdigest()}  {rel}")
        with open(os.path.join(a.out, "OUTPUT_MANIFEST.sha256"), "w") as fh:
            fh.write("\n".join(sorted(lines, key=lambda l: l[66:])) + "\n")
        hard = {k: v for k, v in miss.items() if k in HARD_REFERENCES}   # MIX_INGR codes are reported only (N-2 did not index them)
        ok = res["foreign_key_violations"] == 0 and res["integrity_check"] == "ok" and (a.max_parts or not any(hard.values()))
        msg = f"N-3 done: {sm['rules']} rules, {sm['product_pairs']} pairs, {sum(res['row_counts'].values())} rows, {round(time.time() - t0)}s"
        if job:
            (job.finish(result={"tables": len(res["row_counts"]), "ok": bool(ok)}, summary=msg) if ok
             else job.fail(exc_type="CheckFailed", code="n3_checks"))
        print(msg + ("" if ok else " (checks FAILED)"))
        return 0 if ok else 2
    except Exception as e:  # noqa: BLE001
        if job:
            job.fail(exc_type=type(e).__name__, code="exception")
        raise


if __name__ == "__main__":
    sys.exit(main())

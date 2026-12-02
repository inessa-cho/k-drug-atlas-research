#!/usr/bin/env python3
"""N-2: entity, code and link tables for K-Drug Atlas (er-v1.0). Stdlib only.

  python3 -I build_er.py --input <N-1 rsm run dir> --out <dir> --job-id <id> [--max-parts N]

Input : an N-1 (kda-norm/v1) rsm run directory, read-only: shard-*/<dataset>/part-*.jsonl.gz, records in
        part order. Multi-valued fields are read from fields[<field>].items (the real N-1 format).
Output: <out>/er.sqlite                      all tables, PK/FK/indexes (convenience copy)
        <out>/tables/<table>.jsonl.gz        canonical copy: one JSON object per row, sorted by primary key
        <out>/reports/*.json                 n2_report, link_report, variants_summary, inputs_opened
        <out>/OUTPUT_MANIFEST.sha256         every output file except reports/resources.json
Policy (docs/data-audit/2026-11-27/N2_PLAN.md):
  • links only by exact string equality of official codes (N-1 `value`); no padding, truncation, conversion,
    fuzzy or name matching. Every link row names its basis and its source rec_uids.
  • nothing is dropped: every input record is attached to an entity/link row or listed in `unlinked`.
  • conflicting values are never resolved by choice: the attribute is left empty and all values are listed.
  • unofficial candidate links (D2 dm_cooccurrence, D3 class_crosswalk_candidate) live in their own tables
    with official=0, status=unofficial_candidate, basis and method; they are not used for any entity merge.
  • the HIRA ATC reference CSV (restricted licence) is never opened (path guard).
Determinism: sorted rows, sort_keys JSON, gzip mtime=0, no clocks in tables (times only in resources.json).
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
import unicodedata
from collections import Counter, defaultdict

sys.path.insert(0, os.path.expanduser("~/.local/lib/kda"))
try:
    import kda_state  # noqa: E402
except ImportError:  # unit tests on a machine without kda installed
    kda_state = None

ER_VERSION = "er-v1.0"
FORBIDDEN = re.compile(r"hira[-_]atc|atc[-_]mapping|reference-hira-atc", re.I)
SOURCE_PRIORITY = ["permit_detail", "permit_list", "ingredient_detail", "pill_identification", "recall_drug_detail",
                   "recall_etc_detail", "easy_drug", "dur_product"]
CATEGORY = [("permit_list", "in_permit"), ("ingredient_detail", "ingredient_detail_only"),
            ("pill_identification", "pill_only"), ("recall_drug_detail", "recall_only"), ("recall_etc_detail", "recall_only")]
DUR_SINGLE = ["dur_age", "dur_dose", "dur_duplication", "dur_duration", "dur_elderly", "dur_extended_release", "dur_pregnancy"]
USED = (["permit_list", "permit_detail", "ingredient_detail", "pill_identification", "easy_drug", "dur_product"] + DUR_SINGLE
        + ["dur_combination", "hira_drug_price", "hira_herbal_drug_price", "hira_ingredient_classification",
           "hira_ingredient_classification_alpha", "recall_drug_detail", "recall_etc_detail"])
ITEM_FIELD = {"easy_drug": "itemSeq"}
NAME_F = {"permit_detail": "ITEM_NAME", "permit_list": "ITEM_NAME", "ingredient_detail": "PRDUCT", "pill_identification": "ITEM_NAME",
          "recall_drug_detail": "PRDUCT", "recall_etc_detail": "PRDUCT", "easy_drug": "itemName", "dur_product": "ITEM_NAME"}
ENTP_F = {"permit_detail": "ENTP_NAME", "permit_list": "ENTP_NAME", "ingredient_detail": "ENTRPS", "pill_identification": "ENTP_NAME",
          "recall_drug_detail": "ENTRPS", "recall_etc_detail": "ENTRPS", "easy_drug": "entpName", "dur_product": "ENTP_NAME"}
BIZ_F = {d: ("bizrno" if d == "easy_drug" else "BIZRNO") for d in SOURCE_PRIORITY}
# product attributes taken from the canonical source only (dataset -> field)
ATTRS = {
    "item_name": NAME_F, "entp_name": ENTP_F, "bizrno": BIZ_F,
    "item_eng_name": {"permit_detail": "ITEM_ENG_NAME", "permit_list": "ITEM_ENG_NAME", "pill_identification": "ITEM_ENG_NAME"},
    "entp_no": {"permit_detail": "ENTP_NO", "permit_list": "ENTP_NO", "ingredient_detail": "ENTRPS_PRMISN_NO"},
    "permit_date": {"permit_detail": "ITEM_PERMIT_DATE", "permit_list": "ITEM_PERMIT_DATE", "pill_identification": "ITEM_PERMIT_DATE",
                    "dur_product": "ITEM_PERMIT_DATE"},
    "permit_kind": {"permit_detail": "PERMIT_KIND_NAME", "permit_list": "PERMIT_KIND_CODE"},
    "cancel_name": {"permit_detail": "CANCEL_NAME", "permit_list": "CANCEL_NAME", "dur_product": "CANCEL_NAME"},
    "cancel_date": {"permit_detail": "CANCEL_DATE", "permit_list": "CANCEL_DATE", "dur_product": "CANCEL_DATE"},
    "etc_otc": {"permit_detail": "ETC_OTC_CODE", "permit_list": "SPCLTY_PBLC", "pill_identification": "ETC_OTC_NAME",
                "dur_product": "ETC_OTC_CODE"},
    "narcotic_kind": {"permit_detail": "NARCOTIC_KIND_CODE"}, "rare_drug": {"permit_detail": "RARE_DRUG_YN"},
    "newdrug_class": {"permit_detail": "NEWDRUG_CLASS_NAME"}, "reexam_target": {"permit_detail": "REEXAM_TARGET"},
}
VARIANT_ATTRS = ("item_name", "entp_name", "bizrno", "permit_date", "cancel_name")
EDI_SOURCES = [("permit_detail", "EDI_CODE"), ("permit_list", "EDI_CODE"), ("dur_product", "EDI_CODE"),
               ("pill_identification", "EDI_CODE")]
ATC_LEVEL = {1: "1", 3: "2", 4: "3", 5: "4", 7: "5"}


def canon(o) -> str:
    return json.dumps(o, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def name_key(s: str | None) -> str | None:
    return None if s is None else re.sub(r"\s+", "", unicodedata.normalize("NFKC", s))


class Inputs:
    def __init__(self, root: str, max_parts: int | None = None):
        if FORBIDDEN.search(root):
            raise SystemExit("refusing input path that looks like the restricted ATC reference")
        self.root, self.max_parts, self.opened, self.counts = root, max_parts, [], Counter()

    def parts(self, ds: str) -> list[str]:
        ps = sorted(glob.glob(os.path.join(self.root, "shard-*", ds, "part-*.jsonl.gz")))
        return ps[: self.max_parts] if self.max_parts else ps

    def records(self, ds: str):
        for p in self.parts(ds):
            if FORBIDDEN.search(p):
                raise SystemExit(f"refusing restricted path {p}")
            self.opened.append(os.path.relpath(p, self.root))
            with gzip.open(p, "rt", encoding="utf-8") as fh:
                for line in fh:
                    if line.strip():
                        self.counts[ds] += 1
                        yield json.loads(line)


def val(r: dict, f: str):
    x = r["fields"].get(f)
    return None if x is None else x.get("value")


def items(r: dict, f: str) -> list:
    x = r["fields"].get(f)
    return [] if not x else (x.get("items") or [])


class Build:
    def __init__(self, inp: Inputs, job=None):
        self.inp, self.job = inp, job
        self.T: dict[str, dict] = defaultdict(dict)       # table -> pk tuple -> row
        self.attached: dict[str, set] = defaultdict(set)  # dataset -> rec_uids referenced by output rows
        self.agg_counts: Counter = Counter()             # dataset -> records represented by aggregated rows
        self.stats: dict = {}

    # ---------------------------------------------------------------- helpers
    def add(self, table: str, pk: tuple, row: dict, merge_list: str | None = "rec_uids", uid: str | None = None):
        cur = self.T[table].get(pk)
        if cur is None:
            row = dict(row)
            if merge_list and uid:
                row[merge_list] = [uid]
            self.T[table][pk] = row
            return row
        if merge_list and uid and uid not in cur[merge_list]:
            cur[merge_list].append(uid)
        return cur

    def progress(self, i: int, stage: str):
        if self.job:
            self.job.progress(done=i, stage=stage)

    # ---------------------------------------------------------------- load
    def run(self):
        prod_src: dict[str, dict[str, list]] = defaultdict(lambda: defaultdict(list))   # item -> ds -> [record core]
        step = 0
        for ds in USED:
            step += 1
            self.progress(step, f"load:{ds}")
            getattr(self, f"_load_{'dur_single' if ds in DUR_SINGLE else ds}", self._load_generic)(ds, prod_src)
        self.progress(step + 1, "build:product")
        self._build_products(prod_src)
        self.progress(step + 2, "build:links")
        self._finish_codes()

    def _product_core(self, ds: str, r: dict) -> dict:
        core = {"rec_uid": r["rec_uid"], "dup": r.get("dup_group") or r.get("content_hash")}
        for attr, m in ATTRS.items():
            if ds in m:
                core[attr] = val(r, m[ds])
        return core

    def _note_item(self, ds: str, r: dict, prod_src):
        it = val(r, ITEM_FIELD.get(ds, "ITEM_SEQ"))
        if not it:
            self.add("unlinked", ("record_without_item_seq", r["rec_uid"]), {"kind": "record_without_item_seq",
                     "code": r["rec_uid"], "dataset": ds, "reason": "ITEM_SEQ empty", "n_rows": 1}, None)
            self.attached[ds].add(r["rec_uid"])
            return None
        prod_src[it][ds].append(self._product_core(ds, r))
        self.add("product_source", (it, ds, r["rec_uid"]), {"item_seq": it, "dataset": ds, "rec_uid": r["rec_uid"],
                 "content_hash": r.get("content_hash")}, None)
        self.attached[ds].add(r["rec_uid"])
        return it

    def _edi(self, ds: str, f: str, r: dict, it: str | None):
        for code in items(r, f):
            if not it:
                continue
            self.add("product_claim_code", (it, code, f"{ds}.{f}"), {"item_seq": it, "mds_cd": code, "basis": f"{ds}.{f}"},
                     uid=r["rec_uid"])
            self.edi_refs[code].add(ds)

    def _materials(self, ds: str, r: dict, it: str | None, field: str, role: str):
        for k, x in enumerate(items(r, field)):
            if not isinstance(x, dict):
                continue
            code = x.get("code")
            if not code:
                self.stats.setdefault("uncoded_ingredient_labels", Counter())[f"{ds}.{field}"] += 1
                continue
            if not code.startswith("M"):
                self.stats.setdefault("non_m_codes_in_ingredient_lists", Counter())[f"{ds}.{field}:{code[0]}"] += 1
                continue
            self.mref[code][f"{ds}.{field}"] += 1
            self.mlabels[code].add(x.get("label") or "")
            if it:
                row = self.add("product_material", (it, code, role, f"{ds}.{field}"),
                               {"item_seq": it, "mtral_code": code, "role": role, "basis": f"{ds}.{field}", "ord": k + 1,
                                "label_raw": x.get("label")}, uid=r["rec_uid"])
                row["ord"] = min(row["ord"], k + 1)

    def _class(self, system: str, code: str | None, label: str | None, it: str | None, ds: str, uid: str):
        if not code:
            return
        c = self.add("drug_class", (system, code), {"system": system, "code": code, "labels": []}, None)
        if label and label not in c["labels"]:
            c["labels"].append(label)
        if it:
            self.add("product_class", (it, system, code, ds), {"item_seq": it, "system": system, "code": code, "dataset": ds},
                     uid=uid)

    # one loader per dataset ----------------------------------------------------
    def _load_permit_detail(self, ds, prod_src):
        for r in self.inp.records(ds):
            it = self._note_item(ds, r, prod_src)
            self._edi(ds, "EDI_CODE", r, it)
            self._materials(ds, r, it, "MAIN_ITEM_INGR", "main")
            self._materials(ds, r, it, "INGR_NAME", "listed")
            atc = val(r, "ATC_CODE")
            if atc and it:
                f = r["fields"]["ATC_CODE"]
                a = self.add("atc_code", (atc,), {"code": atc, "level": ATC_LEVEL.get(len(atc), "nonstandard"),
                             "status": f.get("status"), "suspected_typo": f.get("suspected_typo")}, None)
                a["n_products"] = a.get("n_products", 0) + 1
                self.add("product_atc", (it, atc), {"item_seq": it, "atc_code": atc}, uid=r["rec_uid"])
            rx = r["fields"].get("REEXAM_DATE") or {}
            if it:
                self.reexam[it] = {"raw": rx.get("raw"), "value": rx.get("value"), "status": rx.get("status"),
                                   "format": rx.get("format")}

    def _load_permit_list(self, ds, prod_src):
        for r in self.inp.records(ds):
            it = self._note_item(ds, r, prod_src)
            self._edi(ds, "EDI_CODE", r, it)
            pt = val(r, "PRDUCT_TYPE")
            if isinstance(pt, dict):
                self._class("mfds_class5", pt.get("code"), pt.get("label"), it, ds, r["rec_uid"])

    def _load_ingredient_detail(self, ds, prod_src):
        for r in self.inp.records(ds):
            it = self._note_item(ds, r, prod_src)
            code = val(r, "MTRAL_CODE")
            row = {"rec_uid": r["rec_uid"], "item_seq": it, "mtral_code": code, "mtral_nm": val(r, "MTRAL_NM"),
                   "qnt": val(r, "QNT"), "unit": val(r, "INGD_UNIT_CD"), "tamt_seq": val(r, "TAMT_SEQ"),
                   "mtral_sn": val(r, "MTRAL_SN"), "main_ingr_eng": val(r, "MAIN_INGR_ENG"),
                   "dup_group": r.get("dup_group")}
            self.T["ingredient_row"][(r["rec_uid"],)] = row
            if code:
                self.mdef[code].add(r["rec_uid"])
                if val(r, "MTRAL_NM"):
                    self.mlabels[code].add(val(r, "MTRAL_NM"))
                if it:
                    self.add("product_material", (it, code, "ingredient_detail", "ingredient_detail.MTRAL_CODE"),
                             {"item_seq": it, "mtral_code": code, "role": "ingredient_detail",
                              "basis": "ingredient_detail.MTRAL_CODE", "ord": None, "label_raw": val(r, "MTRAL_NM")},
                             uid=r["rec_uid"])

    def _load_pill_identification(self, ds, prod_src):
        for r in self.inp.records(ds):
            it = self._note_item(ds, r, prod_src)
            self._edi(ds, "EDI_CODE", r, it)
            c = val(r, "CLASS_NO")
            self._class("mfds_class5" if isinstance(c, str) and re.fullmatch(r"\d{5}", c) else "mfds_class_other",
                        c if isinstance(c, str) else (c or {}).get("code"), val(r, "CLASS_NAME"), it, ds, r["rec_uid"])

    def _load_easy_drug(self, ds, prod_src):
        for r in self.inp.records(ds):
            self._note_item(ds, r, prod_src)

    def _load_dur_product(self, ds, prod_src):
        for r in self.inp.records(ds):
            it = self._note_item(ds, r, prod_src)
            self._edi(ds, "EDI_CODE", r, it)
            c = val(r, "CLASS_NO")
            if isinstance(c, dict):
                self._class("mfds_class3", c.get("code"), c.get("label"), it, ds, r["rec_uid"])

    def _dur_common(self, ds, r, side=""):
        it = val(r, f"{side}ITEM_SEQ")
        ing = val(r, f"{side}INGR_CODE")
        if ing:
            d = self.add("dur_ingredient", (ing,), {"ingr_code": ing, "names": [], "datasets": []}, None)
            for nm in (val(r, f"{side}INGR_KOR_NAME"), val(r, f"{side}INGR_ENG_NAME")) + tuple(
                    (x.get("label") if isinstance(x, dict) else None) for x in (items(r, "INGR_NAME") if not side else [])):
                if nm and nm not in d["names"]:
                    d["names"].append(nm)
            if ds not in d["datasets"]:
                d["datasets"].append(ds)
            if it:
                key = (it, ing, ds if not side else f"{ds}:mixture")
                pr = self.T["product_dur_ingredient"].get(key)
                if pr is None:
                    self.T["product_dur_ingredient"][key] = {"item_seq": it, "ingr_code": ing, "dataset": key[2],
                                                             "n_records": 1, "first_rec_uid": r["rec_uid"]}
                else:
                    pr["n_records"] += 1
        self._class("mfds_class5", val(r, f"{side}CLASS_CODE"), val(r, f"{side}CLASS_NAME"), it, ds, r["rec_uid"])
        if not side:
            self.p1_dur_class5.add(val(r, "CLASS_CODE") or "")
        # D2 (P1 definition): single-ingredient DUR record that carries both codes
        mix = val(r, f"{side}MIX") if ds == "dur_combination" else (val(r, "MIX") or val(r, "MIX_TYPE"))
        if not side and ing and mix == "단일":
            for mc in {x.get("code") for x in items(r, "MAIN_INGR") if isinstance(x, dict) and x.get("code")}:
                row = self.add("dm_cooccurrence", (ing, mc), {"ingr_code": ing, "mtral_code": mc, "official": 0,
                               "status": "unofficial_candidate", "basis": "same_dur_record_single_ingredient",
                               "method": "DUR record with MIX/MIX_TYPE='단일': INGR_CODE paired with each coded MAIN_INGR item "
                                         "(P1 definition). Not an official D↔M mapping; never used for entity merging, "
                                         "default search or safety judgement.",
                               "datasets": [], "evidence_item_seqs": [], "n_records": 0}, None)
                row["n_records"] += 1
                if ds not in row["datasets"]:
                    row["datasets"].append(ds)
                if it and it not in row["evidence_item_seqs"]:
                    row["evidence_item_seqs"].append(it)
        return it

    def _load_dur_single(self, ds, prod_src):
        for r in self.inp.records(ds):
            self._note_item(ds, r, prod_src)
            self._dur_common(ds, r)
            self._materials(ds, r, val(r, "ITEM_SEQ"), "MAIN_INGR", "dur_main_ingr")
            self.agg_counts[ds] += 1

    def _load_dur_combination(self, ds, prod_src):
        for r in self.inp.records(ds):
            self._dur_common(ds, r)
            self._dur_common(ds, r, side="MIXTURE_")
            self._materials(ds, r, val(r, "ITEM_SEQ"), "MAIN_INGR", "dur_main_ingr")
            self._materials(ds, r, val(r, "MIXTURE_ITEM_SEQ"), "MIXTURE_MAIN_INGR", "dur_main_ingr")
            self.agg_counts[ds] += 1
            it, mit = val(r, "ITEM_SEQ"), val(r, "MIXTURE_ITEM_SEQ")
            for x in (it, mit):
                if x:
                    self.dur_combination_items.add(x)

    def _load_hira_drug_price(self, ds, prod_src):
        for r in self.inp.records(ds):
            code = val(r, "mdsCd")
            f = r["fields"].get("mdsCd") or {}
            self.T["claim_code"][(code,)] = {
                "mds_cd": code, "source": ds, "code_format": f.get("code_format"), "itm_nm": val(r, "itmNm"),
                "mnf_entp_nm": val(r, "mnfEntpNm"), "pay_tp_nm": val(r, "payTpNm"), "spc_gnl_tp_nm": val(r, "spcGnlTpNm"),
                "mx_cprc": val(r, "mxCprc"), "per_cuprc": None, "nom_nm": val(r, "nomNm"), "unit": val(r, "unit"),
                "injc_pth_nm": val(r, "injcPthNm"), "adt_sta_dd": val(r, "adtStaDd"), "meft_div_no": val(r, "meftDivNo"),
                "gnl_nm_cd": val(r, "gnlNmCd"), "rec_uid": r["rec_uid"]}
            self.attached[ds].add(r["rec_uid"])
            g = val(r, "gnlNmCd")
            if g:
                self.price_gnl[g].append((code, r["rec_uid"], (r["fields"].get("gnlNmCd") or {}).get("code_class")))
            self._class("hira_meft3", val(r, "meftDivNo"), None, None, ds, r["rec_uid"])

    def _load_hira_herbal_drug_price(self, ds, prod_src):
        for r in self.inp.records(ds):
            code = val(r, "mdsCd")
            f = r["fields"].get("mdsCd") or {}
            if (code,) in self.T["claim_code"]:
                self.stats.setdefault("claim_code_collisions", []).append(code)
            self.T["claim_code"][(code,)] = {
                "mds_cd": code, "source": ds, "code_format": f.get("code_format"), "itm_nm": val(r, "itmNm"),
                "mnf_entp_nm": None, "pay_tp_nm": val(r, "payTpNm"), "spc_gnl_tp_nm": None, "mx_cprc": None,
                "per_cuprc": val(r, "perCuprc"), "nom_nm": val(r, "nomNm"), "unit": val(r, "unit"),
                "injc_pth_nm": val(r, "injcPthNm"), "adt_sta_dd": val(r, "adtStaDd"), "meft_div_no": None,
                "gnl_nm_cd": None, "rec_uid": r["rec_uid"]}
            self.attached[ds].add(r["rec_uid"])

    def _load_hira_ingredient_classification(self, ds, prod_src):
        for r in self.inp.records(ds):
            g = val(r, "gnlNmCd")
            self.T["gnl_component"][(r["rec_uid"],)] = {
                "rec_uid": r["rec_uid"], "gnl_nm_cd": g, "gnl_nm": val(r, "gnlNm"), "iqty_txt": val(r, "iqtyTxt"),
                "unit": val(r, "unit"), "div_nm": val(r, "divNm"), "meft_div_no": val(r, "meftDivNo"),
                "fomn_tp_cd_nm": val(r, "fomnTpCdNm"), "injc_pth_cd_nm": val(r, "injcPthCdNm"),
                "partition": "alpha" if ds.endswith("_alpha") else "numeric", "dataset": ds,
                "content_hash": r.get("content_hash"), "dup_group": r.get("dup_group")}
            self.attached[ds].add(r["rec_uid"])
            if g:
                self.class_gnl[g].append(((r["fields"].get("gnlNmCd") or {}).get("code_class"), r["rec_uid"]))
            self._class("hira_meft3", val(r, "meftDivNo"), val(r, "divNm"), None, ds, r["rec_uid"])

    _load_hira_ingredient_classification_alpha = _load_hira_ingredient_classification

    def _load_recall_drug_detail(self, ds, prod_src):
        for r in self.inp.records(ds):
            self._note_item(ds, r, prod_src)

    _load_recall_etc_detail = _load_recall_drug_detail

    def _load_generic(self, ds, prod_src):
        raise SystemExit(f"no loader for {ds}")

    # ---------------------------------------------------------------- build
    def _build_products(self, prod_src):
        variants = Counter()
        conflicts = Counter()
        for it, by in prod_src.items():
            present = sorted(set(by) | ({"dur_combination"} if it in self.dur_combination_items else set()))
            canonical = next((d for d in SOURCE_PRIORITY if d in by), None)
            category = next((c for d, c in CATEGORY if d in by), "other")
            row = {"item_seq": it, "canonical_source": canonical, "present_in": present, "product_category": category,
                   "canonical_rec_uids": sorted({c["rec_uid"] for c in by[canonical]}), "conflict_attrs": []}
            for attr, m in ATTRS.items():
                if canonical not in m:
                    row[attr] = None
                    continue
                vals = sorted({c.get(attr) for c in by[canonical] if c.get(attr) is not None}, key=str)
                if len(vals) <= 1:
                    row[attr] = vals[0] if vals else None
                else:                                   # same source disagrees with itself: do not choose
                    row[attr] = None
                    row["conflict_attrs"].append(attr)
                    conflicts[f"{canonical}.{attr}"] += 1
            row["item_name_key"] = name_key(row["item_name"])
            rx = self.reexam.get(it) if canonical == "permit_detail" else None
            row["reexam_raw"] = rx and rx["raw"]
            row["reexam_status"] = rx and rx["status"]
            row["reexam_format"] = rx and rx["format"]
            row["reexam_periods"] = (None if not rx or rx["status"] != "ok" else
                                     rx["value"] if isinstance(rx["value"], list) else [rx["value"]])
            self.T["product"][(it,)] = row
            # attribute variants across all sources (values kept as given; no choice beyond canonical)
            for attr in VARIANT_ATTRS:
                seen = defaultdict(list)
                for ds, cores in by.items():
                    for c in cores:
                        v = c.get(attr)
                        if v is not None:
                            seen[canon(v)].append((ds, c["rec_uid"]))
                if len(seen) > 1:
                    variants[attr] += 1
                    for vjson, refs in seen.items():
                        self.T["product_attr_variant"][(it, attr, hashlib.sha256(vjson.encode()).hexdigest()[:16])] = {
                            "item_seq": it, "attr": attr, "value": json.loads(vjson),
                            "value_name_key": name_key(json.loads(vjson)) if attr in ("item_name", "entp_name") else None,
                            "datasets": sorted({d for d, _ in refs}), "rec_uids": sorted({u for _, u in refs})}
        # items referenced only by link tables (e.g. a dur_combination partner absent from every product source):
        # keep them as products without attributes so that no link row points to nothing (expected 0 on full data)
        referenced = defaultdict(set)
        for t in ("product_class", "product_material", "product_dur_ingredient", "product_claim_code", "product_atc"):
            for row in self.T[t].values():
                referenced[row["item_seq"]].add(row.get("dataset") or row.get("basis", "").split(".")[0])
        for it in sorted(set(referenced) - set(prod_src)):
            present = sorted({d.split(":")[0] for d in referenced[it]})
            self.T["product"][(it,)] = {"item_seq": it, "canonical_source": None, "present_in": present,
                                        "product_category": "referenced_only", "canonical_rec_uids": [],
                                        "conflict_attrs": [], "item_name_key": None, "reexam_raw": None,
                                        "reexam_status": None, "reexam_format": None, "reexam_periods": None,
                                        **{attr: None for attr in ATTRS}}
            self.stats.setdefault("referenced_only_items", []).append(it)
        self.stats["product_attr_variant_products"] = dict(variants)
        self.stats["canonical_conflicts"] = dict(conflicts)

    def _finish_codes(self):
        T = self.T
        # claim codes referenced by MFDS sources but absent from HIRA
        for code, dss in self.edi_refs.items():
            if (code,) not in T["claim_code"]:
                T["claim_code"][(code,)] = {"mds_cd": code, "source": "mfds_reference_only", "code_format": None,
                                            **{k: None for k in ("itm_nm", "mnf_entp_nm", "pay_tp_nm", "spc_gnl_tp_nm",
                                                                 "mx_cprc", "per_cuprc", "nom_nm", "unit", "injc_pth_nm",
                                                                 "adt_sta_dd", "meft_div_no", "gnl_nm_cd", "rec_uid")}}
                self.add("unlinked", ("edi_not_in_hira", code), {"kind": "edi_not_in_hira", "code": code,
                         "dataset": ",".join(sorted(dss)), "reason": "EDI_CODE not found as HIRA mdsCd", "n_rows": 1}, None)
        for (code,), row in T["claim_code"].items():
            row["in_permit"] = int(bool(self.edi_refs.get(code, set()) & {"permit_list", "permit_detail"}))
            row["in_mfds_any"] = int(code in self.edi_refs)
            row["in_hira"] = int(row["source"] != "mfds_reference_only")
        for pk, row in T["product_claim_code"].items():
            row["in_hira"] = T["claim_code"][(row["mds_cd"],)]["in_hira"]
        # gnl codes
        cls_codes = set(self.class_gnl)
        for g in sorted(cls_codes | set(self.price_gnl)):
            cc = next((c for c, _ in self.class_gnl.get(g, [])), None) or next((c for _, _, c in self.price_gnl.get(g, [])), None)
            inc, inp = int(g in cls_codes), int(g in self.price_gnl)
            T["gnl_code"][(g,)] = {"gnl_nm_cd": g, "code_class": cc, "in_classification": inc, "in_price": inp,
                                   "n_components": len(self.class_gnl.get(g, [])), "n_price_rows": len(self.price_gnl.get(g, [])),
                                   "link_status": "linked" if inc and inp else "classification_only" if inc else "price_only_unlinked"}
            if inp and not inc:
                self.add("unlinked", ("gnl_price_only", g), {"kind": "gnl_price_only", "code": g, "dataset": "hira_drug_price",
                         "reason": f"price gnlNmCd not in ingredient classification (code_class={cc}); not padded or converted",
                         "n_rows": len(self.price_gnl[g])}, None)
        for g, refs in self.price_gnl.items():
            for code, uid, cc in refs:
                T["claim_code_gnl"][(code, g)] = {"mds_cd": code, "gnl_nm_cd": g, "code_class": cc, "rec_uid": uid,
                                                  "link_status": "linked" if g in cls_codes else "unlinked"}
        # materials
        for code in sorted(set(self.mdef) | set(self.mref)):
            T["material"][(code,)] = {"mtral_code": code, "defined": int(code in self.mdef),
                                      "names": sorted(x for x in self.mlabels.get(code, set()) if x),
                                      "n_defining_rows": len(self.mdef.get(code, ())),
                                      "referenced_by": dict(sorted(self.mref.get(code, Counter()).items()))}
            if code not in self.mdef:
                self.add("unlinked", ("material_not_defined", code), {"kind": "material_not_defined", "code": code,
                         "dataset": ",".join(sorted({b.split(".")[0] for b in self.mref[code]})),
                         "reason": "M code referenced but not present as ingredient_detail.MTRAL_CODE",
                         "n_rows": sum(self.mref[code].values())}, None)
        # unofficial D3 class crosswalk candidates
        hira = {c for (s, c) in T["drug_class"] if s == "hira_meft3"}
        for (s, c) in sorted(T["drug_class"]):
            if s == "mfds_class5":
                h = c[1:4] if re.fullmatch(r"\d{5}", c) else None
                basis = "mfds_class5[1:4] == hira_meft3"
            elif s == "mfds_class3":
                h, basis = c, "mfds_class3 == hira_meft3"
            else:
                continue
            ok = h in hira
            T["class_crosswalk_candidate"][(s, c)] = {
                "mfds_system": s, "mfds_code": c, "hira_code": h if ok else None, "basis": basis, "official": 0,
                "status": "unofficial_candidate" if ok else "unmatched",
                "method": "same 3-digit efficacy-class number in both code systems; no official crosswalk confirmed. "
                          "Experimental (IR research only); not used for entity merging, default search or safety judgement."}
            if not ok:
                self.add("unlinked", ("class_unmatched", f"{s}:{c}"), {"kind": "class_unmatched", "code": f"{s}:{c}",
                         "dataset": "", "reason": basis + " has no match", "n_rows": 1}, None)
        for (s, c) in sorted(T["drug_class"]):
            if s == "hira_meft3":
                mf = {cc[1:4] for (ss, cc) in T["drug_class"] if ss == "mfds_class5" and re.fullmatch(r"\d{5}", cc)} | \
                     {cc for (ss, cc) in T["drug_class"] if ss == "mfds_class3"}
                if c not in mf:
                    self.add("unlinked", ("class_unmatched", f"{s}:{c}"), {"kind": "class_unmatched", "code": f"{s}:{c}",
                             "dataset": "", "reason": "HIRA class with no MFDS class of the same number", "n_rows": 1}, None)
        # products that exist only outside the permit tables
        for (it,), p in T["product"].items():
            if p["product_category"] != "in_permit":
                self.add("unlinked", ("item_not_in_permit", it), {"kind": "item_not_in_permit", "code": it,
                         "dataset": ",".join(p["present_in"]), "reason": f"ITEM_SEQ absent from permit_list ({p['product_category']})",
                         "n_rows": 1}, None)
        for row in T["dm_cooccurrence"].values():
            row["evidence_item_seqs"].sort(); row["datasets"].sort()
            row["n_items"] = len(row["evidence_item_seqs"])
        for row in T["dur_ingredient"].values():
            row["datasets"].sort()
        for row in T["drug_class"].values():
            row["labels"].sort()

    def setup(self):
        self.edi_refs = defaultdict(set); self.mref = defaultdict(Counter); self.mdef = defaultdict(set)
        self.mlabels = defaultdict(set); self.price_gnl = defaultdict(list); self.class_gnl = defaultdict(list)
        self.reexam = {}; self.dur_combination_items = set(); self.p1_dur_class5 = set()
        return self


# ---------------------------------------------------------------- schema + output
SCHEMA = {  # table -> (columns, primary key, foreign keys)
    "product": (["item_seq", "item_name", "item_name_key", "item_eng_name", "entp_name", "entp_no", "bizrno", "permit_date",
                 "permit_kind", "cancel_name", "cancel_date", "etc_otc", "narcotic_kind", "rare_drug", "newdrug_class",
                 "reexam_raw", "reexam_status", "reexam_format", "reexam_periods", "reexam_target", "product_category",
                 "canonical_source", "canonical_rec_uids", "present_in", "conflict_attrs"], ["item_seq"], []),
    "product_source": (["item_seq", "dataset", "rec_uid", "content_hash"], ["item_seq", "dataset", "rec_uid"],
                       [("item_seq", "product")]),
    "product_attr_variant": (["item_seq", "attr", "value", "value_name_key", "datasets", "rec_uids"], ["item_seq", "attr", "value"],
                             [("item_seq", "product")]),
    "claim_code": (["mds_cd", "source", "code_format", "in_hira", "in_permit", "in_mfds_any", "itm_nm", "mnf_entp_nm", "pay_tp_nm",
                    "spc_gnl_tp_nm", "mx_cprc", "per_cuprc", "nom_nm", "unit", "injc_pth_nm", "adt_sta_dd", "meft_div_no",
                    "gnl_nm_cd", "rec_uid"], ["mds_cd"], []),
    "product_claim_code": (["item_seq", "mds_cd", "basis", "in_hira", "rec_uids"], ["item_seq", "mds_cd", "basis"],
                           [("item_seq", "product"), ("mds_cd", "claim_code")]),
    "gnl_code": (["gnl_nm_cd", "code_class", "in_classification", "in_price", "n_components", "n_price_rows", "link_status"],
                 ["gnl_nm_cd"], []),
    "gnl_component": (["rec_uid", "gnl_nm_cd", "gnl_nm", "iqty_txt", "unit", "div_nm", "meft_div_no", "fomn_tp_cd_nm",
                       "injc_pth_cd_nm", "partition", "dataset", "content_hash", "dup_group"], ["rec_uid"], [("gnl_nm_cd", "gnl_code")]),
    "claim_code_gnl": (["mds_cd", "gnl_nm_cd", "code_class", "link_status", "rec_uid"], ["mds_cd", "gnl_nm_cd"],
                       [("mds_cd", "claim_code"), ("gnl_nm_cd", "gnl_code")]),
    "material": (["mtral_code", "defined", "names", "n_defining_rows", "referenced_by"], ["mtral_code"], []),
    "ingredient_row": (["rec_uid", "item_seq", "mtral_code", "mtral_nm", "qnt", "unit", "tamt_seq", "mtral_sn", "main_ingr_eng",
                        "dup_group"], ["rec_uid"], [("item_seq", "product"), ("mtral_code", "material")]),
    "product_material": (["item_seq", "mtral_code", "role", "basis", "ord", "label_raw", "rec_uids"],
                         ["item_seq", "mtral_code", "role", "basis"], [("item_seq", "product"), ("mtral_code", "material")]),
    "dur_ingredient": (["ingr_code", "names", "datasets"], ["ingr_code"], []),
    "product_dur_ingredient": (["item_seq", "ingr_code", "dataset", "n_records", "first_rec_uid"], ["item_seq", "ingr_code", "dataset"],
                               [("item_seq", "product"), ("ingr_code", "dur_ingredient")]),
    "drug_class": (["system", "code", "labels"], ["system", "code"], []),
    "product_class": (["item_seq", "system", "code", "dataset", "rec_uids"], ["item_seq", "system", "code", "dataset"],
                      [("item_seq", "product")]),
    "atc_code": (["code", "level", "status", "suspected_typo", "n_products"], ["code"], []),
    "product_atc": (["item_seq", "atc_code", "rec_uids"], ["item_seq", "atc_code"], [("item_seq", "product"), ("atc_code", "atc_code")]),
    "dm_cooccurrence": (["ingr_code", "mtral_code", "official", "status", "basis", "method", "datasets", "n_records", "n_items",
                         "evidence_item_seqs"], ["ingr_code", "mtral_code"],
                        [("ingr_code", "dur_ingredient"), ("mtral_code", "material")]),
    "class_crosswalk_candidate": (["mfds_system", "mfds_code", "hira_code", "basis", "official", "status", "method"],
                                  ["mfds_system", "mfds_code"], []),
    "unlinked": (["kind", "code", "dataset", "reason", "n_rows"], ["kind", "code"], []),
    "build_meta": (["key", "value"], ["key"], []),
}


def sortkey(row: dict, pk: list[str]):
    return tuple("" if row.get(k) is None else str(row[k]) for k in pk)


def cell(v):
    return canon(v) if isinstance(v, (list, dict)) else v


def write_outputs(b: Build, out: str, meta: dict) -> dict:
    os.makedirs(os.path.join(out, "tables"), exist_ok=True)
    os.makedirs(os.path.join(out, "reports"), exist_ok=True)
    b.T["build_meta"] = {(k,): {"key": k, "value": canon(v) if not isinstance(v, str) else v} for k, v in meta.items()}
    dbp = os.path.join(out, "er.sqlite")
    if os.path.exists(dbp):
        os.remove(dbp)
    db = sqlite3.connect(dbp)
    db.execute("PRAGMA foreign_keys=OFF"); db.execute("PRAGMA journal_mode=OFF"); db.execute("PRAGMA synchronous=OFF")
    digests, counts = {}, {}
    for t, (cols, pk, fks) in SCHEMA.items():
        fk_sql = "".join(f", FOREIGN KEY({c}) REFERENCES {rt}({SCHEMA[rt][1][0]})" for c, rt in fks)
        db.execute(f"CREATE TABLE {t} ({', '.join(c + ' TEXT' for c in cols)}, PRIMARY KEY({', '.join(pk)}){fk_sql})")
        rows = sorted(b.T.get(t, {}).values(), key=lambda r: sortkey(r, pk))
        h = hashlib.sha256()
        with gzip.GzipFile(os.path.join(out, "tables", f"{t}.jsonl.gz"), "wb", mtime=0) as gz:
            for r in rows:
                line = canon({c: r.get(c) for c in cols})
                gz.write((line + "\n").encode()); h.update((line + "\n").encode())
        db.executemany(f"INSERT INTO {t} VALUES ({', '.join('?' for _ in cols)})",
                       ([None if r.get(c) is None else str(cell(r.get(c))) for c in cols] for r in rows))
        digests[t], counts[t] = h.hexdigest(), len(rows)
    for t, (cols, pk, fks) in SCHEMA.items():
        for c, _ in fks:
            db.execute(f"CREATE INDEX idx_{t}_{c} ON {t}({c})")
    db.commit()
    db.execute("PRAGMA foreign_keys=ON")
    fk = db.execute("PRAGMA foreign_key_check").fetchall()
    integ = db.execute("PRAGMA integrity_check").fetchone()[0]
    db.execute("VACUUM"); db.close()
    return {"row_counts": counts, "table_digests": digests, "foreign_key_violations": len(fk),
            "foreign_key_examples": [list(x) for x in fk[:20]], "integrity_check": integ}


def link_report(b: Build) -> dict:
    T = b.T
    permit_edi = {r["mds_cd"] for r in T["product_claim_code"].values() if r["basis"].startswith("permit_")}
    hira_codes = {c for (c,), r in T["claim_code"].items() if r["in_hira"]}
    price_gnl = {g for (g,), r in T["gnl_code"].items() if r["in_price"]}
    price_gnl_linked = {g for (g,), r in T["gnl_code"].items() if r["in_price"] and r["in_classification"]}
    hira_cls = {c for (s, c) in T["drug_class"] if s == "hira_meft3"}
    p1c = {c[1:4] for c in b.p1_dur_class5 if re.fullmatch(r"\d{5}", c)}
    by_class = Counter(r["code_class"] for r in T["gnl_code"].values() if r["in_price"] and not r["in_classification"])
    mref = Counter()
    for (code,), m in T["material"].items():
        for basis in m["referenced_by"]:
            mref[(basis, m["defined"])] += 1
    return {
        "products": len(T["product"]), "product_category": dict(Counter(p["product_category"] for p in T["product"].values())),
        "permit_edi_codes": len(permit_edi), "permit_edi_in_hira": len(permit_edi & hira_codes),
        "hira_claim_codes": len(hira_codes), "hira_codes_not_in_mfds": sum(1 for r in T["claim_code"].values() if r["in_hira"] and not r["in_mfds_any"]),
        "price_gnl_codes": len(price_gnl), "price_gnl_linked": len(price_gnl_linked),
        "price_gnl_link_rate": round(len(price_gnl_linked) / len(price_gnl), 4) if price_gnl else None,
        "price_gnl_unlinked_by_class": dict(by_class),
        "p1_dur_class5_vs_hira": {"n_src": len(p1c), "matched": len(p1c & hira_cls)},
        "class_crosswalk_candidate": dict(Counter(r["status"] for r in T["class_crosswalk_candidate"].values())),
        "dm_cooccurrence": {"pairs": len(T["dm_cooccurrence"]), "D_codes": len({k[0] for k in T["dm_cooccurrence"]}),
                            "M_codes": len({k[1] for k in T["dm_cooccurrence"]})},
        "material_references": {f"{basis}:{'defined' if d else 'undefined'}": n for (basis, d), n in sorted(mref.items())},
        "atc_by_level": dict(Counter(r["level"] for r in T["atc_code"].values())),
        "atc_suspected_typo": sorted(r["code"] for r in T["atc_code"].values() if r.get("suspected_typo")),
        "reexam_status": dict(Counter(str(p["reexam_status"]) for p in T["product"].values())),
        "unlinked_by_kind": dict(Counter(k for (k, _) in T["unlinked"])),
        "canonical_conflicts": b.stats.get("canonical_conflicts"),
        "product_attr_variant_products": b.stats.get("product_attr_variant_products"),
        "uncoded_ingredient_labels": dict(b.stats.get("uncoded_ingredient_labels", {})),
        "non_m_codes_in_ingredient_lists": dict(b.stats.get("non_m_codes_in_ingredient_lists", {})),
        "claim_code_collisions": b.stats.get("claim_code_collisions", []),
        "referenced_only_items": len(b.stats.get("referenced_only_items", [])),
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", required=True); ap.add_argument("--out", required=True); ap.add_argument("--job-id", required=True)
    ap.add_argument("--max-parts", type=int, help="smoke test: first N parts per dataset")
    ap.add_argument("--code-sha", default="unknown")
    a = ap.parse_args(argv)
    t0 = time.time()
    job = kda_state.Job(a.job_id, kind="n2-er", run_id=a.job_id, heartbeat_s=60) if kda_state else None
    if job:
        job.start(total=len(USED) + 4, unit="steps", summary=f"N-2 entity/code tables {ER_VERSION}")
    try:
        inp = Inputs(os.path.expanduser(a.input), a.max_parts)
        snap = sorted({os.path.basename(os.path.normpath(a.input))})
        b = Build(inp, job).setup()
        b.run()
        meta = {"er_version": ER_VERSION, "input_run": snap[0], "code_git_sha": a.code_sha, "partial": bool(a.max_parts),
                "input_records": dict(sorted(inp.counts.items()))}
        if job:
            job.progress(done=len(USED) + 3, stage="export")
        res = write_outputs(b, a.out, meta)
        lr = link_report(b)
        coverage = {}
        for ds in USED:
            n_in = inp.counts.get(ds, 0)
            n_att = len(b.attached.get(ds, ())) or b.agg_counts.get(ds, 0)
            coverage[ds] = {"input_records": n_in, "attached": n_att, "ok": n_in == n_att}
        rep = {"schema": "kda-n2-report/v1", "er_version": ER_VERSION, "job_id": a.job_id, "input_run": snap[0],
               "partial": bool(a.max_parts), **res, "coverage": coverage, "links": lr}
        R = os.path.join(a.out, "reports")
        for name, obj in (("n2_report", rep), ("link_report", lr),
                          ("inputs_opened", {"files": sorted(set(inp.opened)), "n": len(set(inp.opened)),
                                             "forbidden_paths_opened": [p for p in inp.opened if FORBIDDEN.search(p)]})):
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
                if rel in ("OUTPUT_MANIFEST.sha256", "reports/resources.json", "reports/n2_report.json"):
                    continue
                with open(os.path.join(root, f), "rb") as fh:
                    h = hashlib.sha256(fh.read()).hexdigest()
                lines.append(f"{h}  {rel}")
        with open(os.path.join(a.out, "OUTPUT_MANIFEST.sha256"), "w") as fh:
            fh.write("\n".join(sorted(lines, key=lambda l: l[66:])) + "\n")
        ok = (res["foreign_key_violations"] == 0 and res["integrity_check"] == "ok" and all(c["ok"] for c in coverage.values()))
        summary = (f"N-2 done: {lr['products']} products, {sum(res['row_counts'].values())} rows, "
                   f"{round(time.time() - t0)}s" + ("" if ok else " (checks FAILED)"))
        if job:
            (job.finish(result={"tables": len(res["row_counts"]), "ok": ok}, summary=summary) if ok
             else job.fail(exc_type="CheckFailed", code="n2_checks"))
        print(summary)
        return 0 if ok else 2
    except Exception as e:  # noqa: BLE001
        if job:
            job.fail(exc_type=type(e).__name__, code="exception")
        raise


if __name__ == "__main__":
    sys.exit(main())

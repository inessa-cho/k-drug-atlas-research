#!/usr/bin/env python3
"""N-4: integrated product view and knowledge graph for K-Drug Atlas (n4-v1.0). Stdlib only.

  python3 -I build_n4.py --n1 <N-1 run dir> --n2 <N-2 run dir> --n3 <N-3 run dir> --out <dir> --job-id <id>
                         [--max-parts N] [--code-sha SHA]

Inputs (read-only, canonical JSONL tables of the COMPLETE runs):
  N-1 norm-v1.1  permit_detail only, to see which document fields are present (bodies are N-5)
  N-2 er-v1.0    official entity/link tables; the two unofficial tables are read only for graph/edges_unofficial
  N-3 n3-v1.0    DUR rules, product pairs, flags, types, recall events, status observations (raw DUR rows are not read)
Outputs: <out>/graph/{nodes,edges,edges_unofficial}.jsonl.gz, graph/graph_schema.json, product_view.jsonl.gz,
         n4.sqlite, reports/*.json, OUTPUT_MANIFEST.sha256

Policy (docs/data-audit/2026-11-28/N-4_PLAN.md, approved 2026-11-28 with defaults G1–G3):
  • node keys are official codes as written (no padding, fuzzy matching or conversion); D and M codes stay apart
  • unofficial candidates (N-2 D2/D3) go only to edges_unofficial with official=false, never to the core graph or view
  • several ingredients / rules / warnings / recalls are all kept (role edges, one node per rule, flag record and event)
  • permit, reimbursement and recall history stay separate; sale suspension has no source data and is never a status
  • unlinked and conflicting records are kept (unlinked notes become node properties; nothing is dropped)
  • G1 Company nodes keyed by business registration number only; G2 core profile only; G3 JSONL + sqlite only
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

N4_VERSION = "n4-v1.0"
SNAPSHOT = "k-drug-atlas-raw-20261127-v2"
FORBIDDEN = re.compile(r"hira[-_]atc|atc[-_]mapping|reference-hira-atc", re.I)
N2_OFFICIAL = {"atc_code", "claim_code", "claim_code_gnl", "drug_class", "dur_ingredient", "gnl_code", "gnl_component",
               "material", "product", "product_atc", "product_attr_variant", "product_claim_code", "product_class",
               "product_dur_ingredient", "product_material", "product_source", "unlinked"}
N2_UNOFFICIAL = {"dm_cooccurrence", "class_crosswalk_candidate"}
N3_TABLES = {"dur_rule", "dur_rule_reverse", "dur_rule_same_ingr_pair", "dur_ingredient_edge", "dur_product_pair",
             "dur_item_flag", "dur_duplication_group", "dur_product_type", "dur_type", "recall_event",
             "recall_list_match", "recall_coverage", "status_observation"}
DOCS = ("EE", "UD", "NB", "PN")
ROLES = ("main", "listed", "ingredient_detail", "dur_main_ingr")
CLASS_SYSTEMS = ("mfds_class5", "mfds_class3")

# node types in output order: (type, source table, key description)
NODE_TYPES = [("Product", "n2.product", "item_seq"), ("Company", "n2.product", "bizrno"),
              ("ClaimCode", "n2.claim_code", "mds_cd"), ("GenericCode", "n2.gnl_code", "gnl_nm_cd"),
              ("GenericComponent", "n2.gnl_component", "rec_uid"), ("Material", "n2.material", "mtral_code"),
              ("DurIngredient", "n2.dur_ingredient + n3.dur_item_flag.mix_ingr (D codes)", "ingr_code"),
              ("DrugClass", "n2.drug_class", "system:code"), ("AtcCode", "n2.atc_code", "code"),
              ("DurRule", "n3.dur_rule", "rule_id (DUR_SEQ)"), ("DurFlag", "n3.dur_item_flag", "rec_uid"),
              ("DurCategory", "n3.dur_type + dur_item_flag.type_name + dur_rule.type_name", "type name as written"),
              ("DurDuplicationGroup", "n3.dur_duplication_group", "dur_seq"), ("RecallEvent", "n3.recall_event", "event_id")]
# edge types in output order: type -> (src type, dst type(s), directed, derived, source)
EDGE_TYPES = {
    "HAS_CLAIM_CODE": ("Product", "ClaimCode", True, False, "n2.product_claim_code (one edge per item_seq, mds_cd; bases listed)"),
    "HAS_GENERIC_CODE": ("ClaimCode", "GenericCode", True, False, "n2.claim_code_gnl"),
    "HAS_COMPONENT": ("GenericCode", "GenericComponent", True, False, "n2.gnl_component"),
    "CONTAINS_MATERIAL": ("Product", "Material", True, False, "n2.product_material (one edge per item_seq, mtral_code, role)"),
    "HAS_DUR_INGREDIENT": ("Product", "DurIngredient", True, False, "n2.product_dur_ingredient (one edge per item_seq, ingr_code)"),
    "IN_CLASS": ("Product", "DrugClass", True, False, "n2.product_class (one edge per item_seq, system, code)"),
    "HAS_ATC": ("Product", "AtcCode", True, False, "n2.product_atc"),
    "MADE_BY": ("Product", "Company", True, False, "n2.product.bizrno (exact)"),
    "RULE_FROM": ("DurRule", "DurIngredient", True, False, "n3.dur_rule.ingr_code"),
    "RULE_TO": ("DurRule", "DurIngredient", True, False, "n3.dur_rule.mixture_ingr_code"),
    "REVERSE_OF": ("DurRule", "DurRule", True, False, "n3.dur_rule_reverse"),
    "SAME_INGREDIENT_PAIR_AS": ("DurRule", "DurRule", True, False, "n3.dur_rule_same_ingr_pair"),
    "CONTRAINDICATED_WITH": ("DurIngredient", "DurIngredient", False, True, "n3.dur_ingredient_edge (one edge per content)"),
    "DUR_COMBINATION_WITH": ("Product", "Product", False, True, "n3.dur_product_pair"),
    "FLAG_ON": ("DurFlag", "Product", True, False, "n3.dur_item_flag.item_seq"),
    "FLAG_INGREDIENT": ("DurFlag", "DurIngredient", True, False, "n3.dur_item_flag.ingr_code"),
    "FLAG_CONDITION": ("DurFlag", "DurIngredient|Material", True, False, "n3.dur_item_flag.mix_ingr (code system as written)"),
    "IN_CATEGORY": ("DurFlag|DurRule", "DurCategory", True, False, "n3.dur_item_flag.type_name, n3.dur_rule.type_name"),
    "IN_GROUP": ("DurFlag", "DurDuplicationGroup", True, False, "n3.dur_item_flag.dur_seq (dur_duplication)"),
    "LISTS_DUR_CATEGORY": ("Product", "DurCategory", True, False, "n3.dur_product_type"),
    "RECALL_OF": ("RecallEvent", "Product", True, False, "n3.recall_event.item_seq"),
}
UNOFFICIAL_TYPES = {
    "CANDIDATE_SAME_SUBSTANCE": ("DurIngredient", "Material", False, True, "n2.dm_cooccurrence (unofficial D2)"),
    "CANDIDATE_SAME_CLASS": ("DrugClass", "DrugClass", False, True, "n2.class_crosswalk_candidate status=unofficial_candidate (D3)"),
}


def canon(o) -> str:
    return json.dumps(o, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def h16(*parts) -> str:
    return hashlib.sha256(canon(list(parts)).encode()).hexdigest()[:16]


def nid(t: str, k: str) -> str:
    return f"kda:{t}:{k}"


def intkey(x):
    return (0, int(x)) if isinstance(x, str) and x.isdigit() else (1, str(x))


def prov(table, key=None, rec_uids=None):
    p = {"table": table, "key": key or {}}
    if rec_uids:
        p["rec_uids"] = sorted(set(rec_uids))
    return p


class Tables:
    """Canonical JSONL tables of one COMPLETE run (shard-0001/tables). Only the allowed tables can be opened."""

    def __init__(self, run_dir: str, stage: str, allowed: set[str]):
        if FORBIDDEN.search(run_dir):
            raise SystemExit("refusing restricted path")
        self.root, self.stage, self.allowed = os.path.join(run_dir, "shard-0001", "tables"), stage, allowed
        self.read: dict[str, str] = {}

    def rows(self, t: str, purpose: str = "core") -> list[dict]:
        if t not in self.allowed:
            raise SystemExit(f"{self.stage} table {t} is not allowed for {purpose}")
        self.read[t] = purpose
        with gzip.open(os.path.join(self.root, f"{t}.jsonl.gz"), "rt", encoding="utf-8") as fh:
            return [json.loads(line) for line in fh if line.strip()]


def permit_documents(n1_root: str, max_parts: int | None, opened: list):
    """item_seq -> {rec_uid, EE/UD/NB/PN: present} from N-1 permit_detail (document bodies are not kept)."""
    out = {}
    ps = sorted(glob.glob(os.path.join(n1_root, "shard-*", "permit_detail", "part-*.jsonl.gz")))
    for p in ps[:max_parts] if max_parts else ps:
        if FORBIDDEN.search(p):
            raise SystemExit(f"refusing restricted path {p}")
        opened.append(os.path.relpath(p, n1_root))
        with gzip.open(p, "rt", encoding="utf-8") as fh:
            for line in fh:
                if not line.strip():
                    continue
                r = json.loads(line)
                f = r["fields"]
                item = (f.get("ITEM_SEQ") or {}).get("value")
                d = {"rec_uid": r["rec_uid"]}
                for k in DOCS:
                    x = f.get(f"{k}_DOC_DATA") or {}
                    d[k] = x.get("value") is not None
                    d[f"{k}_status"] = x.get("status")
                if item in out:                         # never expected (one permit_detail record per item)
                    out[item].setdefault("other_rec_uids", []).append(r["rec_uid"])
                else:
                    out[item] = d
    return out


class Build:
    def __init__(self, n2: Tables, n3: Tables, docs: dict, job=None):
        self.n2, self.n3, self.docs, self.job = n2, n3, docs, job
        self.nodes: dict[str, dict[str, dict]] = {t: {} for t, _, _ in NODE_TYPES}
        self.stats: dict = {}
        self.step = 0

    def progress(self, stage):
        self.step += 1
        if self.job:
            self.job.progress(done=self.step, stage=stage)

    def node(self, t, key, props, pv):
        if key is None or key == "":
            raise SystemExit(f"empty key for {t}")
        if key in self.nodes[t]:
            raise SystemExit(f"duplicate node {t}:{key}")
        self.nodes[t][key] = {"id": nid(t, key), "type": t, "key": key, "props": props, "prov": pv}

    # ------------------------------------------------------------------ load
    def load(self):
        self.progress("load")
        A, B = self.n2.rows, self.n3.rows
        self.t = {t: A(t) for t in sorted(N2_OFFICIAL)}
        self.t.update({t: B(t) for t in sorted(N3_TABLES)})

    # ------------------------------------------------------------------ nodes
    def build_nodes(self):
        self.progress("nodes")
        T = self.t
        unl = defaultdict(list)                         # (node type, key) -> unlinked notes
        kind_type = {"item_not_in_permit": "Product", "edi_not_in_hira": "ClaimCode", "gnl_price_only": "GenericCode",
                     "material_not_defined": "Material", "class_unmatched": "DrugClass"}
        for u in T["unlinked"]:
            nt = kind_type.get(u["kind"])
            if nt is None:
                raise SystemExit(f"unknown unlinked kind {u['kind']}")
            unl[(nt, u["code"])].append({k: u[k] for k in ("kind", "dataset", "reason", "n_rows")})
        status = defaultdict(list)
        for s in T["status_observation"]:
            status[(s["subject_type"], s["kind"], s["subject_id"])].append(
                {k: s[k] for k in ("value", "value_date", "source", "source_ref", "as_of")})
        self.status = status
        ev_n = Counter(e["item_seq"] for e in T["recall_event"])

        for r in T["product"]:
            k = r["item_seq"]
            props = {c: v for c, v in r.items() if c not in ("item_seq", "canonical_rec_uids")}
            ps = status.get(("product", "permit", k), [])
            if len(ps) > 1:
                raise SystemExit(f"several permit statuses for {k}")
            props["permit_status"] = ps[0] if ps else None
            props["permit_status_note"] = None if ps else "not_in_permit"
            props["recall_event_count"] = ev_n.get(k, 0)
            props["sale_suspension"] = "no_source_data"
            props["unlinked"] = unl.pop(("Product", k), [])
            self.node("Product", k, props, prov("n2.product", {"item_seq": k}, r["canonical_rec_uids"]))

        comp = defaultdict(lambda: {"names": set(), "entp_nos": set(), "n": 0})
        for r in T["product"]:
            if r["bizrno"]:
                c = comp[r["bizrno"]]; c["n"] += 1
                if r["entp_name"]:
                    c["names"].add(r["entp_name"])
                if r["entp_no"]:
                    c["entp_nos"].add(r["entp_no"])
        for b in sorted(comp):
            c = comp[b]
            self.node("Company", b, {"bizrno": b, "entp_names": sorted(c["names"]), "entp_nos": sorted(c["entp_nos"]),
                                     "n_products": c["n"], "n_entp_names": len(c["names"])},
                      prov("n2.product", {"bizrno": b}))

        for r in T["claim_code"]:
            k = r["mds_cd"]
            props = {c: v for c, v in r.items() if c not in ("mds_cd", "rec_uid")}
            rs = status.get(("claim_code", "reimbursement", k), [])
            if len(rs) > 1:
                raise SystemExit(f"several reimbursement statuses for {k}")
            props["reimbursement_status"] = rs[0] if rs else None
            props["reimbursement_status_note"] = None if rs else "not_in_hira"
            props["unlinked"] = unl.pop(("ClaimCode", k), [])
            self.node("ClaimCode", k, props, prov("n2.claim_code", {"mds_cd": k}, [r["rec_uid"]] if r["rec_uid"] else None))

        for r in T["gnl_code"]:
            k = r["gnl_nm_cd"]
            props = {c: v for c, v in r.items() if c != "gnl_nm_cd"}
            props["unlinked"] = unl.pop(("GenericCode", k), [])
            self.node("GenericCode", k, props, prov("n2.gnl_code", {"gnl_nm_cd": k}))
        for r in T["gnl_component"]:
            self.node("GenericComponent", r["rec_uid"], {c: v for c, v in r.items() if c != "rec_uid"},
                      prov("n2.gnl_component", {"rec_uid": r["rec_uid"]}, [r["rec_uid"]]))
        for r in T["material"]:
            k = r["mtral_code"]
            props = {c: v for c, v in r.items() if c != "mtral_code"}
            props["unlinked"] = unl.pop(("Material", k), [])
            self.node("Material", k, props, prov("n2.material", {"mtral_code": k}))

        for r in T["dur_ingredient"]:
            k = r["ingr_code"]
            self.node("DurIngredient", k, {"names": r["names"], "datasets": r["datasets"], "source": "n2.dur_ingredient"},
                      prov("n2.dur_ingredient", {"ingr_code": k}))
        cond = defaultdict(lambda: {"labels": set(), "types": set(), "rec_uids": set()})
        for f in T["dur_item_flag"]:
            for m in f["mix_ingr"]:
                c = m.get("code")
                if c and m.get("code_system") == "D" and c not in self.nodes["DurIngredient"]:
                    x = cond[c]; x["rec_uids"].add(f["rec_uid"]); x["types"].add(f["dur_type"])
                    if m.get("label"):
                        x["labels"].add(m["label"])
        for c in sorted(cond):
            x = cond[c]
            self.node("DurIngredient", c, {"names": sorted(x["labels"]), "datasets": sorted(x["types"]),
                                           "source": "dur_condition_only", "n_flag_records": len(x["rec_uids"])},
                      prov("n3.dur_item_flag", {}, x["rec_uids"]))
        self.stats["dur_ingredient_condition_only"] = len(cond)

        for r in T["drug_class"]:
            k = f"{r['system']}:{r['code']}"
            self.node("DrugClass", k, {"system": r["system"], "code": r["code"], "labels": r["labels"],
                                       "unlinked": unl.pop(("DrugClass", k), [])},
                      prov("n2.drug_class", {"system": r["system"], "code": r["code"]}))
        for r in T["atc_code"]:
            self.node("AtcCode", r["code"], {c: v for c, v in r.items() if c != "code"}, prov("n2.atc_code", {"code": r["code"]}))

        for r in T["dur_rule"]:
            self.node("DurRule", r["rule_id"], {c: v for c, v in r.items() if c != "rule_id"},
                      prov("n3.dur_rule", {"rule_id": r["rule_id"]}))
        for r in T["dur_item_flag"]:
            self.node("DurFlag", r["rec_uid"], {c: v for c, v in r.items() if c != "rec_uid"},
                      prov("n3.dur_item_flag", {"rec_uid": r["rec_uid"]}, [r["rec_uid"]]))

        cat = defaultdict(lambda: {"datasets": set(), "type_codes": set(), "prov": None})
        for r in T["dur_type"]:
            for n in r["type_names"]:
                c = cat[n]; c["type_codes"].add(r["type_code"]); c["datasets"].update(r["detail_datasets"])
                c["prov"] = c["prov"] or prov("n3.dur_type", {"type_code": r["type_code"]})
        for r in T["dur_item_flag"]:
            c = cat[r["type_name"]]; c["datasets"].add(r["dur_type"])
            c["prov"] = c["prov"] or prov("n3.dur_item_flag", {"type_name": r["type_name"]})
        for r in T["dur_rule"]:
            for n in r["type_name"]:
                c = cat[n]; c["datasets"].add("dur_" + r["dur_type"])
                c["prov"] = c["prov"] or prov("n3.dur_rule", {"dur_type": r["dur_type"]})
        for n in sorted(cat):
            c = cat[n]
            self.node("DurCategory", n, {"name": n, "datasets": sorted(c["datasets"]), "type_codes": sorted(c["type_codes"])}, c["prov"])

        for r in T["dur_duplication_group"]:
            self.node("DurDuplicationGroup", r["dur_seq"], {c: v for c, v in r.items() if c != "dur_seq"},
                      prov("n3.dur_duplication_group", {"dur_seq": r["dur_seq"]}))
        for r in T["recall_event"]:
            self.node("RecallEvent", r["event_id"], {c: v for c, v in r.items() if c not in ("event_id", "rec_uids")},
                      prov("n3.recall_event", {"event_id": r["event_id"]}, r["rec_uids"]))
        self.stats["unlinked_rows"] = len(T["unlinked"])
        self.stats["unlinked_unattached"] = sorted(f"{t}:{k}" for t, k in unl)

    # ------------------------------------------------------------------ edges
    def has(self, t, k):
        return k in self.nodes[t]

    def edges(self):
        """Yield (edge type, list of edges) in EDGE_TYPES order."""
        T = self.t
        E = lambda ty, s, d, disc, props, pv: {  # noqa: E731
            "id": h16(ty, s, d, disc), "type": ty, "src": s, "dst": d, "directed": EDGE_TYPES.get(ty, UNOFFICIAL_TYPES.get(ty))[2],
            "official": ty in EDGE_TYPES, "derived": EDGE_TYPES.get(ty, UNOFFICIAL_TYPES.get(ty))[3], "props": props, "prov": pv}
        P, C = lambda k: nid("Product", k), nid

        g = defaultdict(lambda: {"bases": set(), "in_hira": set(), "rec_uids": set()})
        for r in T["product_claim_code"]:
            x = g[(r["item_seq"], r["mds_cd"])]; x["bases"].add(r["basis"]); x["in_hira"].add(r["in_hira"]); x["rec_uids"].update(r["rec_uids"])
        yield "HAS_CLAIM_CODE", [E("HAS_CLAIM_CODE", P(i), C("ClaimCode", m), "", {"bases": sorted(x["bases"]), "in_hira": sorted(x["in_hira"])[0]},
                                   prov("n2.product_claim_code", {"item_seq": i, "mds_cd": m}, x["rec_uids"])) for (i, m), x in g.items()]
        yield "HAS_GENERIC_CODE", [E("HAS_GENERIC_CODE", C("ClaimCode", r["mds_cd"]), C("GenericCode", r["gnl_nm_cd"]), "",
                                     {"code_class": r["code_class"], "link_status": r["link_status"]},
                                     prov("n2.claim_code_gnl", {"mds_cd": r["mds_cd"], "gnl_nm_cd": r["gnl_nm_cd"]}, [r["rec_uid"]] if r["rec_uid"] else None))
                                   for r in T["claim_code_gnl"]]
        yield "HAS_COMPONENT", [E("HAS_COMPONENT", C("GenericCode", r["gnl_nm_cd"]), C("GenericComponent", r["rec_uid"]), "",
                                  {"dataset": r["dataset"], "partition": r["partition"]},
                                  prov("n2.gnl_component", {"rec_uid": r["rec_uid"]}, [r["rec_uid"]])) for r in T["gnl_component"]]
        g = defaultdict(lambda: {"by_basis": {}, "rec_uids": set()})
        for r in T["product_material"]:
            x = g[(r["item_seq"], r["mtral_code"], r["role"])]
            x["by_basis"][r["basis"]] = {"ord": r["ord"], "label_raw": r["label_raw"]}; x["rec_uids"].update(r["rec_uids"])
        yield "CONTAINS_MATERIAL", [E("CONTAINS_MATERIAL", P(i), C("Material", m), ro,
                                      {"role": ro, "bases": [{"basis": b, **v} for b, v in sorted(x["by_basis"].items())]},
                                      prov("n2.product_material", {"item_seq": i, "mtral_code": m, "role": ro}, x["rec_uids"]))
                                    for (i, m, ro), x in g.items()]
        g = defaultdict(lambda: {"datasets": {}, "rec_uids": set()})
        for r in T["product_dur_ingredient"]:
            x = g[(r["item_seq"], r["ingr_code"])]; x["datasets"][r["dataset"]] = r["n_records"]; x["rec_uids"].add(r["first_rec_uid"])
        yield "HAS_DUR_INGREDIENT", [E("HAS_DUR_INGREDIENT", P(i), C("DurIngredient", d), "", {"n_records_by_dataset": x["datasets"]},
                                       prov("n2.product_dur_ingredient", {"item_seq": i, "ingr_code": d}, x["rec_uids"])) for (i, d), x in g.items()]
        g = defaultdict(lambda: {"datasets": set(), "rec_uids": set()})
        for r in T["product_class"]:
            x = g[(r["item_seq"], r["system"], r["code"])]; x["datasets"].add(r["dataset"]); x["rec_uids"].update(r["rec_uids"])
        yield "IN_CLASS", [E("IN_CLASS", P(i), C("DrugClass", f"{s}:{c}"), s, {"system": s, "datasets": sorted(x["datasets"])},
                             prov("n2.product_class", {"item_seq": i, "system": s, "code": c}, x["rec_uids"])) for (i, s, c), x in g.items()]
        yield "HAS_ATC", [E("HAS_ATC", P(r["item_seq"]), C("AtcCode", r["atc_code"]), "", {},
                            prov("n2.product_atc", {"item_seq": r["item_seq"], "atc_code": r["atc_code"]}, r["rec_uids"])) for r in T["product_atc"]]
        yield "MADE_BY", [E("MADE_BY", P(r["item_seq"]), C("Company", r["bizrno"]), "", {"entp_name": r["entp_name"], "entp_no": r["entp_no"]},
                            prov("n2.product", {"item_seq": r["item_seq"]}, r["canonical_rec_uids"])) for r in T["product"] if r["bizrno"]]
        yield "RULE_FROM", [E("RULE_FROM", C("DurRule", r["rule_id"]), C("DurIngredient", r["ingr_code"]), "", {},
                              prov("n3.dur_rule", {"rule_id": r["rule_id"]})) for r in T["dur_rule"]]
        yield "RULE_TO", [E("RULE_TO", C("DurRule", r["rule_id"]), C("DurIngredient", r["mixture_ingr_code"]), "", {},
                            prov("n3.dur_rule", {"rule_id": r["rule_id"]})) for r in T["dur_rule"]]
        yield "REVERSE_OF", [E("REVERSE_OF", C("DurRule", r["rule_id"]), C("DurRule", r["reverse_rule_id"]), "",
                               {c: v for c, v in r.items() if c not in ("rule_id", "reverse_rule_id")},
                               prov("n3.dur_rule_reverse", {"rule_id": r["rule_id"], "reverse_rule_id": r["reverse_rule_id"]})) for r in T["dur_rule_reverse"]]
        yield "SAME_INGREDIENT_PAIR_AS", [E("SAME_INGREDIENT_PAIR_AS", C("DurRule", r["rule_id"]), C("DurRule", r["other_rule_id"]), "",
                                            {"ingr_code": r["ingr_code"], "mixture_ingr_code": r["mixture_ingr_code"]},
                                            prov("n3.dur_rule_same_ingr_pair", {"rule_id": r["rule_id"], "other_rule_id": r["other_rule_id"]}))
                                          for r in T["dur_rule_same_ingr_pair"]]
        yield "CONTRAINDICATED_WITH", [E("CONTRAINDICATED_WITH", C("DurIngredient", r["ingr_min"]), C("DurIngredient", r["ingr_max"]), r["content_hash"],
                                         {c: v for c, v in r.items() if c not in ("ingr_min", "ingr_max")},
                                         prov("n3.dur_ingredient_edge", {"ingr_min": r["ingr_min"], "ingr_max": r["ingr_max"], "content_hash": r["content_hash"]}))
                                       for r in T["dur_ingredient_edge"]]
        yield "DUR_COMBINATION_WITH", [E("DUR_COMBINATION_WITH", P(r["item_a"]), P(r["item_b"]), "",
                                         {c: v for c, v in r.items() if c not in ("item_a", "item_b")},
                                         prov("n3.dur_product_pair", {"item_a": r["item_a"], "item_b": r["item_b"]})) for r in T["dur_product_pair"]]
        F = T["dur_item_flag"]
        fp = lambda r: prov("n3.dur_item_flag", {"rec_uid": r["rec_uid"]}, [r["rec_uid"]])  # noqa: E731
        yield "FLAG_ON", [E("FLAG_ON", C("DurFlag", r["rec_uid"]), P(r["item_seq"]), "", {}, fp(r)) for r in F]
        yield "FLAG_INGREDIENT", [E("FLAG_INGREDIENT", C("DurFlag", r["rec_uid"]), C("DurIngredient", r["ingr_code"]), "", {}, fp(r))
                                  for r in F if r["ingr_code"]]
        out = []
        for r in F:
            seen = defaultdict(list)
            for m in r["mix_ingr"]:
                if m.get("code"):
                    seen[(m["code"], m["code_system"])].append(m.get("label"))
            for (code, cs), labels in seen.items():
                t = {"D": "DurIngredient", "M": "Material"}.get(cs)
                if t is None:
                    raise SystemExit(f"condition code {code} has code system {cs}")
                out.append(E("FLAG_CONDITION", C("DurFlag", r["rec_uid"]), C(t, code), "",
                             {"code_system": cs, "labels": labels, "mix_type": r["mix_type"]}, fp(r)))
        yield "FLAG_CONDITION", out
        yield "IN_CATEGORY", ([E("IN_CATEGORY", C("DurFlag", r["rec_uid"]), C("DurCategory", r["type_name"]), "", {"dur_type": r["dur_type"]}, fp(r)) for r in F]
                              + [E("IN_CATEGORY", C("DurRule", r["rule_id"]), C("DurCategory", n), "", {"dur_type": r["dur_type"]},
                                   prov("n3.dur_rule", {"rule_id": r["rule_id"]})) for r in T["dur_rule"] for n in r["type_name"]])
        yield "IN_GROUP", [E("IN_GROUP", C("DurFlag", r["rec_uid"]), C("DurDuplicationGroup", r["dur_seq"]), "", {}, fp(r))
                           for r in F if r["dur_type"] == "dur_duplication" and r["dur_seq"]]
        yield "LISTS_DUR_CATEGORY", [E("LISTS_DUR_CATEGORY", P(r["item_seq"]), C("DurCategory", r["type_name"]), "",
                                       {"type_code": r["type_code"], "paired_by_position": r["paired_by_position"]},
                                       prov("n3.dur_product_type", {"item_seq": r["item_seq"], "type_code": r["type_code"]}, [r["rec_uid"]]))
                                     for r in T["dur_product_type"]]
        yield "RECALL_OF", [E("RECALL_OF", C("RecallEvent", r["event_id"]), P(r["item_seq"]), "",
                              {"domain": r["domain"], "event_date": r["event_date"], "conflict": r["conflict"]},
                              prov("n3.recall_event", {"event_id": r["event_id"]}, r["rec_uids"])) for r in T["recall_event"]]

    def unofficial_edges(self):
        E = lambda ty, s, d, props, pv: {"id": h16(ty, s, d, ""), "type": ty, "src": s, "dst": d, "directed": False,  # noqa: E731
                                         "official": False, "derived": True, "props": props, "prov": pv}
        dm = self.n2.rows("dm_cooccurrence", purpose="edges_unofficial")
        cw = self.n2.rows("class_crosswalk_candidate", purpose="edges_unofficial")
        a = [E("CANDIDATE_SAME_SUBSTANCE", nid("DurIngredient", r["ingr_code"]), nid("Material", r["mtral_code"]),
               {c: v for c, v in r.items() if c not in ("ingr_code", "mtral_code")},
               prov("n2.dm_cooccurrence", {"ingr_code": r["ingr_code"], "mtral_code": r["mtral_code"]})) for r in dm]
        b = [E("CANDIDATE_SAME_CLASS", nid("DrugClass", f"{r['mfds_system']}:{r['mfds_code']}"), nid("DrugClass", f"hira_meft3:{r['hira_code']}"),
               {c: v for c, v in r.items() if c not in ("mfds_system", "mfds_code", "hira_code")},
               prov("n2.class_crosswalk_candidate", {"mfds_system": r["mfds_system"], "mfds_code": r["mfds_code"]}))
             for r in cw if r["status"] == "unofficial_candidate"]
        self.stats["class_crosswalk_not_edges"] = dict(Counter(r["status"] for r in cw if r["status"] != "unofficial_candidate"))
        return [("CANDIDATE_SAME_SUBSTANCE", a), ("CANDIDATE_SAME_CLASS", b)]

    # ------------------------------------------------------------------ product view
    def product_view(self):
        self.progress("product_view")
        T, st = self.t, self.status
        by = lambda rows, k="item_seq": _group(rows, k)  # noqa: E731
        claim = {r["mds_cd"]: r for r in T["claim_code"]}
        ccg = by(T["claim_code_gnl"], "mds_cd")
        mat = {r["mtral_code"]: r for r in T["material"]}
        dcls = {(r["system"], r["code"]): r for r in T["drug_class"]}
        atc = {r["code"]: r for r in T["atc_code"]}
        pcc, pm, pdi, pcl, pat = (by(T[t]) for t in ("product_claim_code", "product_material", "product_dur_ingredient", "product_class", "product_atc"))
        var, src = by(T["product_attr_variant"]), by(T["product_source"])
        flags, ptype = by(T["dur_item_flag"]), by(T["dur_product_type"])
        events, lmatch = by(T["recall_event"]), by(T["recall_list_match"])
        pair = defaultdict(lambda: {"partners": set(), "rule_ids": set(), "contents": set(), "remarks": set(), "rows": 0})
        for r in T["dur_product_pair"]:
            for me, other in ((r["item_a"], r["item_b"]), (r["item_b"], r["item_a"])):
                x = pair[me]; x["partners"].add(other); x["rule_ids"].update(r["rule_ids"]); x["rows"] += r["n_rows"]
                x["contents"].update(r["prohbt_contents"]); x["remarks"].update(r["remarks"])
        coverage = sorted(T["recall_coverage"], key=lambda r: r["dataset"])
        cov_note = [{"dataset": r["dataset"], "min_date": r["min_date"], "max_date": r["max_date"], "note": r["note"]} for r in coverage]
        inputs = self.meta_inputs
        out = {}
        for p in T["product"]:
            i = p["item_seq"]
            cc = defaultdict(lambda: {"bases": set(), "in_hira": None})
            for r in pcc.get(i, []):
                cc[r["mds_cd"]]["bases"].add(r["basis"]); cc[r["mds_cd"]]["in_hira"] = r["in_hira"]
            claims = []
            for m in sorted(cc):
                c = claim[m]; rs = st.get(("claim_code", "reimbursement", m), [])
                claims.append({"mds_cd": m, "bases": sorted(cc[m]["bases"]), "in_hira": cc[m]["in_hira"], "itm_nm": c["itm_nm"],
                               "reimbursement_status": rs[0]["value"] if rs else None, "reimbursement_source_ref": rs[0]["source_ref"] if rs else None,
                               "gnl_nm_cd": c["gnl_nm_cd"], "hira_meft_div_no": c["meft_div_no"],
                               "generic_links": [{"gnl_nm_cd": g["gnl_nm_cd"], "code_class": g["code_class"], "link_status": g["link_status"]}
                                                 for g in sorted(ccg.get(m, []), key=lambda g: g["gnl_nm_cd"])]})
            ing = {ro: defaultdict(dict) for ro in ROLES}
            for r in pm.get(i, []):
                ing[r["role"]][r["mtral_code"]][r["basis"]] = {"ord": r["ord"], "label_raw": r["label_raw"]}
            ingredients = {ro: [{"mtral_code": m, "defined": bool(mat[m]["defined"]),
                                 "bases": [{"basis": b, **v} for b, v in sorted(ing[ro][m].items())]}
                                for m in sorted(ing[ro], key=lambda m: (min(intkey(str(v["ord"])) if v["ord"] is not None else (2, "")
                                                                            for v in ing[ro][m].values()), m))]
                           for ro in ROLES}
            dd = defaultdict(dict)
            for r in pdi.get(i, []):
                dd[r["ingr_code"]][r["dataset"]] = r["n_records"]
            ingredients["dur_ingredients"] = [{"ingr_code": d, "n_records_by_dataset": dd[d]} for d in sorted(dd)]
            cl = defaultdict(set)
            for r in pcl.get(i, []):
                cl[(r["system"], r["code"])].add(r["dataset"])
            classes = {s: [{"code": c, "labels": dcls[(s, c)]["labels"], "datasets": sorted(cl[(s2, c)])}
                           for (s2, c) in sorted(cl) if s2 == s] for s in CLASS_SYSTEMS}
            atcs = [{"code": r["atc_code"], "level": atc[r["atc_code"]]["level"], "status": atc[r["atc_code"]]["status"],
                     "suspected_typo": atc[r["atc_code"]]["suspected_typo"]} for r in sorted(pat.get(i, []), key=lambda r: r["atc_code"])]
            pr = pair.get(i)
            fl = sorted(flags.get(i, []), key=lambda r: (r["dur_type"], r["rec_uid"]))
            single = defaultdict(list)
            for r in fl:
                single[r["dur_type"]].append({k: r[k] for k in ("rec_uid", "type_name", "ingr_code", "dur_seq", "effect_name", "sers_name",
                                                                  "prohbt_content", "remark", "notification_date", "mix_type", "mix_ingr")})
            dur = {"combination": None if not pr else {
                       "n_partner_products": len(pr["partners"]), "n_rows": pr["rows"], "rule_ids": sorted(pr["rule_ids"], key=intkey),
                       "prohbt_contents": sorted(pr["contents"]), "remarks": sorted(pr["remarks"]),
                       "partners_ref": {"table": "n3.dur_product_pair", "match": "item_a = item_seq OR item_b = item_seq",
                                        "graph_edge": "DUR_COMBINATION_WITH"}},
                   "single_item": {k: v for k, v in sorted(single.items())},
                   "n_single_item_records": len(fl),
                   "listed_types": [{"type_code": r["type_code"], "type_name": r["type_name"], "rec_uid": r["rec_uid"]}
                                    for r in sorted(ptype.get(i, []), key=lambda r: r["type_code"])]}
            evs = sorted(events.get(i, []), key=lambda e: (e["event_date"] or "", e["event_id"]))
            recalls = {"events": [{k: e[k] for k in ("event_id", "domain", "event_date", "event_date_field", "reason", "mnfctur_no_items",
                                                      "conflict", "n_rows", "rec_uids")} for e in evs],
                       "list_rows": [{"rec_uid": r["rec_uid"], "domain": r["domain"], "status": r["status"], "detail_rec_uid": r["detail_rec_uid"]}
                                     for r in sorted(lmatch.get(i, []), key=lambda r: r["rec_uid"])],
                       "coverage": cov_note}
            ps = st.get(("product", "permit", i), [])
            permit = ({"status": ps[0]["value"], "cancel_date": p["cancel_date"], "permit_date": p["permit_date"], "permit_kind": p["permit_kind"],
                       "etc_otc": p["etc_otc"], "source_ref": ps[0]["source_ref"], "as_of": ps[0]["as_of"]}
                      if ps else {"status": "not_in_permit", "product_category": p["product_category"]})
            reimb = [{"mds_cd": c["mds_cd"], "value": c["reimbursement_status"]} for c in claims]
            d = self.docs.get(i)
            easy = sorted(r["rec_uid"] for r in src.get(i, []) if r["dataset"] == "easy_drug")
            view = {
                "item_seq": i,
                "identity": {**{k: p[k] for k in ("item_name", "item_eng_name", "entp_name", "entp_no", "bizrno", "product_category",
                                                    "present_in", "conflict_attrs", "canonical_source")},
                             "attr_variants": [{k: v[k] for k in ("attr", "value", "datasets", "rec_uids")}
                                               for v in sorted(var.get(i, []), key=lambda v: (v["attr"], v["value"]))]},
                "permit_status": permit,
                "claim_codes": {"codes": claims, "n_by_reimbursement_status": dict(sorted(Counter(str(c["reimbursement_status"]) for c in claims).items()))},
                "ingredients": ingredients,
                "classes": classes,
                "atc": atcs,
                "dur": dur,
                "recalls": recalls,
                "status_summary": {"permit": permit["status"], "reimbursement": reimb, "recall_events": len(evs),
                                   "sale_suspension": "no_source_data", "as_of": SNAPSHOT},
                "documents": {"permit_detail": None if d is None else {k: d[k] for k in sorted(d)},
                              "easy_drug": {"rec_uids": easy} if easy else None, "chunks": None},
                "provenance": {"canonical_rec_uids": p["canonical_rec_uids"], "inputs": inputs, "n4_version": N4_VERSION},
            }
            out[i] = view
        return out


def _group(rows, k):
    g = defaultdict(list)
    for r in rows:
        g[r[k]].append(r)
    return g


# ---------------------------------------------------------------------- output
def write_outputs(b: Build, views: dict, out: str, meta: dict):
    G = os.path.join(out, "graph")
    for d in (G, os.path.join(out, "reports")):
        os.makedirs(d, exist_ok=True)
    dbp = os.path.join(out, "n4.sqlite")
    if os.path.exists(dbp):
        os.remove(dbp)
    db = sqlite3.connect(dbp)
    db.execute("PRAGMA journal_mode=OFF"); db.execute("PRAGMA synchronous=OFF")
    db.execute("CREATE TABLE node (id TEXT PRIMARY KEY, type TEXT, key TEXT, props TEXT, prov TEXT)")
    for t in ("edge", "edge_unofficial"):
        db.execute(f"CREATE TABLE {t} (id TEXT PRIMARY KEY, type TEXT, src TEXT, dst TEXT, directed INTEGER, official INTEGER, "
                   "derived INTEGER, props TEXT, prov TEXT)")
    db.execute("CREATE TABLE product_view (item_seq TEXT PRIMARY KEY, view TEXT)")
    db.execute("CREATE TABLE build_meta (key TEXT PRIMARY KEY, value TEXT)")
    digests, node_counts, edge_counts, unoff_counts = {}, {}, {}, {}
    ids: set[str] = set()
    h = hashlib.sha256()
    with gzip.GzipFile(os.path.join(G, "nodes.jsonl.gz"), "wb", mtime=0) as gz:
        for t, _, _ in NODE_TYPES:
            ns = [b.nodes[t][k] for k in sorted(b.nodes[t], key=intkey)]
            for n in ns:
                line = (canon(n) + "\n").encode(); gz.write(line); h.update(line)
            db.executemany("INSERT INTO node VALUES (?,?,?,?,?)", ((n["id"], n["type"], n["key"], canon(n["props"]), canon(n["prov"])) for n in ns))
            node_counts[t] = len(ns)
            ids.update(n["id"] for n in ns)
    digests["graph/nodes.jsonl.gz"] = h.hexdigest()
    checks = {"dangling": Counter(), "duplicate_edge_ids": 0, "dangling_examples": []}
    degree = defaultdict(Counter)                     # edge type -> Counter(product id) for the report

    def sink(stream, name, table, counts, official):
        hh = hashlib.sha256(); seen = set()
        with gzip.GzipFile(os.path.join(G, name), "wb", mtime=0) as gz:
            for ty, es in stream:
                es.sort(key=lambda e: (e["src"], e["dst"], e["id"]))
                for e in es:
                    if e["id"] in seen:
                        checks["duplicate_edge_ids"] += 1
                    seen.add(e["id"])
                    for end in ("src", "dst"):
                        if e[end] not in ids:
                            checks["dangling"][ty] += 1
                            if len(checks["dangling_examples"]) < 10:
                                checks["dangling_examples"].append([ty, e[end]])
                    if e["official"] != official:
                        raise SystemExit(f"{ty} official flag mismatch")
                    line = (canon(e) + "\n").encode(); gz.write(line); hh.update(line)
                    if official and e["src"].startswith("kda:Product:"):
                        degree[ty][e["src"]] += 1
                db.executemany(f"INSERT INTO {table} VALUES (?,?,?,?,?,?,?,?,?)",
                               ((e["id"], e["type"], e["src"], e["dst"], int(e["directed"]), int(e["official"]), int(e["derived"]),
                                 canon(e["props"]), canon(e["prov"])) for e in es))
                counts[ty] = counts.get(ty, 0) + len(es)
                b.progress(f"edges:{ty}")
        digests[f"graph/{name}"] = hh.hexdigest()

    sink(b.edges(), "edges.jsonl.gz", "edge", edge_counts, True)
    sink(b.unofficial_edges(), "edges_unofficial.jsonl.gz", "edge_unofficial", unoff_counts, False)

    hv = hashlib.sha256()
    with gzip.GzipFile(os.path.join(out, "product_view.jsonl.gz"), "wb", mtime=0) as gz:
        rows = [views[k] for k in sorted(views, key=intkey)]
        for v in rows:
            line = (canon(v) + "\n").encode(); gz.write(line); hv.update(line)
        db.executemany("INSERT INTO product_view VALUES (?,?)", ((v["item_seq"], canon(v)) for v in rows))
    digests["product_view.jsonl.gz"] = hv.hexdigest()

    schema = graph_schema(b, node_counts, edge_counts, unoff_counts)
    with open(os.path.join(G, "graph_schema.json"), "w", encoding="utf-8") as fh:
        json.dump(schema, fh, ensure_ascii=False, indent=1, sort_keys=True)
    db.executemany("INSERT INTO build_meta VALUES (?,?)", sorted((k, v if isinstance(v, str) else canon(v)) for k, v in meta.items()))
    for t, c in (("node", "type"), ("edge", "src"), ("edge", "dst"), ("edge", "type"), ("edge_unofficial", "src"), ("edge_unofficial", "dst")):
        db.execute(f"CREATE INDEX idx_{t}_{c} ON {t}({c})")
    db.commit()
    integ = db.execute("PRAGMA integrity_check").fetchone()[0]
    db.execute("VACUUM"); db.close()
    return {"node_counts": node_counts, "edge_counts": edge_counts, "unofficial_edge_counts": unoff_counts,
            "nodes_total": sum(node_counts.values()), "edges_total": sum(edge_counts.values()),
            "product_views": len(views), "digests": digests, "integrity_check": integ,
            "dangling_edges": dict(checks["dangling"]), "dangling_examples": checks["dangling_examples"],
            "duplicate_edge_ids": checks["duplicate_edge_ids"],
            "product_degree_max": {t: (max(c.values()) if c else 0) for t, c in sorted(degree.items())}}


def graph_schema(b: Build, nc, ec, uc):
    nprops = {t: sorted({k for n in b.nodes[t].values() for k in n["props"]}) for t, _, _ in NODE_TYPES}
    return {
        "schema": "kda-graph-schema/v1", "n4_version": N4_VERSION, "profile": "core",
        "id_format": {"node": "kda:<Type>:<key>  (key = official code as written)",
                      "edge": "sha256(canon([type, src, dst, discriminator]))[:16]; discriminator = role / class system / content_hash or ''"},
        "record_format": {"node": ["id", "type", "key", "props", "prov"],
                          "edge": ["id", "type", "src", "dst", "directed", "official", "derived", "props", "prov"],
                          "prov": "{table, key, rec_uids?}: source N-2/N-3 table row(s); rec_uids lead to N-1 records and raw files"},
        "node_types": {t: {"source": s, "key": k, "count": nc[t], "props": nprops[t]} for t, s, k in NODE_TYPES},
        "edge_types": {t: {"src": v[0], "dst": v[1], "directed": v[2], "derived": v[3], "official": True, "source": v[4], "count": ec.get(t, 0)}
                       for t, v in EDGE_TYPES.items()},
        "unofficial_edge_types": {t: {"src": v[0], "dst": v[1], "directed": v[2], "derived": v[3], "official": False, "source": v[4],
                                      "count": uc.get(t, 0), "file": "graph/edges_unofficial.jsonl.gz"} for t, v in UNOFFICIAL_TYPES.items()},
        "policy": {
            "unofficial": "Unofficial candidates are kept only in graph/edges_unofficial.jsonl.gz (official=false). Not for default traversal, "
                          "search or safety judgement; use only when an IR experiment switches them on explicitly.",
            "statuses": "permit (Product.permit_status, MFDS), reimbursement (ClaimCode.reimbursement_status, HIRA) and recall events "
                        "(RecallEvent nodes) are separate kinds and never inferred from each other. sale_suspension = no_source_data.",
            "derived": "CONTRAINDICATED_WITH and DUR_COMBINATION_WITH are derived views (derived=true); the 789,716 raw DUR combination "
                       "rows stay in N-3 dur_combination_row (full profile not built).",
            "unlinked": "N-2 unlinked notes are node properties (props.unlinked); no node is removed for lack of links.",
            "exports": "Neo4j CSV / GraphML / RDF can be generated mechanically from these JSONL files; none is produced now (G3)."},
    }


def summary(b: Build, res: dict) -> dict:
    N = b.nodes
    return {
        "node_counts": res["node_counts"], "edge_counts": res["edge_counts"], "unofficial_edge_counts": res["unofficial_edge_counts"],
        "nodes_total": res["nodes_total"], "edges_total": res["edges_total"], "product_views": res["product_views"],
        "dur_ingredient_condition_only": b.stats["dur_ingredient_condition_only"],
        "companies_with_several_names": sum(1 for n in N["Company"].values() if n["props"]["n_entp_names"] > 1),
        "products_without_bizrno": sum(1 for n in N["Product"].values() if not n["props"]["bizrno"]),
        "unlinked_rows": b.stats["unlinked_rows"], "unlinked_unattached": b.stats["unlinked_unattached"],
        "unlinked_by_node_type": dict(Counter(n["type"] for t in N for n in N[t].values() for _ in n["props"].get("unlinked") or [])),
        "products_with_conflict_attrs": sum(1 for n in N["Product"].values() if n["props"]["conflict_attrs"]),
        "recall_events_with_conflict": sum(1 for n in N["RecallEvent"].values() if n["props"]["conflict"]),
        "permit_status": dict(Counter(n["props"]["permit_status"]["value"] if n["props"]["permit_status"] else "not_in_permit"
                                      for n in N["Product"].values())),
        "reimbursement_status_present": sum(1 for n in N["ClaimCode"].values() if n["props"]["reimbursement_status"]),
        "class_crosswalk_not_edges": b.stats.get("class_crosswalk_not_edges"),
        "documents_present": dict(Counter(k for d in b.docs.values() for k in DOCS if d[k])),
        "permit_detail_items_with_documents_record": len(b.docs),
        "product_degree_max": res["product_degree_max"],
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    for k in ("n1", "n2", "n3", "out", "job-id"):
        ap.add_argument(f"--{k}", required=True)
    ap.add_argument("--max-parts", type=int); ap.add_argument("--code-sha", default="unknown")
    a = ap.parse_args(argv)
    t0 = time.time()
    job = kda_state.Job(a.job_id, kind="n4-kg", run_id=a.job_id, heartbeat_s=60) if kda_state else None
    if job:
        job.start(total=27, unit="steps", summary=f"N-4 product view + knowledge graph {N4_VERSION}")
    try:
        n1r, n2r, n3r = (os.path.expanduser(x) for x in (a.n1, a.n2, a.n3))
        n2 = Tables(n2r, "N-2", N2_OFFICIAL | N2_UNOFFICIAL)
        n3 = Tables(n3r, "N-3", N3_TABLES)
        opened: list[str] = []
        docs = permit_documents(n1r, a.max_parts, opened)
        b = Build(n2, n3, docs, job)
        b.meta_inputs = {"n1": os.path.basename(os.path.normpath(n1r)), "n2": os.path.basename(os.path.normpath(n2r)),
                         "n3": os.path.basename(os.path.normpath(n3r)), "snapshot_id": SNAPSHOT}
        b.load(); b.build_nodes()
        views = b.product_view()
        meta = {"n4_version": N4_VERSION, "profile": "core", "code_git_sha": a.code_sha, "partial": bool(a.max_parts), **b.meta_inputs}
        b.progress("export")
        res = write_outputs(b, views, os.path.expanduser(a.out), meta)
        sm = summary(b, res)
        R = os.path.join(os.path.expanduser(a.out), "reports")
        core_reads = sorted(t for t, p in n2.read.items() if p == "core")
        rep = {"schema": "kda-n4-report/v1", "job_id": a.job_id, **meta, **res, "summary": sm}
        for name, obj in (("n4_report", rep), ("n4_summary", sm),
                          ("inputs_opened", {"n1_files": sorted(set(opened)), "n1_n": len(set(opened)),
                                             "n2_tables_core": core_reads,
                                             "n2_tables_unofficial_only": sorted(t for t, p in n2.read.items() if p != "core"),
                                             "n3_tables": sorted(n3.read), "forbidden_paths_opened": [p for p in opened if FORBIDDEN.search(p)]})):
            with open(os.path.join(R, f"{name}.json"), "w", encoding="utf-8") as fh:
                json.dump(obj, fh, ensure_ascii=False, indent=1, sort_keys=True)
        ru = resource.getrusage(resource.RUSAGE_SELF)
        with open(os.path.join(R, "resources.json"), "w") as fh:
            json.dump({"job_id": a.job_id, "elapsed_s": round(time.time() - t0, 1), "peak_rss_mb": ru.ru_maxrss // 1024,
                       "cpu_user_s": round(ru.ru_utime, 1), "cpu_sys_s": round(ru.ru_stime, 1)}, fh, indent=1, sort_keys=True)
        O = os.path.expanduser(a.out); lines = []
        for root, _, files in os.walk(O):
            for f in files:
                rel = os.path.relpath(os.path.join(root, f), O)
                if rel in ("OUTPUT_MANIFEST.sha256", "reports/resources.json", "reports/n4_report.json"):
                    continue
                hh = hashlib.sha256()
                with open(os.path.join(root, f), "rb") as fh:
                    for chunk in iter(lambda: fh.read(1 << 20), b""):
                        hh.update(chunk)
                lines.append(f"{hh.hexdigest()}  {rel}")
        with open(os.path.join(O, "OUTPUT_MANIFEST.sha256"), "w") as fh:
            fh.write("\n".join(sorted(lines, key=lambda l: l[66:])) + "\n")
        ok = (res["integrity_check"] == "ok" and not res["dangling_edges"] and res["duplicate_edge_ids"] == 0
              and not sm["unlinked_unattached"] and res["product_views"] == res["node_counts"]["Product"])
        msg = f"N-4 done: {res['nodes_total']} nodes, {res['edges_total']} edges, {res['product_views']} product views, {round(time.time() - t0)}s"
        if job:
            (job.finish(result={"nodes": res["nodes_total"], "edges": res["edges_total"], "ok": bool(ok)}, summary=msg) if ok
             else job.fail(exc_type="CheckFailed", code="n4_checks"))
        print(msg + ("" if ok else " (checks FAILED)"))
        return 0 if ok else 2
    except Exception as e:  # noqa: BLE001
        if job:
            job.fail(exc_type=type(e).__name__, code="exception")
        raise


if __name__ == "__main__":
    sys.exit(main())

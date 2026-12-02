#!/usr/bin/env python3
"""Unit tests for build_n4.py on a tiny synthetic N-1/N-2/N-3 (no real data). python3 -m unittest test_build_n4"""
import gzip
import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import build_n4 as bn  # noqa: E402
import verify_n4 as vn  # noqa: E402

U = lambda *x: list(x)  # noqa: E731


def product(i, biz, cat="in_permit", name="약", conflict=()):
    return {"item_seq": i, "item_name": None if conflict else name, "item_name_key": name, "item_eng_name": None, "entp_name": f"업체{biz}",
            "entp_no": "1", "bizrno": biz, "permit_date": "2000-01-01", "permit_kind": "허가", "cancel_name": "정상", "cancel_date": None,
            "etc_otc": "전문의약품", "narcotic_kind": None, "rare_drug": None, "newdrug_class": None, "reexam_raw": None, "reexam_status": "empty",
            "reexam_format": None, "reexam_periods": None, "reexam_target": None, "product_category": cat, "canonical_source": "permit_detail",
            "canonical_rec_uids": [f"u{i}"], "present_in": ["permit_detail"], "conflict_attrs": list(conflict)}


N2 = {
    "product": [product("100", "B1"), product("200", "B1"), product("300", None, "ingredient_detail_only", conflict=("item_name",))],
    "claim_code": [{"mds_cd": "C1", "source": "hira_drug_price", "code_format": "hira_product9", "in_hira": 1, "in_permit": 1, "in_mfds_any": 1,
                    "itm_nm": "x", "mnf_entp_nm": "y", "pay_tp_nm": "삭제", "spc_gnl_tp_nm": None, "mx_cprc": None, "per_cuprc": None,
                    "nom_nm": None, "unit": None, "injc_pth_nm": None, "adt_sta_dd": None, "meft_div_no": "114", "gnl_nm_cd": "G1", "rec_uid": "rc1"},
                   {"mds_cd": "C2", "source": "permit", "code_format": "hira_product9", "in_hira": 0, "in_permit": 1, "in_mfds_any": 1,
                    "itm_nm": None, "mnf_entp_nm": None, "pay_tp_nm": None, "spc_gnl_tp_nm": None, "mx_cprc": None, "per_cuprc": None,
                    "nom_nm": None, "unit": None, "injc_pth_nm": None, "adt_sta_dd": None, "meft_div_no": None, "gnl_nm_cd": None, "rec_uid": None}],
    "claim_code_gnl": [{"mds_cd": "C1", "gnl_nm_cd": "G1", "code_class": "current_9", "link_status": "linked", "rec_uid": "rc1"}],
    "gnl_code": [{"gnl_nm_cd": "G1", "code_class": "current_9", "in_classification": 1, "in_price": 1, "n_components": 1, "n_price_rows": 1,
                  "link_status": "linked"},
                 {"gnl_nm_cd": "1234567A", "code_class": "legacy_8", "in_classification": 0, "in_price": 1, "n_components": 0, "n_price_rows": 1,
                  "link_status": "price_only_unlinked"}],
    "gnl_component": [{"rec_uid": "gc1", "gnl_nm_cd": "G1", "gnl_nm": "a", "iqty_txt": "1", "unit": "mg", "div_nm": None, "meft_div_no": None,
                       "fomn_tp_cd_nm": None, "injc_pth_cd_nm": None, "partition": "alpha", "dataset": "hira", "content_hash": "h", "dup_group": None}],
    "material": [{"mtral_code": "M1", "defined": 1, "names": ["가"], "n_defining_rows": 1, "referenced_by": {}},
                 {"mtral_code": "M2", "defined": 0, "names": ["나"], "n_defining_rows": 0, "referenced_by": {}}],
    "dur_ingredient": [{"ingr_code": "D1", "names": ["d1"], "datasets": ["dur_combination"]}, {"ingr_code": "D2", "names": ["d2"], "datasets": ["dur_combination"]}],
    "drug_class": [{"system": "mfds_class3", "code": "110", "labels": ["a"]}, {"system": "hira_meft3", "code": "110", "labels": ["b"]},
                   {"system": "mfds_class5", "code": "01100", "labels": ["c"]}],
    "atc_code": [{"code": "N02BE01", "level": "5", "status": "ok", "suspected_typo": None, "n_products": 1}],
    "product_atc": [{"item_seq": "100", "atc_code": "N02BE01", "rec_uids": ["u100"]}],
    "product_attr_variant": [{"item_seq": "300", "attr": "item_name", "value": "v1", "value_name_key": "v1", "datasets": ["a"], "rec_uids": ["x1"]},
                             {"item_seq": "300", "attr": "item_name", "value": "v2", "value_name_key": "v2", "datasets": ["b"], "rec_uids": ["x2"]}],
    "product_claim_code": [{"item_seq": "100", "mds_cd": "C1", "basis": "permit_detail.EDI_CODE", "in_hira": 1, "rec_uids": ["u100"]},
                           {"item_seq": "100", "mds_cd": "C1", "basis": "permit_list.EDI_CODE", "in_hira": 1, "rec_uids": ["l100"]},
                           {"item_seq": "200", "mds_cd": "C2", "basis": "permit_detail.EDI_CODE", "in_hira": 0, "rec_uids": ["u200"]}],
    "product_class": [{"item_seq": "100", "system": "mfds_class5", "code": "01100", "dataset": "permit_list", "rec_uids": ["l100"]},
                      {"item_seq": "100", "system": "mfds_class5", "code": "01100", "dataset": "dur_age", "rec_uids": ["a1"]},
                      {"item_seq": "100", "system": "mfds_class3", "code": "110", "dataset": "dur_product", "rec_uids": ["p1"]}],
    "product_dur_ingredient": [{"item_seq": "100", "ingr_code": "D1", "dataset": "dur_combination", "n_records": 2, "first_rec_uid": "c1"},
                               {"item_seq": "100", "ingr_code": "D1", "dataset": "dur_age", "n_records": 1, "first_rec_uid": "a1"}],
    "product_material": [{"item_seq": "100", "mtral_code": "M1", "role": "main", "basis": "permit_detail.MAIN_ITEM_INGR", "ord": 1, "label_raw": "가", "rec_uids": ["u100"]},
                         {"item_seq": "100", "mtral_code": "M1", "role": "listed", "basis": "permit_detail.INGR_NAME", "ord": 1, "label_raw": "가", "rec_uids": ["u100"]},
                         {"item_seq": "100", "mtral_code": "M2", "role": "listed", "basis": "permit_detail.INGR_NAME", "ord": 2, "label_raw": "나", "rec_uids": ["u100"]}],
    "product_source": [{"item_seq": "100", "dataset": "easy_drug", "rec_uid": "e100", "content_hash": "h"}],
    "unlinked": [{"kind": "item_not_in_permit", "code": "300", "dataset": "ingredient_detail", "reason": "r", "n_rows": 1},
                 {"kind": "material_not_defined", "code": "M2", "dataset": "permit_detail", "reason": "r", "n_rows": 1},
                 {"kind": "gnl_price_only", "code": "1234567A", "dataset": "hira_drug_price", "reason": "r", "n_rows": 1},
                 {"kind": "class_unmatched", "code": "hira_meft3:110", "dataset": "", "reason": "r", "n_rows": 1}],
    "dm_cooccurrence": [{"ingr_code": "D1", "mtral_code": "M1", "official": 0, "status": "unofficial_candidate", "basis": "b", "method": "m",
                         "datasets": ["dur_age"], "n_records": 1, "n_items": 1, "evidence_item_seqs": ["100"]}],
    "class_crosswalk_candidate": [{"mfds_system": "mfds_class3", "mfds_code": "110", "hira_code": "110", "basis": "b", "official": 0,
                                   "status": "unofficial_candidate", "method": "m"}],
}
N3 = {
    "dur_rule": [{"rule_id": "1", "dur_type": "combination", "type_name": ["병용금기"], "ingr_code": "D1", "mixture_ingr_code": "D2",
                  "prohbt_content": "경고", "remark": None, "content_hash": "ch", "notification_date": None, "single_content": 1, "n_rows": 1,
                  "n_ordered_product_pairs": 1, "ingr_names": [], "mirror_status": "exact", "reverse_rule_ids": ["2"], "pairs_only_here": 0,
                  "pairs_only_in_reverse": 0},
                 {"rule_id": "2", "dur_type": "combination", "type_name": ["병용금기"], "ingr_code": "D2", "mixture_ingr_code": "D1",
                  "prohbt_content": "경고", "remark": None, "content_hash": "ch", "notification_date": None, "single_content": 1, "n_rows": 1,
                  "n_ordered_product_pairs": 1, "ingr_names": [], "mirror_status": "exact", "reverse_rule_ids": ["1"], "pairs_only_here": 0,
                  "pairs_only_in_reverse": 0}],
    "dur_rule_reverse": [{"rule_id": "1", "reverse_rule_id": "2", "same_content": 1, "same_notification_date": 1, "pairs_only_here": 0,
                          "pairs_only_in_reverse": 0, "edge_mirror": "exact"},
                         {"rule_id": "2", "reverse_rule_id": "1", "same_content": 1, "same_notification_date": 1, "pairs_only_here": 0,
                          "pairs_only_in_reverse": 0, "edge_mirror": "exact"}],
    "dur_rule_same_ingr_pair": [],
    "dur_ingredient_edge": [{"ingr_min": "D1", "ingr_max": "D2", "content_hash": "ch", "rule_ids": ["1", "2"], "prohbt_content": "경고", "remark": None,
                             "notification_dates": [], "n_rows": 2}],
    "dur_product_pair": [{"item_a": "100", "item_b": "200", "rule_ids": ["1", "2"], "n_rules": 2, "n_ingr_pair_rules": 1, "prohbt_contents": ["경고", "경고2"],
                          "remarks": [""], "n_distinct_contents": 2, "n_distinct_remarks": 1, "n_distinct_content_remark": 2, "n_rows": 2,
                          "n_rows_a_to_b": 1, "n_rows_b_to_a": 1, "pair_mirror": "both_directions"}],
    "dur_item_flag": [{"rec_uid": "a1", "dur_type": "dur_age", "type_name": "특정연령대금기", "item_seq": "100", "ingr_code": "D1", "dur_seq": None,
                       "effect_name": None, "sers_name": None, "prohbt_content": "소아", "remark": None, "notification_date": None, "mix_type": "복합",
                       "mix_ingr": [{"code": "D9", "code_system": "D", "label": "x"}, {"code": "M1", "code_system": "M", "label": "가"}],
                       "mix_ingr_code_systems": ["D", "M"], "content_hash": "h", "dup_group": None},
                      {"rec_uid": "x1f", "dur_type": "dur_duplication", "type_name": "효능군중복", "item_seq": "200", "ingr_code": "D2", "dur_seq": "77",
                       "effect_name": "e", "sers_name": "s", "prohbt_content": None, "remark": None, "notification_date": None, "mix_type": "단일",
                       "mix_ingr": [], "mix_ingr_code_systems": [], "content_hash": "h2", "dup_group": None}],
    "dur_duplication_group": [{"dur_seq": "77", "effect_names": ["e"], "sers_names": ["s"], "prohbt_contents": [], "ingr_codes": ["D2"], "n_items": 1, "n_rows": 1}],
    "dur_product_type": [{"item_seq": "100", "type_code": "B", "type_name": "특정연령대금기", "rec_uid": "p1", "paired_by_position": 1},
                         {"item_seq": "100", "type_code": "I", "type_name": "첨가제주의", "rec_uid": "p2", "paired_by_position": 1}],
    "dur_type": [{"type_code": "B", "type_names": ["특정연령대금기"], "n_products": 1, "detail_datasets": ["dur_age"]},
                 {"type_code": "I", "type_names": ["첨가제주의"], "n_products": 1, "detail_datasets": []}],
    "recall_event": [{"event_id": "ev1", "domain": "drug", "item_seq": "200", "event_date": "2025-01-01", "event_date_field": "RECALL_COMMAND_DATE",
                      "mnfctur_no_items": ["L1"], "reason": "r", "n_rows": 2, "conflict": 1, "rec_uids": ["r1", "r2"]},
                     {"event_id": "ev2", "domain": "drug", "item_seq": "200", "event_date": "2025-02-01", "event_date_field": "RECALL_COMMAND_DATE",
                      "mnfctur_no_items": ["L2"], "reason": "r2", "n_rows": 1, "conflict": 0, "rec_uids": ["r3"]}],
    "recall_list_match": [{"rec_uid": "rl1", "domain": "drug", "item_seq": "200", "enfrc_yn": "Y", "status": "ambiguous", "detail_rec_uid": None,
                           "candidate_rec_uids": ["r1", "r2"]}],
    "recall_coverage": [{"dataset": "recall_drug_detail", "rows": 3, "min_date": "2025-01-01", "max_date": "2025-02-01", "rows_without_date": 0,
                         "min_open_end_date": None, "max_open_end_date": None, "note": "absence ≠ no recall"}],
    "status_observation": [{"subject_type": "product", "subject_id": "100", "kind": "permit", "value": "정상", "value_date": None, "source": "s",
                            "source_ref": "u100", "as_of": "snap"},
                           {"subject_type": "product", "subject_id": "200", "kind": "permit", "value": "취하", "value_date": "2020-01-01", "source": "s",
                            "source_ref": "u200", "as_of": "snap"},
                           {"subject_type": "claim_code", "subject_id": "C1", "kind": "reimbursement", "value": "삭제", "value_date": None, "source": "s",
                            "source_ref": "rc1", "as_of": "snap"}],
}


def write_tables(root, tables):
    d = os.path.join(root, "shard-0001", "tables"); os.makedirs(d)
    for t, rows in tables.items():
        with gzip.open(os.path.join(d, f"{t}.jsonl.gz"), "wt", encoding="utf-8") as fh:
            for r in rows:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")


class T(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.d = tempfile.mkdtemp(prefix="n4test-", dir=os.path.dirname(os.path.abspath(__file__)))
        n1, n2, n3 = (os.path.join(cls.d, x) for x in ("n1", "n2", "n3"))
        write_tables(n2, N2); write_tables(n3, N3)
        pdir = os.path.join(n1, "shard-0001", "permit_detail"); os.makedirs(pdir)
        with gzip.open(os.path.join(pdir, "part-00000.jsonl.gz"), "wt", encoding="utf-8") as fh:
            for i, pn in (("100", None), ("200", "x")):
                fh.write(json.dumps({"rec_uid": f"u{i}", "fields": {"ITEM_SEQ": {"value": i}, "EE_DOC_DATA": {"value": "x", "status": "ok"},
                                                                     "UD_DOC_DATA": {"value": "x", "status": "ok"}, "NB_DOC_DATA": {"value": None, "status": "empty"},
                                                                     "PN_DOC_DATA": {"value": pn, "status": "ok" if pn else "empty"}}}) + "\n")
        cls.out, cls.out2 = os.path.join(cls.d, "out"), os.path.join(cls.d, "out2")
        bn.kda_state = None
        args = ["--n1", n1, "--n2", n2, "--n3", n3, "--job-id", "t"]
        assert bn.main(args + ["--out", cls.out]) == 0
        assert bn.main(args + ["--out", cls.out2]) == 0
        G = os.path.join(cls.out, "graph")
        cls.nodes = {n["id"]: n for n in vn.jl(os.path.join(G, "nodes.jsonl.gz"))}
        cls.edges = list(vn.jl(os.path.join(G, "edges.jsonl.gz")))
        cls.unoff = list(vn.jl(os.path.join(G, "edges_unofficial.jsonl.gz")))
        cls.views = {v["item_seq"]: v for v in vn.jl(os.path.join(cls.out, "product_view.jsonl.gz"))}

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.d)

    def et(self, t):
        return [e for e in self.edges if e["type"] == t]

    def test_schema_consistency(self):
        self.assertEqual(set(bn.EDGE_TYPES), vn.OFFICIAL_TYPES)
        self.assertEqual(set(bn.UNOFFICIAL_TYPES), vn.UNOFFICIAL_TYPES)
        self.assertEqual(bn.N2_OFFICIAL, vn.N2_OFFICIAL)

    def test_unofficial_separated(self):
        self.assertTrue(all(e["official"] for e in self.edges))
        self.assertFalse([e for e in self.edges if e["type"].startswith("CANDIDATE_")])
        self.assertEqual(sorted(e["type"] for e in self.unoff), ["CANDIDATE_SAME_CLASS", "CANDIDATE_SAME_SUBSTANCE"])
        self.assertTrue(all(e["official"] is False for e in self.unoff))
        self.assertNotIn("CANDIDATE_", json.dumps(self.views, ensure_ascii=False))

    def test_grouped_edges_keep_all_bases(self):
        cc = self.et("HAS_CLAIM_CODE")
        self.assertEqual(len(cc), 2)
        e = [x for x in cc if x["src"] == "kda:Product:100"][0]
        self.assertEqual(e["props"]["bases"], ["permit_detail.EDI_CODE", "permit_list.EDI_CODE"])
        self.assertEqual(sorted(e["prov"]["rec_uids"]), ["l100", "u100"])
        cm = self.et("CONTAINS_MATERIAL")
        self.assertEqual(sorted((e["dst"], e["props"]["role"]) for e in cm),
                         [("kda:Material:M1", "listed"), ("kda:Material:M1", "main"), ("kda:Material:M2", "listed")])
        self.assertEqual(len({e["id"] for e in cm}), 3)
        self.assertEqual(len(self.et("IN_CLASS")), 2)
        self.assertEqual(self.et("HAS_DUR_INGREDIENT")[0]["props"]["n_records_by_dataset"], {"dur_age": 1, "dur_combination": 2})

    def test_codes_and_condition_codes(self):
        self.assertIn("kda:DurIngredient:D9", self.nodes)
        self.assertEqual(self.nodes["kda:DurIngredient:D9"]["props"]["source"], "dur_condition_only")
        fc = sorted((e["dst"], e["props"]["code_system"]) for e in self.et("FLAG_CONDITION"))
        self.assertEqual(fc, [("kda:DurIngredient:D9", "D"), ("kda:Material:M1", "M")])
        self.assertIn("kda:GenericCode:1234567A", self.nodes)                    # legacy code kept as written

    def test_unlinked_and_conflicts_kept(self):
        self.assertEqual(self.nodes["kda:Product:300"]["props"]["unlinked"][0]["kind"], "item_not_in_permit")
        self.assertEqual(self.nodes["kda:Material:M2"]["props"]["defined"], 0)
        self.assertEqual(self.nodes["kda:DrugClass:hira_meft3:110"]["props"]["unlinked"][0]["kind"], "class_unmatched")
        v = self.views["300"]
        self.assertIsNone(v["identity"]["item_name"])
        self.assertEqual([x["value"] for x in v["identity"]["attr_variants"]], ["v1", "v2"])
        self.assertEqual(self.nodes["kda:RecallEvent:ev1"]["props"]["conflict"], 1)
        self.assertNotIn("kda:Company:None", self.nodes)
        self.assertEqual(len(self.et("MADE_BY")), 2)

    def test_status_kinds_separate(self):
        p = self.nodes["kda:Product:200"]["props"]
        self.assertEqual(p["permit_status"]["value"], "취하")
        self.assertEqual(p["sale_suspension"], "no_source_data")
        self.assertNotIn("reimbursement_status", p)
        c1, c2 = self.nodes["kda:ClaimCode:C1"]["props"], self.nodes["kda:ClaimCode:C2"]["props"]
        self.assertEqual(c1["reimbursement_status"]["value"], "삭제")
        self.assertNotIn("permit_status", c1)
        self.assertEqual(c2["reimbursement_status_note"], "not_in_hira")
        v = self.views["100"]["status_summary"]
        self.assertEqual(v["permit"], "정상")                       # claim code 삭제 does not change the permit status
        self.assertEqual(v["reimbursement"], [{"mds_cd": "C1", "value": "삭제"}])
        self.assertEqual(self.views["300"]["status_summary"]["permit"], "not_in_permit")

    def test_multiple_rules_warnings_recalls(self):
        v = self.views["100"]["dur"]["combination"]
        self.assertEqual(v["rule_ids"], ["1", "2"]); self.assertEqual(v["prohbt_contents"], ["경고", "경고2"])
        self.assertEqual(v["n_partner_products"], 1)
        self.assertEqual(len(self.et("DUR_COMBINATION_WITH")), 1)
        self.assertFalse(self.et("DUR_COMBINATION_WITH")[0]["directed"])
        self.assertEqual([e["event_id"] for e in self.views["200"]["recalls"]["events"]], ["ev1", "ev2"])
        self.assertEqual(self.views["200"]["recalls"]["list_rows"][0]["status"], "ambiguous")
        self.assertEqual(len(self.et("IN_CATEGORY")), 2 + 2)       # two flags + two rules
        self.assertEqual(len(self.et("IN_GROUP")), 1)
        cats = {n["key"] for n in self.nodes.values() if n["type"] == "DurCategory"}
        self.assertEqual(cats, {"병용금기", "특정연령대금기", "효능군중복", "첨가제주의"})

    def test_documents(self):
        d = self.views["200"]["documents"]
        self.assertEqual((d["permit_detail"]["EE"], d["permit_detail"]["NB"], d["permit_detail"]["PN"]), (True, False, True))
        self.assertEqual(self.views["100"]["documents"]["easy_drug"], {"rec_uids": ["e100"]})
        self.assertIsNone(self.views["300"]["documents"]["permit_detail"])

    def test_edges_resolve_and_ids_stable(self):
        ids = set(self.nodes)
        self.assertFalse([e for e in self.edges + self.unoff if e["src"] not in ids or e["dst"] not in ids])
        self.assertEqual(len({e["id"] for e in self.edges}), len(self.edges))

    def test_deterministic(self):
        with open(os.path.join(self.out, "OUTPUT_MANIFEST.sha256")) as f1, open(os.path.join(self.out2, "OUTPUT_MANIFEST.sha256")) as f2:
            a, b = f1.read(), f2.read()
        self.assertEqual(a, b)
        self.assertIn("n4.sqlite", a)

    def test_restricted_path_refused(self):
        with self.assertRaises(SystemExit):
            bn.Tables("/x/k-drug-atlas-20261126-reference-hira-atc-01", "N-2", bn.N2_OFFICIAL)
        t = bn.Tables(os.path.join(self.d, "n2"), "N-3", {"dur_rule"})
        with self.assertRaises(SystemExit):
            t.rows("dm_cooccurrence")


if __name__ == "__main__":
    unittest.main()

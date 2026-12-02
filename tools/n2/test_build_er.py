"""Unit tests for build_er (stdlib unittest, synthetic mini N-1 run): python3 -I tools/n2/test_build_er.py"""
from __future__ import annotations

import gzip
import json
import os
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import build_er as be  # noqa: E402

N = [0]


def F(v, **extra):
    if v is None:
        return {"raw": None, "value": None, "status": "empty"}
    return {"raw": v if isinstance(v, str) else json.dumps(v), "value": v, "status": "ok", **extra}


def rec(ds, **fields):
    N[0] += 1
    return {"schema": "kda-norm/v1", "rec_uid": f"u{N[0]:05d}", "dataset": ds, "content_hash": f"h{N[0]}",
            "fields": {k: (v if isinstance(v, dict) and "status" in v else F(v)) for k, v in fields.items()},
            "_prov": {"raw_path": f"raw/{ds}/page_000001.json", "index": N[0]}}


def coded(*pairs):
    return {"raw": "x", "value": "x", "status": "ok", "items": [{"code": c, "label": l} for c, l in pairs]}


def edis(*codes):
    return {"raw": ",".join(codes), "value": ",".join(codes), "status": "ok", "items": list(codes)}


def fixture():
    R = {
        "permit_detail": [
            rec("permit_detail", ITEM_SEQ="200000001", ITEM_NAME="가정", ENTP_NAME="A제약", BIZRNO="1111111111",
                ITEM_PERMIT_DATE="2000-01-01", CANCEL_NAME="정상", EDI_CODE=edis("640000011"), ATC_CODE="N02BE01",
                MAIN_ITEM_INGR=coded(("M000001", "성분1")), INGR_NAME=coded(("M000001", "성분1"), ("M000009", "정제수")),
                REEXAM_DATE={"raw": "2021-01-01~2027-01-01,2021-01-01~2027-01-01", "status": "ok", "format": "range_list:x",
                             "value": [{"start": "2021-01-01", "end": "2027-01-01"}] * 2}),
            rec("permit_detail", ITEM_SEQ="200000002", ITEM_NAME="나정", ENTP_NAME="B제약", ATC_CODE={"raw": "RO5F", "value": "RO5F",
                "status": "format_unexpected", "suspected_typo": "letter_O_for_digit_0"}, EDI_CODE=edis("640000099")),
        ],
        "permit_list": [rec("permit_list", ITEM_SEQ="200000001", ITEM_NAME="가정", ENTP_NAME="A제약", EDI_CODE=edis("640000011"),
                            PRDUCT_TYPE={"raw": "[01140]해열", "value": {"code": "01140", "label": "해열"}, "status": "ok"}),
                        rec("permit_list", ITEM_SEQ="200000002", ITEM_NAME="나정", ENTP_NAME="B제약", EDI_CODE=edis("640000099"))],
        "ingredient_detail": [rec("ingredient_detail", ITEM_SEQ="200000001", PRDUCT="가정", ENTRPS="A제약", MTRAL_CODE="M000001",
                                  MTRAL_NM="성분1", QNT="500"),
                              rec("ingredient_detail", ITEM_SEQ="300000001", PRDUCT="원료X", ENTRPS="C", MTRAL_CODE="M000002"),
                              rec("ingredient_detail", ITEM_SEQ="300000001", PRDUCT="원료X(다른표기)", ENTRPS="C", MTRAL_CODE="M000003")],
        "pill_identification": [rec("pill_identification", ITEM_SEQ="200000001", ITEM_NAME="가 정", CLASS_NO="01140",
                                    EDI_CODE=edis("640000011"))],
        "easy_drug": [rec("easy_drug", itemSeq="200000001", itemName="가정")],
        "dur_product": [rec("dur_product", ITEM_SEQ="200000001", EDI_CODE=edis("640000011"),
                            CLASS_NO={"raw": "[114]해열", "value": {"code": "114", "label": "해열"}, "status": "ok"})],
        "dur_pregnancy": [rec("dur_pregnancy", ITEM_SEQ="200000001", INGR_CODE="D000001", MIX_TYPE="단일",
                              MAIN_INGR=coded(("M000001", "성분1")), CLASS_CODE="01140",
                              INGR_NAME=coded((None, "성분일")))],
        "dur_combination": [rec("dur_combination", ITEM_SEQ="200000001", INGR_CODE="D000001", MIX="단일",
                                MAIN_INGR=coded(("M000001", "성분1")), MIXTURE_ITEM_SEQ="200000002", MIXTURE_INGR_CODE="D000002",
                                MIXTURE_MAIN_INGR=coded(("M000004", "성분4")), CLASS_CODE="01140", MIXTURE_CLASS_CODE="02180")],
        "hira_drug_price": [rec("hira_drug_price", mdsCd="640000011", gnlNmCd="100101ATB", meftDivNo="114", payTpNm="급여"),
                            rec("hira_drug_price", mdsCd="650000000", gnlNmCd="A0093201", meftDivNo="999")],
        "hira_herbal_drug_price": [rec("hira_herbal_drug_price", mdsCd="A0001000", payTpNm="삭제")],
        "hira_ingredient_classification": [rec("hira_ingredient_classification", gnlNmCd="100101ATB", gnlNm="성분1",
                                               iqtyTxt="500", unit="mg", meftDivNo="114")],
        "hira_ingredient_classification_alpha": [rec("hira_ingredient_classification_alpha", gnlNmCd="A00301CCM", gnlNm="x",
                                                     meftDivNo="265")],
        "recall_drug_detail": [rec("recall_drug_detail", ITEM_SEQ="400000001", PRDUCT="마스크")],
        "recall_etc_detail": [rec("recall_etc_detail", ITEM_SEQ=None, PRDUCT="무번호")],
    }
    for ds in be.USED:
        R.setdefault(ds, [])
    for r in R["hira_drug_price"]:
        r["fields"]["gnlNmCd"]["code_class"] = "legacy_8" if r["fields"]["gnlNmCd"]["value"] == "A0093201" else "current_9"
    return R


def write_run(root, R):
    for i, (ds, rows) in enumerate(sorted(R.items()), 1):
        d = os.path.join(root, f"shard-{i:04d}", ds); os.makedirs(d)
        with gzip.open(os.path.join(d, "part-00000.jsonl.gz"), "wt", encoding="utf-8") as fh:
            for r in rows:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
        with gzip.open(os.path.join(d, "part-00001.jsonl.gz"), "wt") as fh:  # empty part (real data has these)
            pass


class BuildTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.inp = os.path.join(cls.tmp.name, "k-drug-atlas-20261127-n1-normalize-02")
        write_run(cls.inp, fixture())
        cls.outs = []
        for k in range(2):
            out = os.path.join(cls.tmp.name, f"out{k}")
            rc = be.main(["--input", cls.inp, "--out", out, "--job-id", f"t{k}"])
            cls.outs.append((rc, out))
        cls.rep = json.load(open(os.path.join(cls.outs[0][1], "reports", "n2_report.json")))
        cls.db = sqlite3.connect(os.path.join(cls.outs[0][1], "er.sqlite"))

    @classmethod
    def tearDownClass(cls):
        cls.db.close(); cls.tmp.cleanup()

    def q(self, sql, *a):
        return self.db.execute(sql, a).fetchall()

    def test_checks_pass(self):
        self.assertEqual(self.outs[0][0], 0)
        self.assertEqual(self.rep["foreign_key_violations"], 0)
        self.assertEqual(self.rep["integrity_check"], "ok")
        self.assertTrue(all(c["ok"] for c in self.rep["coverage"].values()), self.rep["coverage"])

    def test_reproducible(self):
        a = open(os.path.join(self.outs[0][1], "OUTPUT_MANIFEST.sha256")).read()
        b = open(os.path.join(self.outs[1][1], "OUTPUT_MANIFEST.sha256")).read()
        self.assertEqual(a.replace("er.sqlite", ""), b.replace("er.sqlite", ""))  # tables/ and reports identical
        r1 = json.load(open(os.path.join(self.outs[1][1], "reports", "n2_report.json")))
        self.assertEqual(self.rep["table_digests"], r1["table_digests"])

    def test_exact_links_only_no_padding(self):
        self.assertEqual(self.q("SELECT link_status, code_class FROM gnl_code WHERE gnl_nm_cd='A0093201'"),
                         [("price_only_unlinked", "legacy_8")])
        self.assertEqual(self.q("SELECT kind FROM unlinked WHERE code='A0093201'"), [("gnl_price_only",)])
        self.assertEqual(self.q("SELECT in_hira, source FROM claim_code WHERE mds_cd='640000099'"), [("0", "mfds_reference_only")])
        self.assertEqual(len(self.q("SELECT * FROM product_claim_code WHERE item_seq='200000001'")), 4)  # 4 bases, 1 code

    def test_products_and_categories(self):
        cats = dict(self.q("SELECT item_seq, product_category FROM product"))
        self.assertEqual(cats, {"200000001": "in_permit", "200000002": "in_permit", "300000001": "ingredient_detail_only",
                                "400000001": "recall_only"})
        self.assertEqual(self.q("SELECT kind FROM unlinked WHERE kind='record_without_item_seq'"), [("record_without_item_seq",)])

    def test_conflict_not_resolved(self):
        row = self.q("SELECT item_name, conflict_attrs FROM product WHERE item_seq='300000001'")[0]
        self.assertIsNone(row[0]); self.assertIn("item_name", json.loads(row[1]))
        self.assertEqual(len(self.q("SELECT * FROM product_attr_variant WHERE item_seq='300000001' AND attr='item_name'")), 2)
        # cross-source spelling difference kept as a variant, canonical value from permit_detail
        self.assertEqual(self.q("SELECT item_name FROM product WHERE item_seq='200000001'"), [("가정",)])
        self.assertEqual(len(self.q("SELECT * FROM product_attr_variant WHERE item_seq='200000001' AND attr='item_name'")), 2)

    def test_reexam_and_atc(self):
        r = self.q("SELECT reexam_status, reexam_periods FROM product WHERE item_seq='200000001'")[0]
        self.assertEqual(r[0], "ok"); self.assertEqual(len(json.loads(r[1])), 2)  # duplicates kept
        self.assertEqual(self.q("SELECT code, suspected_typo FROM atc_code WHERE code='RO5F'"), [("RO5F", "letter_O_for_digit_0")])
        self.assertEqual(self.q("SELECT level FROM atc_code WHERE code='N02BE01'"), [("5",)])

    def test_unofficial_tables(self):
        dm = self.q("SELECT ingr_code, mtral_code, official, status FROM dm_cooccurrence")
        self.assertEqual(dm, [("D000001", "M000001", "0", "unofficial_candidate")])
        cw = dict((r[0], r[1:]) for r in self.q("SELECT mfds_code, hira_code, official, status FROM class_crosswalk_candidate"))
        self.assertEqual(cw["01140"], ("114", "0", "unofficial_candidate"))
        self.assertEqual(cw["02180"], (None, "0", "unmatched"))
        self.assertEqual(cw["114"], ("114", "0", "unofficial_candidate"))

    def test_dur_membership_and_materials(self):
        self.assertEqual(sorted(self.q("SELECT item_seq, ingr_code, dataset FROM product_dur_ingredient")),
                         [("200000001", "D000001", "dur_combination"), ("200000001", "D000001", "dur_pregnancy"),
                          ("200000002", "D000002", "dur_combination:mixture")])
        self.assertEqual(self.q("SELECT defined FROM material WHERE mtral_code='M000004'"), [("0",)])
        self.assertEqual(self.q("SELECT kind FROM unlinked WHERE code='M000004'"), [("material_not_defined",)])

    def test_plan_lists_exactly_the_schema_tables(self):
        import re
        plan = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "docs", "data-audit", "2026-11-27", "N2_PLAN.md")
        s = open(plan, encoding="utf-8").read()
        sec = s[s.index("**테이블 21개**"):s.index("- `product_category`는")]
        self.assertEqual(sorted(re.findall(r"^\|[^|]*\| `([a-z_]+)` \|", sec, re.M)), sorted(be.SCHEMA))

    def test_atc_reference_guard(self):
        with self.assertRaises(SystemExit):
            be.Inputs("/x/k-drug-atlas-20261126-reference-hira-atc-01")
        opened = json.load(open(os.path.join(self.outs[0][1], "reports", "inputs_opened.json")))
        self.assertEqual(opened["forbidden_paths_opened"], [])


if __name__ == "__main__":
    unittest.main()

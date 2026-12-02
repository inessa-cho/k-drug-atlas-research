"""Unit tests for build_n3 (stdlib unittest, synthetic inputs): python3 -I tools/n3/test_build_n3.py"""
from __future__ import annotations

import gzip
import json
import os
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import build_n3 as bn  # noqa: E402

N = [0]


def F(v, **kw):
    if v is None:
        return {"raw": None, "value": None, "status": "empty"}
    return {"raw": v if isinstance(v, str) else json.dumps(v), "value": v, "status": "ok", **kw}


def rec(ds, **fields):
    N[0] += 1
    fs = {k: (v if isinstance(v, dict) and "status" in v else F(v)) for k, v in fields.items()}
    return {"rec_uid": f"u{N[0]:05d}", "dataset": ds, "content_hash": json.dumps(sorted((k, str(v.get("raw"))) for k, v in fs.items()))[:40],
            "fields": fs, "_prov": {"raw_path": "x", "index": 0}}


def lst(*items, coded_=False):
    return {"raw": ",".join(str(i) for i in items), "value": "x", "status": "ok",
            "items": [{"code": c, "label": l} for c, l in items] if coded_ else list(items)}


def combo(seq, a, b, ia, ib, content="횡문근융해증", remark=None, name="이트라코나졸"):
    return rec("dur_combination", DUR_SEQ=seq, MIXTURE_DUR_SEQ=seq, ITEM_SEQ=a, MIXTURE_ITEM_SEQ=b, INGR_CODE=ia, MIXTURE_INGR_CODE=ib,
               PROHBT_CONTENT=content, REMARK=remark, NOTIFICATION_DATE="2009-03-03", TYPE_NAME="병용금기", INGR_KOR_NAME=name,
               MIX="단일", MIXTURE_MIX="단일")


def fixture():
    R = {ds: [] for ds in ["dur_combination", "dur_product", "permit_detail", "pill_identification"] + bn.DUR_SINGLE
         + list(bn.RECALL_DETAIL) + list(bn.RECALL_LIST)}
    # rule 1 (D1->D2) and its exact reverse rule 2; product pair (P1, P2)
    R["dur_combination"] += [combo("1", "P1", "P2", "D1", "D2"), combo("2", "P2", "P1", "D2", "D1"),
                             combo("1", "P1", "P2", "D1", "D2", name="이트라코나졸염")]          # name-variant duplicate
    # rule 3 (D1->D3) has pairs P1-P3 and P1-P4; reverse rule 4 only P3-P1  -> partial
    R["dur_combination"] += [combo("3", "P1", "P3", "D1", "D3", content="QT연장"), combo("3", "P1", "P4", "D1", "D3", content="QT연장"),
                             combo("4", "P3", "P1", "D3", "D1", content="QT연장"), combo("4", "P4", "P1", "D3", "D1", content="QT연장"),
                             combo("4", "P5", "P1", "D3", "D1", content="QT연장")]
    # second ingredient-pair rule on the same product pair (P1,P2) with another warning -> 2 contents
    R["dur_combination"] += [combo("5", "P1", "P2", "D4", "D2", content="출혈위험", remark="고용량"),
                             combo("6", "P2", "P1", "D2", "D4", content="출혈위험", remark="고용량")]
    R["dur_elderly"].append(rec("dur_elderly", ITEM_SEQ="P1", INGR_CODE="D1", TYPE_NAME="노인주의",
                                MIX_INGR=lst(("M000001", "디아제팜"), coded_=True)))
    R["dur_pregnancy"].append(rec("dur_pregnancy", ITEM_SEQ="P2", INGR_CODE="D2", TYPE_NAME="임부금기",
                                  MIX_INGR=lst(("D000009", "바제독시펜"), coded_=True), PROHBT_CONTENT="기형"))
    R["dur_extended_release"].append(rec("dur_extended_release", ITEM_SEQ="P1", TYPE_NAME="분할주의", PROHBT_CONTENT="분할불가"))
    R["dur_duplication"] += [rec("dur_duplication", ITEM_SEQ="P1", INGR_CODE="D1", DUR_SEQ="2463", EFFECT_NAME="해열진통소염제",
                                 SERS_NAME="NSAID", TYPE_NAME="효능군중복"),
                             rec("dur_duplication", ITEM_SEQ="P2", INGR_CODE="D2", DUR_SEQ="2463", EFFECT_NAME="해열진통소염제",
                                 SERS_NAME="NSAID", TYPE_NAME="효능군중복")]
    R["dur_product"].append(rec("dur_product", ITEM_SEQ="P1", TYPE_CODE=lst("A", "B"), TYPE_NAME="병용금기,노인주의",
                                BAR_CODE=lst("880001")))
    R["dur_product"].append(rec("dur_product", ITEM_SEQ="P2", TYPE_CODE=lst("A", "C"), TYPE_NAME="병용금기,첨가제주의"))
    R["permit_detail"].append(rec("permit_detail", ITEM_SEQ="P2", BAR_CODE=lst("880002")))
    d = dict(ITEM_SEQ="P1", ENTRPS="A", BIZRNO="1", PRDUCT="가정", RTRVL_RESN="품질부적합", STD_CD=lst("880001"))
    R["recall_drug_detail"] += [rec("recall_drug_detail", RECALL_COMMAND_DATE="2025-01-01", MNFCTUR_NO=lst("L1"), OPEN_END_DATE="2028-01-01", **d),
                                rec("recall_drug_detail", RECALL_COMMAND_DATE="2026-01-01", MNFCTUR_NO=lst("L2"), RM="판매중지 조치", **d),
                                rec("recall_drug_detail", RECALL_COMMAND_DATE="2026-01-01", MNFCTUR_NO=lst("L3"), RM="x", **d)]
    R["recall_drug_list"] += [rec("recall_drug_list", RECALL_COMMAND_DATE="2025-01-01", ENFRC_YN="N", **d),
                              rec("recall_drug_list", RECALL_COMMAND_DATE="2026-01-01", ENFRC_YN="Y", **d)]
    R["recall_etc_detail"].append(rec("recall_etc_detail", ITEM_SEQ="Q1", RTRVL_CMMND_DT=None, PRDUCT="마스크", ENTRPS="B", BIZRNO="2"))
    R["recall_etc_list"].append(rec("recall_etc_list", RTRVL_CMMND_DT=None, PRDUCT="마스크", ENTRPS="B", BIZRNO="2"))
    return R


def write_n1(root, R):
    for i, (ds, rs) in enumerate(sorted(R.items()), 1):
        d = os.path.join(root, f"shard-{i:04d}", ds); os.makedirs(d)
        with gzip.open(os.path.join(d, "part-00000.jsonl.gz"), "wt", encoding="utf-8") as fh:
            for r in rs:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")


def write_n2(path):
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE product (item_seq TEXT, product_category TEXT, cancel_name TEXT, cancel_date TEXT, canonical_source TEXT, canonical_rec_uids TEXT)")
    for p in ("P1", "P2", "P3", "P4", "P5"):
        db.execute("INSERT INTO product VALUES (?,?,?,?,?,?)", (p, "in_permit", "정상", None, "permit_detail", json.dumps([f"r{p}"])))
    db.execute("INSERT INTO product VALUES ('Q1','recall_only',NULL,NULL,'recall_etc_detail','[]')")
    db.execute("CREATE TABLE claim_code (mds_cd TEXT, source TEXT, pay_tp_nm TEXT, rec_uid TEXT, in_hira TEXT)")
    db.executemany("INSERT INTO claim_code VALUES (?,?,?,?,?)", [("640000011", "hira_drug_price", "삭제", "c1", "1"),
                                                                ("640000012", "hira_drug_price", "급여정지", "c2", "1"),
                                                                ("640000099", "mfds_reference_only", None, None, "0")])
    db.execute("CREATE TABLE dur_ingredient (ingr_code TEXT)")
    db.executemany("INSERT INTO dur_ingredient VALUES (?)", [(x,) for x in ("D1", "D2", "D3", "D4")])
    db.execute("CREATE TABLE material (mtral_code TEXT)"); db.execute("INSERT INTO material VALUES ('M000001')")
    db.execute("CREATE TABLE dm_cooccurrence (x TEXT)")
    db.commit(); db.close()


class N3Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.n1 = os.path.join(cls.tmp.name, "n1"); write_n1(cls.n1, fixture())
        cls.n2 = os.path.join(cls.tmp.name, "er.sqlite"); write_n2(cls.n2)
        cls.outs = []
        for k in range(2):
            out = os.path.join(cls.tmp.name, f"out{k}")
            cls.outs.append((bn.main(["--n1", cls.n1, "--n2-db", cls.n2, "--out", out, "--job-id", f"t{k}"]), out))
        cls.db = sqlite3.connect(os.path.join(cls.outs[0][1], "n3.sqlite"))
        with open(os.path.join(cls.outs[0][1], "reports", "n3_report.json")) as fh:
            cls.rep = json.load(fh)

    @classmethod
    def tearDownClass(cls):
        cls.db.close(); cls.tmp.cleanup()

    def q(self, sql, *a):
        return self.db.execute(sql, a).fetchall()

    def test_checks_and_repro(self):
        self.assertEqual(self.outs[0][0], 0)
        self.assertEqual((self.rep["foreign_key_violations"], self.rep["integrity_check"]), (0, "ok"))
        with open(os.path.join(self.outs[1][1], "reports", "n3_report.json")) as fh:
            self.assertEqual(self.rep["table_digests"], json.load(fh)["table_digests"])

    def test_mix_codes_reported_not_fatal(self):
        miss = self.rep["summary"]["references_missing_in_n2"]
        self.assertEqual(miss.get("flag_mix_D"), 1)              # D000009 only appears inside MIX_INGR
        self.assertEqual(miss.get("combination_item", 0) + miss.get("flag_item", 0), 0)

    def test_rows_kept_one_to_one(self):
        self.assertEqual(self.q("SELECT COUNT(*) FROM dur_combination_row")[0][0], 10)
        nv = self.q("SELECT COUNT(*) FROM dur_combination_row WHERE name_variant_group IS NOT NULL")[0][0]
        self.assertEqual(nv, 2)                                   # both rows of the variant group kept

    def test_mirror_status(self):
        st = dict(self.q("SELECT rule_id, mirror_status FROM dur_rule"))
        self.assertEqual((st["1"], st["2"]), ("exact", "exact"))
        self.assertEqual(st["3"], "partial")                      # rule 4 also has P5-P1: not filled into rule 3
        self.assertEqual(self.q("SELECT pairs_only_in_reverse FROM dur_rule WHERE rule_id='3'"), [("1",)])

    def test_pair_lists_all_rules_and_warnings(self):
        r = self.q("SELECT rule_ids, n_ingr_pair_rules, prohbt_contents, n_distinct_contents, pair_mirror FROM dur_product_pair "
                   "WHERE item_a='P1' AND item_b='P2'")[0]
        self.assertEqual(json.loads(r[0]), ["1", "2", "5", "6"])
        self.assertEqual(r[1], "2"); self.assertEqual(json.loads(r[2]), ["출혈위험", "횡문근융해증"]); self.assertEqual(r[3], "2")
        self.assertEqual(r[4], "both_directions")
        self.assertEqual(self.q("SELECT pair_mirror FROM dur_product_pair WHERE item_a='P1' AND item_b='P5'"), [("one_direction",)])

    def test_flags_keep_code_systems(self):
        el = self.q("SELECT mix_ingr_code_systems FROM dur_item_flag WHERE dur_type='dur_elderly'")[0][0]
        self.assertEqual(json.loads(el), ["M"])
        self.assertEqual(json.loads(self.q("SELECT mix_ingr_code_systems FROM dur_item_flag WHERE dur_type='dur_pregnancy'")[0][0]), ["D"])
        self.assertEqual(self.q("SELECT n_items FROM dur_duplication_group WHERE dur_seq='2463'"), [("2",)])

    def test_dur_types(self):
        t = dict(self.q("SELECT type_code, detail_datasets FROM dur_type"))
        self.assertEqual(json.loads(t["A"]), ["dur_combination"]); self.assertEqual(json.loads(t["B"]), ["dur_elderly"])
        self.assertEqual(json.loads(t["C"]), [])                  # 첨가제주의: no detail dataset

    def test_recall_events_and_matching(self):
        self.assertEqual(self.q("SELECT COUNT(*) FROM recall_event WHERE item_seq='P1'")[0][0], 3)
        m = dict(self.q("SELECT enfrc_yn, status FROM recall_list_match WHERE domain='drug'"))
        self.assertEqual(m, {"N": "matched", "Y": "ambiguous"})   # two detail rows share the 2026 key -> not chosen
        self.assertEqual(self.q("SELECT SUM(reason_mentions_sale_suspension) FROM recall_row")[0][0], 1)
        self.assertEqual(self.q("SELECT DISTINCT status, consistent FROM recall_std_cd_link"), [("matched", "1")])
        self.assertEqual(self.q("SELECT status FROM recall_list_match WHERE domain='etc'"), [("matched",)])

    def test_status_kinds_separate(self):
        k = dict(self.q("SELECT kind, COUNT(*) FROM status_observation GROUP BY kind"))
        self.assertEqual(k, {"permit": 5, "recall_event": 4, "reimbursement": 2})
        self.assertEqual(self.q("SELECT value FROM status_observation WHERE subject_id='640000012'"), [("급여정지",)])

    def test_unofficial_n2_tables_refused(self):
        n2 = bn.N2(self.n2)
        with self.assertRaises(SystemExit):
            n2.q("dm_cooccurrence", "x")
        with open(os.path.join(self.outs[0][1], "reports", "inputs_opened.json")) as fh:
            self.assertTrue(set(json.load(fh)["n2_tables_read"]) <= bn.N2_ALLOWED)


if __name__ == "__main__":
    unittest.main()

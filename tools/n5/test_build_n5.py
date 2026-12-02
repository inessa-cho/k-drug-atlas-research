#!/usr/bin/env python3
"""Unit tests for N-5 (n5_core, build_n5, verify_n5) on tiny synthetic inputs (no real data)."""
import contextlib
import gzip
import io
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import build_n5 as bn  # noqa: E402
import n5_core as c  # noqa: E402
import verify_n5 as vn  # noqa: E402

LONG = ("가나다라마바사 " * 70 + "투여한다. ") * 3 + "1) 첫째 항목 " + "아" * 300


def para(t, raw=None, tables=None, html=False):
    p = {"text": t, "raw_text": raw if raw is not None else t, "attrs": {}}
    if tables:
        p["tables"] = tables
    if html:
        p["html"] = True
    return p


def permit(rec, item):
    nb = {"type": "NB", "title": "사용상의주의사항", "sections": [
        {"title": "(주사제)", "articles": [
            {"title": "1. 경고", "paragraphs": [para("짧은 경고"), para(LONG), para("")]},
            {"title": "<sup>2.</sup> 이상반응", "paragraphs": [para("ㄱ" * 600), para("ㄴ" * 600, raw="<p>" + "ㄴ" * 600 + "</p>", html=True),
                                                         para("표", tables=[[["머리1", "머리2"], ["a", "b" * 990], ["c", "d"]]])]},
            {"title": "3. 비타민 B<sub>1</sub> 결핍증&nbsp;치료", "paragraphs": []},
            {"title": "  ", "paragraphs": []}]},
        {"title": "< 특정 >", "articles": []}]}
    ee = {"type": "EE", "title": "효능효과", "sections": [{"title": "", "articles": [{"title": "", "paragraphs": [para("두통")]}]}]}
    ud = {"type": "UD", "title": "용법용량", "sections": [{"title": "", "articles": [{"title": "1회 1정", "paragraphs": []}]}]}
    return {"rec_uid": rec, "_prov": {}, "fields": {"ITEM_SEQ": {"value": item}, "EE_DOC_DATA": {"value": ee, "status": "ok", "text_check": True},
                                                    "NB_DOC_DATA": {"value": nb, "status": "ok", "text_check": True},
                                                    "UD_DOC_DATA": {"value": ud if rec == "r1" else None, "status": "ok"}}}


class T(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.d = tempfile.mkdtemp(prefix="n5test-", dir=os.path.dirname(os.path.abspath(__file__)))
        n1, n3 = os.path.join(cls.d, "n1"), os.path.join(cls.d, "n3")
        for ds, recs in (("permit_detail", [permit("r1", "100"), permit("r2", "200")]),
                         ("easy_drug", [{"rec_uid": "e1", "fields": {"itemSeq": {"value": "100"}, "efcyQesitm": {"value": "두통에 씁니다."},
                                                                     "seQesitm": {"value": None}}}])):
            p = os.path.join(n1, "shard-0001", ds); os.makedirs(p)
            with gzip.open(os.path.join(p, "part-00000.jsonl.gz"), "wt", encoding="utf-8") as fh:
                for r in recs:
                    fh.write(json.dumps(r, ensure_ascii=False) + "\n")
        tables = {"dur_rule": [{"rule_id": "1", "prohbt_content": "경고A", "remark": None}, {"rule_id": "2", "prohbt_content": "경고A", "remark": ""}],
                  "dur_item_flag": [{"rec_uid": "f1", "prohbt_content": "경고A", "remark": "비고"}],
                  "recall_row": [{"rec_uid": "x1", "reason": "회수 사유"}]}
        td = os.path.join(n3, "shard-0001", "tables"); os.makedirs(td)
        cls.n3db = os.path.join(n3, "n3.sqlite"); db = sqlite3.connect(cls.n3db)
        for t, rows in tables.items():
            with gzip.open(os.path.join(td, f"{t}.jsonl.gz"), "wt", encoding="utf-8") as fh:
                for r in rows:
                    fh.write(json.dumps(r, ensure_ascii=False) + "\n")
            cols = list(rows[0]); db.execute(f"CREATE TABLE {t} ({', '.join(cols)})")
            db.executemany(f"INSERT INTO {t} VALUES ({', '.join('?' for _ in cols)})", [[r[k] for k in cols] for r in rows])
        db.commit(); db.close()
        cls.n1, cls.out, cls.out2 = n1, os.path.join(cls.d, "out"), os.path.join(cls.d, "out2")
        bn.kda_state = None
        args = ["--n1", n1, "--n3", n3, "--job-id", "t"]
        with contextlib.redirect_stdout(io.StringIO()):
            assert bn.main(args + ["--out", cls.out, "--workers", "1"]) == 0
            assert bn.main(args + ["--out", cls.out2, "--workers", "2"]) == 0
        J = lambda *p: list(vn.jl(os.path.join(cls.out, *p)))  # noqa: E731
        cls.docs, cls.units, cls.chunks = J("extract", "doc.jsonl.gz"), J("extract", "doc_unit.jsonl.gz"), J("chunks", "chunk.jsonl.gz")
        cls.ctext = {r["text_id"]: r["text"] for r in J("chunks", "chunk_text.jsonl.gz")}
        cls.links = J("extract", "doc_link.jsonl.gz")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.d)

    def test_split_long_exact_cover(self):
        sp = c.split_long(LONG, 1000)
        self.assertEqual("".join(LONG[s:e] for s, e, _ in sp), LONG)
        self.assertTrue(all(e - s <= 1000 for s, e, _ in sp))
        self.assertFalse(any(h for _, _, h in sp))
        self.assertEqual([h for _, _, h in c.split_long("가" * 2500, 1000)], [True, True, False])

    def test_docs_and_paths(self):
        types = sorted(d["doc_type"] for d in self.docs)
        self.assertEqual(types.count("NB"), 2); self.assertEqual(types.count("EE"), 2); self.assertEqual(types.count("UD"), 1)
        self.assertIn("easy:efcyQesitm", types); self.assertNotIn("easy:seQesitm", types)
        u = [x for x in self.units if x["article_title_raw"] == "<sup>2.</sup> 이상반응"][0]
        self.assertEqual((u["heading_norm"], u["section_title_raw"], u["section_no"], u["article_no"]), ("이상반응", "(주사제)", 1, 2))
        self.assertTrue(any(x["raw_text_hash"] for x in self.units))

    def test_heading_units(self):
        h = [x for x in self.units if x["kind"] == "heading"]
        self.assertEqual(len(h), 2 * 2 + 1)                             # per NB: article + section; UD title-only article
        a = [x for x in h if x["article_title_raw"] and x["article_title_raw"].startswith("3.")][0]
        self.assertEqual((a["section_no"], a["article_no"], a["para_no"], a["html"]), (1, 3, None, True))
        uh = {r["text_hash"]: r["text"] for r in vn.jl(os.path.join(self.out, "extract", "unit_text.jsonl.gz"))}
        self.assertEqual(uh[a["text_hash"]], "3. 비타민 B_1 결핍증\xa0치료")
        self.assertEqual(uh[a["raw_text_hash"]], "3. 비타민 B<sub>1</sub> 결핍증&nbsp;치료")
        sec = [x for x in h if x["section_title_raw"] == "< 특정 >"][0]
        self.assertEqual((sec["article_no"], uh[sec["text_hash"]], sec["raw_text_hash"]), (None, "< 특정 >", None))
        self.assertFalse(any(x["article_title_raw"] == "  " for x in self.units))   # blank title: no unit
        ud = [x for x in self.chunks if x["doc_type"] == "UD"]
        self.assertEqual([self.ctext[x["text_id"]] for x in ud], ["1회 1정"])
        nb = sorted([x for x in self.chunks if x["doc_type"] == "NB" and x["item_seq"] == "100"], key=lambda x: x["ord"])
        self.assertEqual([self.ctext[x["text_id"]] for x in nb[-2:]], ["3. 비타민 B_1 결핍증\xa0치료", "< 특정 >"])

    def test_chunks(self):
        nb = [x for x in self.chunks if x["doc_type"] == "NB" and x["item_seq"] == "100"]
        kinds = [x["kind"] for x in sorted(nb, key=lambda x: x["ord"])]
        self.assertEqual(kinds.count("table"), 3)                       # header alone, oversized row alone, header repeated + last row
        self.assertIn("split", kinds)
        self.assertTrue(all(x["n_chars"] <= 1000 for x in self.chunks))
        self.assertEqual(nb[0]["section_title_raw"], "(주사제)")

    def test_content_addressed_text(self):
        a = [x["text_id"] for x in sorted(self.chunks, key=lambda x: x["ord"]) if x["item_seq"] == "100" and x["doc_type"] == "NB"]
        b = [x["text_id"] for x in sorted(self.chunks, key=lambda x: x["ord"]) if x["item_seq"] == "200" and x["doc_type"] == "NB"]
        self.assertEqual(a, b)                                          # same document text -> same text ids
        self.assertEqual(len({x["chunk_id"] for x in self.chunks}), len(self.chunks))
        self.assertEqual(len(self.ctext), len(set(x["text_id"] for x in self.chunks)))

    def test_short_texts_many_to_many(self):
        d = [x for x in self.docs if x["doc_type"] == "dur_rule_content"]
        self.assertEqual(len(d), 1)                                     # "경고A" once for the two rules
        self.assertEqual(len([l for l in self.links if l["doc_uid"] == d[0]["doc_uid"]]), 2)
        self.assertEqual(len([x for x in self.docs if x["doc_type"] == "dur_rule_remark"]), 0)   # None and "" skipped
        self.assertEqual(len(self.links), 5)

    def test_workers_deterministic(self):
        with open(os.path.join(self.out, "OUTPUT_MANIFEST.sha256")) as f1, open(os.path.join(self.out2, "OUTPUT_MANIFEST.sha256")) as f2:
            self.assertEqual(f1.read(), f2.read())

    def test_verifier(self):
        argv = sys.argv
        sys.argv = ["v", "--out", self.out, "--n1", self.n1, "--n3-db", self.n3db, "--repro", self.out2, "--sample-every", "1000000"]
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                vn.main()
        finally:
            sys.argv = argv
        r = json.loads(buf.getvalue())
        for k in ("V2_counts", "V3_text_preserved", "V4_boundaries", "V5_ids", "V7_reproducibility", "V8_inputs"):
            self.assertTrue(r[k]["ok"], (k, r[k]))
        self.assertEqual(r["V4_boundaries"]["blank_units_uncovered"], 2)
        self.assertEqual((r["V3_text_preserved"]["heading_units_expected"], r["V3_text_preserved"]["heading_units_bad"]), (5, 0))
        self.assertTrue(r["V6_provenance"]["n1_docs_traced_to_raw"][1] == 0 or r["V6_provenance"]["ok"])

    def test_restricted(self):
        with self.assertRaises(SystemExit):
            c.read_part("/x/k-drug-atlas-20261126-reference-hira-atc-01/a.jsonl.gz")


if __name__ == "__main__":
    unittest.main()

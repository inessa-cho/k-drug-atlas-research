#!/usr/bin/env python3
"""E3 helper tests (stdlib): section categories, product name forms, V1 input rule, BM25 ranking, gold draft file."""
import csv
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import e3_lib as L  # noqa: E402
from e3_build import BM25, bigrams  # noqa: E402


class T(unittest.TestCase):
    def test_section_cat(self):
        self.assertEqual(L.section_cat("NB", "이상반응", None, None), "adverse")
        self.assertEqual(L.section_cat("NB", "보관 및 취급상의 주의사항", None, None), "storage")
        self.assertEqual(L.section_cat("NB", "일반적 주의사항", None, None), "general")
        self.assertEqual(L.section_cat("NB", "이 약을 복용하는 동안 다음의 약을 복용하지 말 것.", None, None), "interaction")
        self.assertEqual(L.section_cat("NB", "임부 및 수유부에 대한 투여", None, None), "pregnancy")
        self.assertEqual(L.section_cat("NB", "다음 환자에는 투여하지 말 것.", None, None), "contraindication")
        self.assertEqual(L.section_cat("NB", "다음 환자에는 신중히 투여할 것", None, None), "caution")
        self.assertEqual(L.section_cat("easy:seQesitm", "seQesitm", None, None), "adverse")
        self.assertEqual(L.section_cat("UD", None, None, None), "dosage")
        self.assertEqual(L.section_cat("recall_reason", None, None, None), "recall")

    def test_names(self):
        self.assertEqual(L.short_name("중외5%포도당생리식염액(수출명:5%DextroseinnormalsalineInj.)"), "중외5%포도당생리식염액")
        self.assertEqual(L.base_name("타이레놀정500밀리그람(아세트아미노펜)"), "타이레놀")

    def test_v1_rule(self):
        self.assertEqual(L.build_input("본문", ["", "4. 이상반응"]), "4. 이상반응\n본문")
        self.assertEqual(L.build_input("본문", ["A", "A"]), "A\n본문")
        self.assertEqual(L.build_input("본문", []), "본문")

    def test_form(self):
        self.assertEqual(L.form_of("한림도네페질정5밀리그램(도네페질염산염수화물)", set()), "oral_solid")
        self.assertEqual(L.form_of("젤자닉정5밀리그램", set()), "oral_solid")
        self.assertEqual(L.form_of("나프젠크림(나프티핀염산염)", set()), "topical")
        self.assertEqual(L.form_of("프로산0.15%점안액(히알루론산나트륨)", set()), "eye")
        self.assertEqual(L.form_of("나조큐어나잘스프레이(모메타손푸로에이트)", set()), "nasal")
        self.assertEqual(L.form_of("케트로민주(케토롤락트로메타민염)", set()), "injection")
        self.assertEqual(L.form_of("성광알파헥시딘가글액", {"C"}), "topical")
        self.assertEqual(L.form_of("알레린액(레보세티리진염산염)", {"A"}), "oral_solid")   # oral; verb is the same
        self.assertEqual(L.form_of("아이봉씨세안액", set()), "eye")

    def test_josa(self):
        from e3_queries import josa
        self.assertEqual(josa("체증환", ("은", "는")), "은")
        self.assertEqual(josa("세코라시럽", ("을", "를")), "을")
        self.assertEqual(josa("부루펜정400", ("은", "는")), "은")
        self.assertEqual(josa("디노타", ("은", "는")), "는")
        self.assertEqual(josa("마하펜정500밀리그램(아세트아미노펜)", ("과", "와")), "과")

    def test_bm25(self):
        docs = {"d1": "아세트아미노펜 이상반응 간손상", "d2": "이부프로펜 위장출혈", "d3": "아세트아미노펜 용법 용량"}
        q = "아세트아미노펜 부작용 간손상"
        bm = BM25(docs, set(bigrams(q)))
        r = bm.search(q, 3)
        self.assertEqual(r[0][0], "d1")
        self.assertNotIn("d1", [d for d, _ in bm.search(q, 3, exclude={"d1"})])

    def test_gold_drafts(self):
        rows = list(csv.DictReader(open(os.path.join(HERE, "gold_drafts_v1.tsv")), delimiter="\t"))
        self.assertEqual(len(rows), 150)
        self.assertEqual(len({r["qid"] for r in rows}), 150)
        self.assertTrue(all(r["lang"] in ("ko", "en") and r["text"].strip() for r in rows))
        self.assertEqual(sum(1 for r in rows if not r["evidence"]), 15)      # the 15 unanswerable drafts


if __name__ == "__main__":
    unittest.main(verbosity=1)

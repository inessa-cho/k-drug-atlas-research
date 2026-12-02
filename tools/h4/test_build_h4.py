"""Unit tests for H4 helpers (stdlib only; `tokenizers` is not needed): python3 -I tools/h4/test_build_h4.py"""
from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import build_h4 as b  # noqa: E402
import verify_h4 as v  # noqa: E402


class InputTests(unittest.TestCase):
    def test_clean_title(self):
        self.assertEqual(b.clean_title("4. <b>이상반응</b>&nbsp; "), "4. 이상반응")
        self.assertEqual(b.clean_title(None), "")
        self.assertEqual(b.clean_title("비타민 B<sub>1</sub>"), "비타민 B1")

    def test_build_input(self):
        self.assertEqual(b.build_input("본문", ["", ""]), "본문")
        self.assertEqual(b.build_input("본문", ["사용상의주의사항", "", "4. 이상반응"]), "사용상의주의사항 > 4. 이상반응\n본문")
        self.assertEqual(b.build_input("본문", ["A", "A", "B"]), "A > B\n본문")          # repeated part dropped
        self.assertEqual(b.build_input("4. 이상반응", ["", "4. 이상반응"]), "4. 이상반응")  # heading chunk: title == body

    def test_independent_rule_agrees(self):
        cases = [("본문", ["", "x", "x", "본문"]), ("t", ["a", "", "b"]), ("t", []), (" t ", ["t"])]
        for body, parts in cases:
            self.assertEqual(b.build_input(body, parts), v.make_input(body, parts))

    def test_doc_group(self):
        self.assertEqual([b.doc_group(x) for x in ("NB", "easy:efcyQesitm", "dur_rule_content", "recall_reason")], ["NB", "easy", "short", "short"])


class StatTests(unittest.TestCase):
    def test_wstats_unweighted(self):
        s = b.wstats(list(range(1, 101)))
        self.assertEqual((s["n"], s["min"], s["max"], s["p50"], s["p90"], s["p99"], s["mean"]), (100, 1, 100, 50, 90, 99, 50.5))

    def test_wstats_weighted(self):
        s = b.wstats([10, 1000], [99, 1])
        self.assertEqual((s["n"], s["p50"], s["p99"], s["max"]), (100, 10, 10, 1000))
        self.assertEqual(b.wstats([10, 1000], [98, 2])["p99"], 1000)

    def test_exceed(self):
        e = b.exceed([100, 600, 1000], None, 512)
        self.assertEqual((e["over"], e["rate"]), (2, round(2 / 3, 6)))
        self.assertEqual(e["truncated_token_share"], round((88 + 488) / 1700, 6))
        self.assertEqual(b.exceed([100, 600], [3, 1], 512)["rate"], 0.25)


if __name__ == "__main__":
    unittest.main(verbosity=1)

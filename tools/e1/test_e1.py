"""Stdlib-only tests for E1 helpers (CI has no numpy/torch)."""
import json
import os
import random
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import e1_lib as L  # noqa: E402
import make_sample as S  # noqa: E402


class T(unittest.TestCase):
    def test_stratum(self):
        self.assertEqual([S.stratum(n) for n in (1, 127, 128, 255, 256, 511, 512, 5000)], ["b0", "b0", "b1", "b1", "b2", "b2", "b3", "b3"])

    def test_allocate_sums_and_proportional(self):
        a = S.allocate({"b0": 333, "b1": 333, "b2": 334}, 100)
        self.assertEqual(sum(a.values()), 100)
        self.assertEqual(a["b2"], 34)

    def test_stratified_deterministic_nested(self):
        by = {"b0": [f"a{i}" for i in range(50)], "b1": [f"b{i}" for i in range(150)]}
        x = S.stratified(by, 40, random.Random(1)); y = S.stratified(by, 40, random.Random(1))
        self.assertEqual(x, y); self.assertEqual(len(x), 40)
        self.assertEqual(sum(1 for k in x if k.startswith("a")), 10)

    def test_make_batches_sorted_cover(self):
        ids = [[0] * n for n in (5, 1, 9, 3, 9, 2)]
        b = L.make_batches(ids, 4)
        self.assertEqual(sorted(i for x in b for i in x), list(range(6)))
        self.assertEqual(b[0], [2, 4, 0, 3])          # longest first, stable

    def test_plan(self):
        out = subprocess.run([sys.executable, os.path.join(os.path.dirname(__file__), "gen_plan.py"), "--run-id", "x-20261128-e1-bench-01"],
                             capture_output=True, text=True, check=True).stdout
        p = json.loads(out)
        gids = [g["gid"] for g in p["groups"]]
        self.assertEqual(len(gids), len(set(gids)))
        for g in p["groups"]:
            self.assertIn(g["node"], p["nodes"])
            rids = [r["rid"] for r in g["runs"]]
            self.assertEqual(len(rids), len(set(rids)))
            # "best" needs an earlier sweep run in the same group
            for i, r in enumerate(g["runs"]):
                if "best" in (r["batch"], r["threads"]):
                    self.assertTrue(any(x["sweep"] for x in g["runs"][:i]), g["gid"])
            if g["backend"] == "ort":
                self.assertTrue(g["onnx"].endswith(f"/{g['model']}/{g['precision']}/model.onnx"))
        self.assertFalse(any(g["node"] == "darek" for g in p["groups"]))


if __name__ == "__main__":
    unittest.main()

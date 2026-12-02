#!/usr/bin/env python3
"""E3 judge tests (stdlib, no network): schema validation, quote check, redaction, key file permissions, ledger
accounting (pending worst case), budget-cap and duplicate refusals before any network call, served-model matching."""
import argparse
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import judge_common as C  # noqa: E402
import judge_run as R  # noqa: E402

GOOD = {"grade": "2", "about_asked_product": "yes", "condition_mismatch": "none", "quote": "1일 1회 10 mg", "needs_expert": False,
        "confidence": "high", "rationale": "states the dose"}


class T(unittest.TestCase):
    def test_parse(self):
        j, e = C.parse_judgment(json.dumps(GOOD)); self.assertIsNone(e); self.assertEqual(j["grade"], "2")
        self.assertIsNone(C.parse_judgment("```json\n" + json.dumps(GOOD) + "\n```")[1])
        bad = dict(GOOD); del bad["confidence"]; self.assertIn("missing", C.parse_judgment(json.dumps(bad))[1])
        self.assertIn("extra", C.parse_judgment(json.dumps(dict(GOOD, x=1)))[1])
        self.assertIn("enum", C.parse_judgment(json.dumps(dict(GOOD, grade="3")))[1])
        self.assertIn("quote", C.parse_judgment(json.dumps(dict(GOOD, quote=" ")))[1])
        self.assertIsNone(C.parse_judgment(json.dumps(dict(GOOD, grade="0", quote="")))[1])
        self.assertIsNotNone(C.parse_judgment("not json")[1])

    def test_quote(self):
        p = "이 약의 권장용량은  1일 1회\n10 mg이다. 식사와 관계없이 투여한다."
        self.assertTrue(C.quote_in_passage("1일 1회 10 mg이다.", p))
        self.assertTrue(C.quote_in_passage("“권장용량은 1일 1회 10 mg이다”", p))
        self.assertFalse(C.quote_in_passage("1일 2회 10 mg", p))
        self.assertFalse(C.quote_in_passage("", p))

    def test_redact_and_key(self):
        self.assertNotIn("sk-or-v1-abcdef123456", C.redact("err sk-or-v1-abcdef123456 x"))
        self.assertNotIn("abcdefgh1234", C.redact("Authorization: Bearer abcdefgh1234"))
        d = tempfile.mkdtemp(); p = os.path.join(d, "k")
        open(p, "w").write("sk-or-v1-" + "a" * 40); os.chmod(p, 0o644)
        with self.assertRaises(SystemExit):
            C.load_key(p)
        os.chmod(p, 0o600); self.assertTrue(C.load_key(p).startswith("sk-or-"))
        open(p, "w").write("not a key"); os.chmod(p, 0o600)
        with self.assertRaises(SystemExit):
            C.load_key(p)

    def test_request_body(self):
        p = {"query": "q", "lang": "ko", "asked": "a", "passage_products": "b", "passage": "본문"}
        b = C.request_body(p, "astra")
        self.assertEqual(b["reasoning"]["effort"], "low"); self.assertEqual(b["max_tokens"], C.MAX_TOKENS)
        self.assertEqual(b["response_format"]["json_schema"]["strict"], True)
        self.assertNotIn("sk-or", json.dumps(b))

    def _work(self):
        w = tempfile.mkdtemp()
        json.dump({"ok": True, "judges": {j: {"batch_price_in": 2e-6, "batch_price_out": 1e-5} for j in C.JUDGES}}, open(os.path.join(w, "preflight.json"), "w"))
        pairs = os.path.join(w, "pairs.jsonl")
        with open(pairs, "w") as fh:
            for i in range(10):
                fh.write(json.dumps({"pair_id": f"P{i}", "chunk": "A" if i < 5 else "B", "smoke": i == 0, "input_tokens_est": 1000,
                                     "query": "q", "lang": "ko", "asked": "a", "passage_products": "b", "passage": "x"}) + "\n")
        return w, pairs

    def test_ledger_and_caps(self):
        w, pairs = self._work(); L = R.Ledger(w)
        L.add(event="submitted", ref="r1", batch_id="b1", stage="pilot", judge="opus", chunk="A", n=5, pair_ids=[f"P{i}" for i in range(5)], worst_cost=3.0)
        self.assertEqual(L.committed("pilot"), (0.0, 3.0))
        L.add(event="batch_done", batch_id="b1", status="completed", actual_cost=1.25)
        self.assertEqual(L.committed("pilot"), (1.25, 0.0))
        L.add(event="submit_uncertain", ref="r2", stage="pilot", judge="astra", chunk="A", worst_cost=2.0)
        self.assertEqual(L.committed("pilot"), (1.25, 2.0))
        calls = []
        orig = (C.load_key, R.Api.call)
        C.load_key = lambda *a, **k: "sk-or-v1-" + "x" * 40
        R.Api.call = lambda self, *a, **k: calls.append(a) or (200, {"data": {"limit_remaining": 100}})
        try:
            a = argparse.Namespace(work=w, pairs=pairs, stage="pilot", stage_cap=1.3, judge="argon")
            with self.assertRaises(SystemExit) as cm:
                R.submit(a, "A")
            self.assertIn("stage cap", str(cm.exception)); self.assertEqual(calls, [])          # refused before any network call
            a2 = argparse.Namespace(work=w, pairs=pairs, stage="pilot", stage_cap=15, judge="opus")
            with self.assertRaises(SystemExit) as cm:
                R.submit(a2, "A")
            self.assertIn("already submitted", str(cm.exception))
        finally:
            C.load_key, R.Api.call = orig

    def test_prompt_v2(self):
        self.assertEqual(C.PROMPTS["v1"]["prompt_sha"], C.PROMPT_SHA)          # v1 unchanged
        self.assertNotEqual(C.PROMPTS["v2"]["prompt_sha"], C.PROMPT_SHA)
        self.assertIn("contiguous", C.SYSTEM_V2); self.assertNotIn('"quote" must', C.SYSTEM_V2)
        g = {k: v for k, v in GOOD.items() if k != "quote"}
        s2 = C.SCHEMA_V2
        ok = dict(g, quotes=["1일 1회", "10 mg"])
        self.assertIsNone(C.parse_judgment(json.dumps(ok), s2)[1])
        self.assertIsNotNone(C.parse_judgment(json.dumps(dict(g, quotes=[])), s2)[1])            # positive without quote
        self.assertIsNotNone(C.parse_judgment(json.dumps(dict(g, quotes=["a", "b", "c", "d"])), s2)[1])
        self.assertIsNotNone(C.parse_judgment(json.dumps(dict(g, quotes="x")), s2)[1])
        self.assertIsNotNone(C.parse_judgment(json.dumps(GOOD), s2)[1])                           # v1 shape rejected by v2
        self.assertIsNone(C.parse_judgment(json.dumps(dict(g, grade="0", quotes=[])), s2)[1])
        passage = "권장용량은 1일 1회 투여한다. (중략) 1회 10 mg이다."
        self.assertTrue(C.quotes_verified(ok, passage))
        self.assertFalse(C.quotes_verified(dict(ok, quotes=["1일 1회 10 mg"]), passage))            # joined spans fail
        b = C.request_body({"query": "q", "lang": "ko", "asked": "a", "passage_products": "b", "passage": "x"}, "argon", 600, "v2")
        self.assertEqual(b["response_format"]["json_schema"]["schema"]["required"][3], "quotes"); self.assertEqual(b["max_tokens"], 600)

    def test_served(self):
        cfg = C.JUDGES["opus"]
        self.assertEqual(R.served_ok(cfg, "anthropic/claude-opus-5.5-20260921"), "dated_match")
        self.assertEqual(R.served_ok(cfg, "anthropic/claude-opus-5.5"), "alias_match")
        self.assertIsNone(R.served_ok(cfg, "anthropic/claude-sonnet-5.5"))


class TLabels(unittest.TestCase):
    def test_decide_rules(self):
        import judge_labels as JL
        P = "권장용량은 1일 1회 10 mg이다."
        def rec(grade, quotes=None, conf="high", expert=False, valid=True):
            if not valid:
                return {"valid": False, "error": "x"}
            return {"valid": True, "judgment": {"grade": str(grade), "quotes": quotes if quotes is not None else (["1일 1회"] if grade else []),
                                                "about_asked_product": "yes", "condition_mismatch": "none", "needs_expert": expert,
                                                "confidence": conf, "rationale": "r"}}
        V = lambda **kw: {j: JL.vote(r, P) for j, r in kw.items()}  # noqa: E731
        d = JL.decide(V(argon=rec(2), astra=rec(1), opus=None))
        self.assertEqual((d["tier"], d["grade"], d["arbitrated"], d["split_1_2"]), ("S1", 1, False, True))      # 1/2 split -> 1
        self.assertEqual(JL.decide(V(argon=rec(0), astra=rec(0), opus=None))["grade"], 0)
        d = JL.decide(V(argon=rec(2), astra=rec(0), opus=rec(1)))
        self.assertEqual((d["tier"], d["grade"], d["arbitrated"]), ("S1", 1, True))
        d = JL.decide(V(argon=rec(2), astra=rec(0), opus=rec(0)))
        self.assertEqual((d["tier"], d["grade"]), ("S1", 0))
        # quote not verbatim (glitch) -> not usable: agreement alone is not enough, arbiter decides
        d = JL.decide(V(argon=rec(2, ["1일 1회 10 mg이닼"]), astra=rec(2), opus=None))
        self.assertEqual(d["tier"], "U")
        d = JL.decide(V(argon=rec(2, ["1일 1회 10 mg이닼"]), astra=rec(2), opus=rec(2)))
        self.assertEqual((d["tier"], d["grade"]), ("S1", 2))
        d = JL.decide(V(argon=rec(2, ["없는 문장"]), astra=rec(2), opus=rec(2, ["역시 없는 문장"])))
        self.assertEqual(d["tier"], "U")                                                                    # only 1 usable vote
        self.assertEqual(JL.decide(V(argon=rec(1), astra=rec(1, conf="low"), opus=rec(0)))["tier"], "U")       # 1:1 after flag
        self.assertEqual(JL.decide(V(argon=rec(1), astra=rec(0, valid=False), opus=None), use_arbiter=False)["tier"], "pending_arbiter")

    def test_frozen_config(self):
        import judge_main as JM
        cfg = json.load(open(os.path.join(HERE, "judge_config_main.json")))
        self.assertEqual(JM.check_config(cfg), [])
        self.assertEqual(cfg["judges"]["argon"]["prompt"], "v2"); self.assertEqual(cfg["judges"]["argon"]["max_tokens"], 600)
        bad = json.loads(json.dumps(cfg)); bad["judges"]["argon"]["prompt_sha256"] = "0" * 64
        self.assertTrue(JM.check_config(bad))


class TAnalyze(unittest.TestCase):
    def test_end_to_end_offline(self):
        import subprocess
        w = tempfile.mkdtemp(); pairs = os.path.join(w, "pairs.jsonl")
        json.dump({"ok": True, "judges": {j: {"batch_price_in": 2e-6, "batch_price_out": 1e-5} for j in C.JUDGES}}, open(os.path.join(w, "preflight.json"), "w"))
        rows = []
        for i in range(6):
            rows.append({"pair_id": f"S{i}", "group": "sentinel", "sentinel_kind": ["known_positive", "known_negative", "keyword_trap"][i % 3],
                         "lang": "ko", "passage": "본문 1일 1회", "input_tokens_est": 1000, "chunk": "A", "smoke": False})
        for i in range(6):
            rows.append({"pair_id": f"P{i}", "group": "real", "roles": ["grade2"] if i < 3 else ["neg:bm25"], "stratum": "x/ko", "lang": "ko",
                         "passage": "본문 1일 1회", "input_tokens_est": 1000, "chunk": "A", "smoke": False, "evidence_for_query": i == 0})
        with open(pairs, "w") as fh:
            for r in rows:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
        L = R.Ledger(w)
        for j in C.JUDGES:
            L.add(event="submitted", ref=j, batch_id=f"b{j}", stage="pilot", judge=j, chunk="A", n=12, pair_ids=[r["pair_id"] for r in rows], worst_cost=1.0)
            for r in rows:
                pos = r.get("sentinel_kind") == "known_positive" or (r["group"] == "real" and "grade2" in r["roles"])
                jd = dict(GOOD, grade="2" if pos else "0", quote="1일 1회" if pos else "")
                L.add(event="result", batch_id=f"b{j}", stage="pilot", judge=j, pair_id=r["pair_id"], valid=True, judgment=jd, quote_verified=True,
                      prompt_tokens=1200, completion_tokens=400, reasoning_tokens=250)
            L.add(event="batch_done", batch_id=f"b{j}", status="completed", actual_cost=0.05)
        out = os.path.join(w, "rep.json")
        r = subprocess.run([sys.executable, "-I", os.path.join(HERE, "judge_analyze.py"), "--work", w, "--pairs", pairs, "--out", out], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        rep = json.load(open(out))
        self.assertTrue(rep["judges"]["astra"]["passes_all_hard"])
        self.assertEqual(rep["agreement"]["kappa_argon_astra"]["kappa_binary"], 1.0)
        self.assertIn("C1", rep["projection"])
        # v2 re-judge of Argon in a separate work dir, compared with v1
        w2 = tempfile.mkdtemp()
        with open(os.path.join(w, "preflight.json")) as src, open(os.path.join(w2, "preflight.json"), "w") as dst:
            dst.write(src.read())
        L2 = R.Ledger(w2)
        L2.add(event="submitted", ref="v2", batch_id="bv2", stage="pilot-v2", judge="argon", chunk="A", n=12, pair_ids=[r["pair_id"] for r in rows],
               worst_cost=1.0, prompt_version="v2", max_tokens=600)
        g = {k: v for k, v in GOOD.items() if k != "quote"}
        for r in rows:
            pos = r.get("sentinel_kind") == "known_positive" or (r["group"] == "real" and "grade2" in r["roles"])
            jd = dict(g, grade="2" if pos else "0", quotes=["1일 1회"] if pos else [])
            L2.add(event="result", batch_id="bv2", stage="pilot-v2", judge="argon", pair_id=r["pair_id"], valid=True, judgment=jd, quote_verified=True,
                   prompt_tokens=1300, completion_tokens=120, reasoning_tokens=0, prompt_version="v2")
        L2.add(event="batch_done", batch_id="bv2", status="completed", actual_cost=0.02)
        out2 = os.path.join(w2, "cmp.json")
        r = subprocess.run([sys.executable, "-I", os.path.join(HERE, "judge_compare.py"), "--v1-work", w, "--v2-work", w2, "--pairs", pairs, "--out", out2,
                            "--v1-report", out],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        cmp_ = json.load(open(out2))
        self.assertTrue(cmp_["argon_v2_pilot400"]["passes_all_hard"]); self.assertEqual(cmp_["grade_change"]["exact_changed"], 0.0)
        self.assertTrue(cmp_["decision"]["C1_eligible"])


if __name__ == "__main__":
    unittest.main(verbosity=1)

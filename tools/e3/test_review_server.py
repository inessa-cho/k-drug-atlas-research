#!/usr/bin/env python3
"""Gold review server tests (stdlib): token + host guard, save/validate, resume, export, bundle untouched, loopback only."""
import hashlib
import http.client
import json
import os
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import review_server as RS  # noqa: E402

BUNDLE = {"version": "e3-test", "dataset": "t", "queries": [
    {"qid": "G1", "type": "dosage", "lang": "ko", "split": "dev", "text": "체증환은 몇 환?", "evidence": ["d1"],
     "docs": [{"docid": "d1", "grade": 2, "role": "evidence", "text": "x"}, {"docid": "d2", "grade": 1, "role": "grade1", "text": "y"}],
     "negatives": {"bm25": [{"docid": "n1", "grade": 0, "role": "bm25", "text": "z"}]}},
    {"qid": "G2", "type": "unanswerable", "lang": "en", "split": "test", "text": "price?", "evidence": [], "docs": [], "negatives": {}}]}


class T(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(); self.b = os.path.join(self.tmp, "bundle.json")
        json.dump(BUNDLE, open(self.b, "w")); self.sha = hashlib.sha256(open(self.b, "rb").read()).hexdigest()
        self.state = os.path.join(self.tmp, "state")
        self.httpd, self.store, self.tok = RS.serve(self.b, self.state, port=0, reviewer="tester", token="tok")
        self.port = self.httpd.server_address[1]
        self.httpd.RequestHandlerClass = RS.make_handler(self.store, "tok", self.port)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def tearDown(self):
        self.httpd.shutdown(); self.httpd.server_close()

    def req(self, method, path, body=None, token="tok", host=None, ctype="application/json"):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        h = {"Host": host or f"127.0.0.1:{self.port}"}
        if token:
            h["X-Review-Token"] = token
        if body is not None:
            h["Content-Type"] = ctype
        c.request(method, path, body=json.dumps(body) if body is not None else None, headers=h)
        r = c.getresponse(); return r.status, r.read()

    def test_guards(self):
        self.assertEqual(self.req("GET", "/api/bundle", token=None)[0], 403)
        self.assertEqual(self.req("GET", "/api/bundle", token="bad")[0], 403)
        self.assertEqual(self.req("GET", "/api/bundle", host="evil.example:80")[0], 403)
        self.assertEqual(self.req("GET", "/?t=tok", token=None)[0], 200)
        self.assertEqual(self.req("GET", "/", token=None)[0], 403)
        with self.assertRaises(SystemExit):
            RS.serve(self.b, self.state + "2", port=0, host="0.0.0.0")

    def test_allow_host_exact_only(self):
        self.httpd.RequestHandlerClass = RS.make_handler(self.store, "tok", self.port, ("parrot.tailnet.ts.net",))
        self.assertEqual(self.req("GET", "/api/bundle", host="parrot.tailnet.ts.net")[0], 200)
        self.assertEqual(self.req("GET", "/api/bundle", host="parrot.tailnet.ts.net:443")[0], 200)
        self.assertEqual(self.req("GET", "/api/bundle", host="parrot.tailnet.ts.net", token=None)[0], 403)   # token still required
        self.assertEqual(self.req("GET", "/api/bundle", host="x.parrot.tailnet.ts.net")[0], 403)             # no wildcard
        self.assertEqual(self.req("GET", "/api/bundle", host="evil.ts.net")[0], 403)
        self.assertEqual(self.req("GET", "/api/bundle", host=f"127.0.0.1:{self.port}")[0], 200)              # loopback unchanged
        for bad in ("*.ts.net", "parrot.ts.net:8765", "100.64.0.1", "localhost", ""):
            with self.assertRaises(SystemExit):
                RS.check_allow_host(bad)
        self.assertEqual(RS.check_allow_host("Parrot.Tailnet.ts.net."), "parrot.tailnet.ts.net")

    def test_save_validate_resume_export(self):
        s, b = self.req("POST", "/api/review", {"qid": "G1", "review": {"status": "edited", "edited_text": "체증환 1회 몇 환?", "evidence": ["d1", "d2"],
                                                                          "grade_overrides": {"n1": 1}, "comment": "ok", "medical_review": True}})
        self.assertEqual(s, 200, b)
        self.assertEqual(self.req("POST", "/api/review", {"qid": "G1", "review": {"status": "weird"}})[0], 400)
        self.assertEqual(self.req("POST", "/api/review", {"qid": "G1", "review": {"evidence": ["zz"]}})[0], 400)
        self.assertEqual(self.req("POST", "/api/review", {"qid": "G1", "review": {"grade_overrides": {"d1": 3}}})[0], 400)
        self.assertEqual(self.req("POST", "/api/review", {"qid": "G9", "review": {}})[0], 400)
        self.assertEqual(self.req("POST", "/api/review", {"qid": "G1", "review": {}}, ctype="text/plain")[0], 415)
        st = RS.Store(self.b, self.state, "again")                     # resume from disk
        self.assertEqual(st.state["G1"]["evidence"], ["d1", "d2"]); self.assertTrue(st.state["G1"]["medical_review"])
        s, b = self.req("GET", "/api/export?fmt=json"); rows = {r["qid"]: r for r in json.loads(b)["rows"]}
        self.assertEqual(rows["G1"]["final_text"], "체증환 1회 몇 환?"); self.assertEqual(rows["G1"]["changed_grades"], {"n1": 1})
        self.assertEqual(rows["G2"]["status"], "unreviewed")
        s, b = self.req("GET", "/api/export?fmt=jsonl&t=tok", token=None); self.assertEqual(len(b.decode().strip().splitlines()), 2)
        self.assertEqual(hashlib.sha256(open(self.b, "rb").read()).hexdigest(), self.sha)      # bundle untouched
        self.assertEqual(len(open(os.path.join(self.state, "reviews_log.jsonl")).read().splitlines()), 1)


class TLight(unittest.TestCase):
    def test_light_mode(self):
        tmp = tempfile.mkdtemp(); b = os.path.join(tmp, "light.json")
        json.dump({"version": "e3-v3", "items": [{"item_id": "G1", "kind": "query", "qid": "G1", "query_set": "curated", "type": "dosage", "lang": "ko",
                                                   "split": "dev", "text": "q", "realism_flags": ["export_only"]},
                                                  {"item_id": "A1", "kind": "judgment_audit", "qid": "G1", "text": "q", "doc_text": "x", "judgments": []}]}, open(b, "w"))
        httpd, store, _ = RS.serve(b, os.path.join(tmp, "st"), port=0, reviewer="t", token="tok", ui="light")
        port = httpd.server_address[1]; httpd.RequestHandlerClass = RS.make_handler(store, "tok", port)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            def post(item, review):
                c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                c.request("POST", "/api/review", body=json.dumps({"qid": item, "review": review}),
                          headers={"Host": f"127.0.0.1:{port}", "X-Review-Token": "tok", "Content-Type": "application/json"})
                r = c.getresponse(); return r.status, r.read()
            self.assertEqual(post("G1", {"status": "reviewed", "naturalness": 2, "realism": "unrealistic", "useful": "no", "obvious_error": "none", "needs_expert": True})[0], 200)
            self.assertEqual(post("G1", {"naturalness": 5})[0], 400)
            self.assertEqual(post("G1", {"audit": "agree"})[0], 400)          # audit only on judgment_audit items
            self.assertEqual(post("A1", {"audit": "agree"})[0], 200)
            self.assertTrue(os.path.exists(os.path.join(tmp, "st", "light_state.json")))
            self.assertFalse(os.path.exists(os.path.join(tmp, "st", "reviews_state.json")))   # full-review state untouched
            rows = {r["item_id"]: r for r in store.export_rows()}
            self.assertEqual(rows["G1"]["realism"], "unrealistic"); self.assertTrue(rows["G1"]["needs_expert"])
        finally:
            httpd.shutdown(); httpd.server_close()


if __name__ == "__main__":
    unittest.main(verbosity=1)

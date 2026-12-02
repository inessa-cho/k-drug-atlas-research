#!/usr/bin/env python3
"""Gold-query review UI server (stdlib only, loopback only).

  python3 -I review_server.py --bundle gold_review_bundle.json --state-dir ~/kda-gold-review/state [--port 8765] [--reviewer NAME]
  python3 -I review_server.py --ui light --bundle light_review_bundle.json --state-dir ~/kda-gold-review/state   (e3-v3, non-expert)

- Serves review_ui.html and a small JSON API on 127.0.0.1 only (any other bind address is refused). A random token is
  created at start; the page URL carries it (?t=...) and every API call must send it (X-Review-Token). Requests whose
  Host header is not 127.0.0.1/localhost are rejected (DNS-rebinding guard). No external requests, no CDN.
  --allow-host NAME (repeatable) adds one exact host name, e.g. the machine's Tailscale name when `tailscale serve`
  (tailnet only, never funnel) proxies https://NAME to 127.0.0.1:PORT. No wildcards; the token check is unchanged.
- The bundle (built by e3_build.py) is read-only. Reviews go to the state directory:
    reviews_state.json    latest review per qid (atomic write: tmp + rename)
    reviews_log.jsonl     append-only history of every save (timestamp, reviewer, bundle sha256)
- API: GET /api/bundle, GET /api/reviews, POST /api/review {qid, review}, GET /api/export?fmt=json|jsonl
Pinkbook: run this on Parrot and tunnel: ssh -N -L 8765:127.0.0.1:8765 kda-head  (then open the printed URL).
"""
from __future__ import annotations

import argparse
import hashlib
import http.server
import json
import os
import re
import secrets
import socketserver
import sys
import threading
import time
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
STATUSES = ("unreviewed", "approved", "edited", "excluded", "hold")
MAX_TEXT = 1000
MAX_COMMENT = 4000


def sha256_file(p):
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for b in iter(lambda: fh.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


class Store:
    """Full relevance review (v2 Gold Review UI). Kept unchanged for the v1/v2 data."""
    PAGE, STATE, LOG, STATUSES, NAME = "review_ui.html", "reviews_state.json", "reviews_log.jsonl", STATUSES, "gold_review"

    def _index(self):
        self.q = {q["qid"]: q for q in self.bundle["queries"]}
        self.docs = {qid: {d["docid"] for d in q["docs"]} | {d["docid"] for v in q["negatives"].values() for d in v} for qid, q in self.q.items()}

    def payload(self):
        return {"queries": self.bundle["queries"]}

    def __init__(self, bundle_path: str, state_dir: str, reviewer: str):
        self.bundle_path = os.path.abspath(bundle_path)
        self.bundle_sha = sha256_file(self.bundle_path)
        with open(self.bundle_path, encoding="utf-8") as fh:
            self.bundle = json.load(fh)
        self._index()
        self.dir = os.path.abspath(os.path.expanduser(state_dir)); os.makedirs(self.dir, exist_ok=True)
        if self.dir == os.path.dirname(self.bundle_path):
            raise SystemExit("state dir must not be the bundle directory (the evaluation data stays unchanged)")
        self.state_path = os.path.join(self.dir, self.STATE); self.log_path = os.path.join(self.dir, self.LOG)
        self.reviewer = reviewer; self.lock = threading.Lock()
        self.state = {}
        if os.path.exists(self.state_path):
            with open(self.state_path, encoding="utf-8") as fh:
                saved = json.load(fh)
            if saved.get("bundle_sha256") not in (None, self.bundle_sha):
                print(f"WARNING: saved reviews were made on bundle {saved.get('bundle_sha256')[:12]}…, current {self.bundle_sha[:12]}…", file=sys.stderr)
            self.state = saved.get("reviews", {})

    def validate(self, qid: str, r: dict) -> dict:
        if qid not in self.q:
            raise ValueError("unknown qid")
        out = {"status": r.get("status", "unreviewed")}
        if out["status"] not in STATUSES:
            raise ValueError("bad status")
        out["medical_review"] = bool(r.get("medical_review", False))
        text = r.get("edited_text")
        if text is not None:
            if not isinstance(text, str) or len(text) > MAX_TEXT:
                raise ValueError("bad edited_text")
            text = text.strip() or None
        out["edited_text"] = text if text != self.q[qid]["text"] else None
        ev = r.get("evidence")
        if ev is not None:
            if not isinstance(ev, list) or not all(isinstance(d, str) and d in self.docs[qid] for d in ev):
                raise ValueError("evidence must be docids shown for this query")
            ev = sorted(dict.fromkeys(ev))
        out["evidence"] = ev
        go = r.get("grade_overrides") or {}
        if not isinstance(go, dict) or not all(d in self.docs[qid] and g in (0, 1, 2) for d, g in go.items()):
            raise ValueError("grade_overrides must map shown docids to 0/1/2")
        out["grade_overrides"] = dict(sorted(go.items()))
        c = r.get("comment") or ""
        if not isinstance(c, str) or len(c) > MAX_COMMENT:
            raise ValueError("bad comment")
        out["comment"] = c
        out["negatives_checked"] = bool(r.get("negatives_checked", False))
        return out

    def save(self, qid: str, r: dict) -> dict:
        rec = self.validate(qid, r)
        rec["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z"); rec["reviewer"] = self.reviewer
        with self.lock:
            self.state[qid] = rec
            tmp = self.state_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump({"bundle": os.path.basename(self.bundle_path), "bundle_sha256": self.bundle_sha, "dataset": self.bundle.get("dataset"),
                           "version": self.bundle.get("version"), "reviews": self.state}, fh, ensure_ascii=False, indent=1, sort_keys=True)
                fh.flush(); os.fsync(fh.fileno())
            os.replace(tmp, self.state_path)
            with open(self.log_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"qid": qid, "bundle_sha256": self.bundle_sha, **rec}, ensure_ascii=False, sort_keys=True) + "\n")
        return rec

    def export_rows(self) -> list[dict]:
        rows = []
        for qid, q in self.q.items():
            r = self.state.get(qid) or {"status": "unreviewed"}
            orig_grades = {d["docid"]: d["grade"] for d in q["docs"]} | {d["docid"]: 0 for v in q["negatives"].values() for d in v}
            grades = {**orig_grades, **(r.get("grade_overrides") or {})}
            rows.append({"qid": qid, "type": q["type"], "lang": q["lang"], "split": q["split"], "status": r.get("status", "unreviewed"),
                         "medical_review": r.get("medical_review", False), "original_text": q["text"],
                         "final_text": r.get("edited_text") or q["text"], "original_evidence": q.get("evidence") or [],
                         "final_evidence": r.get("evidence") if r.get("evidence") is not None else (q.get("evidence") or []),
                         "grade_overrides": r.get("grade_overrides") or {}, "changed_grades": {d: g for d, g in grades.items() if orig_grades.get(d) != g},
                         "negatives_checked": r.get("negatives_checked", False), "comment": r.get("comment", ""),
                         "reviewer": r.get("reviewer"), "updated_at": r.get("updated_at"),
                         "bundle_sha256": self.bundle_sha, "dataset": self.bundle.get("dataset"), "version": self.bundle.get("version")})
        return rows


class LightStore(Store):
    """Non-expert review (e3-v3): naturalness, realism/usefulness, obvious errors, needs-expert; audit items later.
    No relevance grading. Separate state files, so the full-review state is never touched."""
    PAGE, STATE, LOG, NAME = "review_light.html", "light_state.json", "light_log.jsonl", "light_review"
    STATUSES = ("unreviewed", "reviewed", "skipped")
    FIELDS = {"naturalness": (None, 1, 2, 3), "realism": (None, "ok", "unrealistic", "unsure"), "useful": (None, "yes", "no", "unsure"),
              "obvious_error": (None, "none", "wrong_product", "language", "query_evidence_mismatch", "other"),
              "audit": (None, "agree", "disagree", "unsure")}

    def _index(self):
        self.q = {it["item_id"]: it for it in self.bundle["items"]}

    def payload(self):
        return {"items": self.bundle["items"]}

    def validate(self, qid: str, r: dict) -> dict:
        if qid not in self.q:
            raise ValueError("unknown item")
        out = {"status": r.get("status", "unreviewed")}
        if out["status"] not in self.STATUSES:
            raise ValueError("bad status")
        for k, allowed in self.FIELDS.items():
            v = r.get(k)
            if v not in allowed:
                raise ValueError(f"bad {k}")
            out[k] = v
        if out["audit"] is not None and self.q[qid].get("kind") != "judgment_audit":
            raise ValueError("audit only for judgment_audit items")
        out["needs_expert"] = bool(r.get("needs_expert", False))
        c = r.get("comment") or ""
        if not isinstance(c, str) or len(c) > MAX_COMMENT:
            raise ValueError("bad comment")
        out["comment"] = c
        return out

    def export_rows(self) -> list[dict]:
        rows = []
        for iid, it in self.q.items():
            r = self.state.get(iid) or {"status": "unreviewed"}
            rows.append({"item_id": iid, "kind": it.get("kind"), "qid": it.get("qid"), "query_set": it.get("query_set"), "type": it.get("type"),
                         "lang": it.get("lang"), "split": it.get("split"), "text": it.get("text"), "realism_flags": it.get("realism_flags", []),
                         **{k: r.get(k) for k in ("status", *self.FIELDS, "needs_expert", "comment", "reviewer", "updated_at")},
                         "bundle_sha256": self.bundle_sha, "version": self.bundle.get("version")})
        return rows


HOSTNAME_RE = re.compile(r"(?=.{1,253}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)(\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+")


def check_allow_host(name: str) -> str:
    n = (name or "").strip().lower().rstrip(".")
    if not HOSTNAME_RE.fullmatch(n) or n in ("localhost",) or re.fullmatch(r"[0-9.]+", n):
        raise SystemExit(f"--allow-host must be one exact DNS name (no wildcard, port or IP): {name!r}")
    return n


def make_handler(store: Store, token: str, port: int, extra_hosts=()):
    page = open(os.path.join(HERE, store.PAGE), encoding="utf-8").read()
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    for h in extra_hosts:                      # exact names only (e.g. Tailscale serve, HTTPS on 443)
        allowed_hosts |= {h, f"{h}:443"}

    class H(http.server.BaseHTTPRequestHandler):
        server_version = "kda-review/1"

        def log_message(self, fmt, *args):
            pass

        def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
            b = body if isinstance(body, bytes) else body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype); self.send_header("Content-Length", str(len(b)))
            self.send_header("Cache-Control", "no-store"); self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
                                                        "connect-src 'self'; img-src 'self' data:; frame-ancestors 'none'")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers(); self.wfile.write(b)

        def _guard(self, api: bool) -> bool:
            if self.headers.get("Host") not in allowed_hosts:
                self._send(403, json.dumps({"error": "host not allowed"})); return False
            u = urllib.parse.urlparse(self.path); qs = urllib.parse.parse_qs(u.query)
            tok = self.headers.get("X-Review-Token") if api else (qs.get("t") or [None])[0]
            if api and tok is None:
                tok = (qs.get("t") or [None])[0] if u.path == "/api/export" else None
            if not tok or not secrets.compare_digest(tok, token):
                self._send(403, json.dumps({"error": "token required"})); return False
            return True

        def do_GET(self):
            u = urllib.parse.urlparse(self.path)
            if u.path in ("/", "/index.html"):
                if self._guard(api=False):
                    self._send(200, page, "text/html; charset=utf-8")
                return
            if not u.path.startswith("/api/") or not self._guard(api=True):
                if not u.path.startswith("/api/"):
                    self._send(404, json.dumps({"error": "not found"}))
                return
            if u.path == "/api/bundle":
                self._send(200, json.dumps({"meta": {"version": store.bundle.get("version"), "dataset": store.bundle.get("dataset"),
                                                     "bundle_sha256": store.bundle_sha, "reviewer": store.reviewer, "statuses": store.STATUSES},
                                            **store.payload()}, ensure_ascii=False))
            elif u.path == "/api/reviews":
                self._send(200, json.dumps(store.state, ensure_ascii=False))
            elif u.path == "/api/export":
                fmt = (urllib.parse.parse_qs(u.query).get("fmt") or ["json"])[0]
                rows = store.export_rows(); stamp = time.strftime("%Y%m%d-%H%M%S")
                if fmt == "jsonl":
                    body = "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in rows); ct = "application/x-ndjson; charset=utf-8"
                else:
                    body = json.dumps({"exported_at": stamp, "bundle_sha256": store.bundle_sha, "rows": rows}, ensure_ascii=False, indent=1); ct = "application/json; charset=utf-8"
                self._send(200, body, ct, {"Content-Disposition": f'attachment; filename="{store.NAME}_{stamp}.{fmt}"'})
            else:
                self._send(404, json.dumps({"error": "not found"}))

        def do_POST(self):
            u = urllib.parse.urlparse(self.path)
            if u.path != "/api/review" or not self._guard(api=True):
                if u.path != "/api/review":
                    self._send(404, json.dumps({"error": "not found"}))
                return
            if (self.headers.get("Content-Type") or "").split(";")[0] != "application/json":
                self._send(415, json.dumps({"error": "json only"})); return
            n = int(self.headers.get("Content-Length") or 0)
            if n > 200_000:
                self._send(413, json.dumps({"error": "too large"})); return
            try:
                body = json.loads(self.rfile.read(n))
                rec = store.save(body["qid"], body["review"])
                self._send(200, json.dumps({"ok": True, "review": rec}, ensure_ascii=False))
            except (ValueError, KeyError, TypeError) as e:
                self._send(400, json.dumps({"ok": False, "error": str(e)}))

    return H


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def serve(bundle, state_dir, port=8765, reviewer="reviewer", host="127.0.0.1", token=None, ui="gold", allow_hosts=()):
    if host not in ("127.0.0.1", "localhost"):
        raise SystemExit("only loopback binding is allowed (use an SSH tunnel for remote access)")
    store = (LightStore if ui == "light" else Store)(bundle, state_dir, reviewer)
    token = token or secrets.token_urlsafe(24)
    extra = tuple(check_allow_host(h) for h in allow_hosts)
    httpd = Server(("127.0.0.1", port), make_handler(store, token, port, extra))
    httpd.allow_hosts = extra
    return httpd, store, token


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bundle", required=True); ap.add_argument("--state-dir", required=True)
    ap.add_argument("--port", type=int, default=8765); ap.add_argument("--reviewer", default=os.environ.get("USER", "reviewer"))
    ap.add_argument("--host", default="127.0.0.1"); ap.add_argument("--open", action="store_true", help="open the page in the default browser")
    ap.add_argument("--ui", choices=("gold", "light"), default="gold", help="gold = full relevance review (v2); light = non-expert review (e3-v3)")
    ap.add_argument("--allow-host", action="append", default=[], help="extra exact Host name (e.g. Tailscale serve name)")
    a = ap.parse_args()
    httpd, store, token = serve(a.bundle, a.state_dir, a.port, a.reviewer, a.host, ui=a.ui, allow_hosts=a.allow_host)
    done = sum(1 for r in store.state.values() if r.get("status") != "unreviewed")
    print(f"{store.NAME}: {len(store.q)} items, {done} reviewed so far; state in {store.dir}")
    print(f"Open: http://127.0.0.1:{a.port}/?t={token}")
    for h in httpd.allow_hosts:
        print(f"Open (via {h}): https://{h}/?t={token}")
    print("Ctrl-C to stop (every change is already saved).", flush=True)
    if a.open:
        import webbrowser
        threading.Timer(0.5, webbrowser.open, (f"http://127.0.0.1:{a.port}/?t={token}",)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""E3 LLM relevance judging via the OpenRouter Batch API, with a hard budget guard (stdlib only; runs on Parrot).

  python3 -I judge_run.py <cmd> --work <dir> [--pairs pairs.jsonl] [--stage pilot] ...
    preflight             public model/endpoint checks (version, batch route, provider, price, parameters) + key limit
    plan                  per-batch expected and worst-case cost from the preflight prices
    submit --judge J --chunk smoke|A|B      submit one batch (refused if over budget or already submitted)
    retry --judge J       resubmit failed pairs (attempt <= 3 in total, max_tokens raised)
    poll                  update pending batches; fetch, verify and parse finished ones
    watch                 poll every 60 s until nothing is pending (kda job progress, heartbeat)
    reconcile             list the account's recent batches and compare with the ledger (after an uncertain submit)
    status                costs, pending, results per judge

Budget (all in USD): committed = actual cost of finished batches + worst case (input estimate x price + max_tokens x
price) of every submitted, unfinished batch. A submit is refused when committed + the new batch's worst case exceeds
the stage cap (--stage-cap, pilot 15.0) or the global E3 cap (34.2), or the key's remaining limit. Ledger:
<work>/ledger.jsonl (append-only, fsync), raw batch objects and results under <work>/raw/, parsed judgments in
<work>/judgments.jsonl. The API key comes from ~/.config/kda/openrouter_e3.key (0600) and is never written anywhere.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import judge_common as C  # noqa: E402

GLOBAL_CAP = 34.2
CHECK_CHUNKS = ("smoke", "R")     # separate checks: not counted as attempts of the main judgments
PREFLIGHT_MAX_AGE_S = 6 * 3600
# Price floors (USD/token, batch) for budget estimates: Gemini 4 Argon's promotional batch price ($1/$5) ends
# 2026-11-30; from 2026-12-01 it is $2/$10 (Google pricing page). Estimates never use less than the post-promotion price.
PRICE_FLOOR = {"argon": (2e-6, 1e-5)}
TERMINAL = {"completed", "failed", "expired", "cancelled"}
sys.path.insert(0, os.path.expanduser("~/.local/lib/kda"))
try:
    import kda_state
except ImportError:  # noqa: BLE001
    kda_state = None


# ---------------------------------------------------------------- HTTP (secret-safe)
class Api:
    def __init__(self, key: str | None):
        self.key = key

    def call(self, method, path, body=None, auth=True, retries=3, timeout=90):
        url = path if path.startswith("http") else C.API + path
        data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        for i in range(retries):
            req = urllib.request.Request(url, data=data, method=method)
            req.add_header("Content-Type", "application/json")
            req.add_header("X-Title", "kda-e3-judge")
            if auth:
                req.add_header("Authorization", "Bearer " + self.key)
            try:
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    return r.status, json.loads(r.read() or b"null")
            except urllib.error.HTTPError as e:
                txt = C.redact(e.read()[:2000].decode("utf-8", "replace"))
                if e.code in (429, 500, 502, 503, 504) and method == "GET" and i + 1 < retries:
                    time.sleep(10 * (i + 1)); continue
                return e.code, {"error": txt}
            except (urllib.error.URLError, TimeoutError) as e:
                if method == "GET" and i + 1 < retries:
                    time.sleep(10 * (i + 1)); continue
                raise RuntimeError(C.redact(f"network error on {method} {path}: {e}")) from None
        return 599, {"error": "retries exhausted"}


# ---------------------------------------------------------------- ledger
class Ledger:
    def __init__(self, work):
        self.path = os.path.join(work, "ledger.jsonl"); os.makedirs(work, exist_ok=True)
        self.rows = [json.loads(l) for l in open(self.path)] if os.path.exists(self.path) else []

    def add(self, **kw):
        kw["ts"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        line = json.dumps(kw, ensure_ascii=False, sort_keys=True)
        assert "sk-or-" not in line
        with open(self.path, "a", encoding="utf-8") as fh:
            fh.write(line + "\n"); fh.flush(); os.fsync(fh.fileno())
        self.rows.append(kw)

    def batches(self):
        b = {}
        for r in self.rows:
            if r["event"] == "submitted":
                b[r["batch_id"]] = dict(r, status="submitted", actual_cost=None)
            elif r["event"] == "batch_status" and r["batch_id"] in b:
                b[r["batch_id"]]["status"] = r["status"]
            elif r["event"] == "batch_done" and r["batch_id"] in b:
                b[r["batch_id"]].update(status=r["status"], actual_cost=r["actual_cost"])
        return b

    def committed(self, stage=None):
        act = pend = 0.0
        for b in self.batches().values():
            if stage and b["stage"] != stage:
                continue
            if b["actual_cost"] is not None:
                act += b["actual_cost"]
            elif b["status"] not in TERMINAL:
                pend += b["worst_cost"]
        unc = sum(r.get("worst_cost", 0) for r in self.rows if r["event"] == "submit_uncertain" and (not stage or r["stage"] == stage)
                  and not any(x["event"] == "uncertain_resolved" and x["ref"] == r["ref"] for x in self.rows))
        return round(act, 6), round(pend + unc, 6)

    def attempts(self, judge, stage):
        """pair_id -> batch ids that carried it for this judge and stage (smoke batches excluded: they are a separate check)."""
        out = {}
        for r in self.rows:
            if r["event"] == "submitted" and r["judge"] == judge and r["stage"] == stage and r["chunk"] not in CHECK_CHUNKS:
                for p in r["pair_ids"]:
                    out.setdefault(p, []).append(r["batch_id"])
        return out


def load_pairs(path):
    return {z["pair_id"]: z for z in (json.loads(l) for l in open(path, encoding="utf-8"))}


def prices(work, max_age=PREFLIGHT_MAX_AGE_S):
    p = os.path.join(work, "preflight.json")
    pf = json.load(open(p))
    if not pf.get("ok"):
        raise SystemExit("preflight not ok; run preflight first")
    if max_age is not None and time.time() - os.path.getmtime(p) > max_age:
        raise SystemExit("preflight older than 6 h: re-run preflight (model version, batch route, price, provider) before submitting")
    return pf


def cost_est(pairs, judge, pf, max_tokens, prompt="v1"):
    pi, po = pf["judges"][judge]["batch_price_in"], pf["judges"][judge]["batch_price_out"]
    fl = PRICE_FLOOR.get(judge)
    if fl:
        pi, po = max(pi, fl[0]), max(po, fl[1])
    tin = sum(C.est_input_tokens(p, prompt) for p in pairs)
    worst = tin * pi + len(pairs) * max_tokens * po
    expected = tin * pi + len(pairs) * 500 * po
    return round(expected, 4), round(worst, 4), tin


# ---------------------------------------------------------------- commands
def preflight(a):
    api = Api(None); out = {"checked_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "judges": {}, "problems": []}
    _, models = api.call("GET", "/models", auth=False)
    idx = {m["id"]: m for m in models.get("data", [])}
    for j, cfg in C.JUDGES.items():
        rec = {"model": cfg["model"], "canonical_expected": cfg["canonical"], "provider_slug": cfg["provider_slug"]}
        m = idx.get(cfg["model"]); mb = idx.get(cfg["model"] + ":batch")
        if not m or not mb:
            out["problems"].append(f"{j}: model or :batch variant missing"); out["judges"][j] = rec; continue
        rec["canonical_listed"] = m.get("canonical_slug")
        if m.get("canonical_slug") != cfg["canonical"]:
            out["problems"].append(f"{j}: canonical {m.get('canonical_slug')} != {cfg['canonical']}")
        rec["parameters"] = sorted(set(mb.get("supported_parameters", [])) & {"response_format", "structured_outputs", "reasoning", "max_tokens"})
        for need in ("response_format", "structured_outputs", "reasoning"):
            if need not in mb.get("supported_parameters", []):
                out["problems"].append(f"{j}: :batch lacks {need}")
        rec["reasoning"] = mb.get("reasoning")
        if cfg["effort"] not in ((mb.get("reasoning") or {}).get("supported_efforts") or []):
            out["problems"].append(f"{j}: effort {cfg['effort']} not supported")
        _, ep = api.call("GET", f"/models/{cfg['model']}:batch/endpoints", auth=False)
        eps = (ep.get("data") or {}).get("endpoints") or []
        rec["batch_endpoints"] = [{"provider": e.get("provider_name"), "tag": e.get("tag"), "status": e.get("status"),
                                   "prompt": e.get("pricing", {}).get("prompt"), "completion": e.get("pricing", {}).get("completion")} for e in eps]
        mine = [e for e in eps if (e.get("tag") or "").split("/")[0] == cfg["provider_slug"]]
        others = [e for e in eps if e not in mine]
        if not mine:
            out["problems"].append(f"{j}: no batch endpoint for provider {cfg['provider_slug']}")
        else:
            e = mine[0]; rec["batch_price_in"] = float(e["pricing"]["prompt"]); rec["batch_price_out"] = float(e["pricing"]["completion"])
            rec["provider_name"] = e.get("provider_name")
            if e.get("provider_name") != cfg["expected_provider"]:
                out["problems"].append(f"{j}: provider name {e.get('provider_name')} != {cfg['expected_provider']}")
        rec["other_batch_providers"] = [e.get("tag") for e in others]
        out["judges"][j] = rec
    if a.key_check:
        api.key = C.load_key()
        code, k = api.call("GET", "/key")
        d = (k or {}).get("data") or {}
        out["key"] = {"http": code, "limit": d.get("limit"), "usage": d.get("usage"),     # label omitted: it carries a masked key fragment
                      "limit_remaining": d.get("limit_remaining"), "is_free_tier": d.get("is_free_tier")}
        if code != 200:
            out["problems"].append(f"key check http {code}")
        elif d.get("limit") is None:
            out["problems"].append("key has no credit limit set (set one in the OpenRouter key settings)")
        elif d.get("limit") > a.key_limit_max:
            out["problems"].append(f"key credit limit {d.get('limit')} is above the approved {a.key_limit_max}")
        code2, cr = api.call("GET", "/credits")
        cd = (cr or {}).get("data") or {}
        out["account"] = {"http": code2, "total_credits": cd.get("total_credits"), "total_usage": cd.get("total_usage")}
    out["ok"] = not out["problems"]
    os.makedirs(a.work, exist_ok=True)
    with open(os.path.join(a.work, "preflight.json"), "w") as fh:
        json.dump(out, fh, indent=1, ensure_ascii=False)
    print(json.dumps(out, indent=1, ensure_ascii=False))
    return 0 if out["ok"] else 1


def chunk_pairs(pairs, chunk):
    """Exact chunk label (e.g. M01, X) | smoke | R | A B | A1 A2 B1 B2 (halves of A/B by pair_id)."""
    exact = sorted((p for p in pairs.values() if p.get("chunk") == chunk and chunk not in ("smoke", "R")), key=lambda p: p["pair_id"])
    if exact:
        return exact
    if chunk == "smoke":
        return sorted((p for p in pairs.values() if p["smoke"]), key=lambda p: p["pair_id"])
    if chunk == "R":      # re-execution check: 10 sentinels of each kind, fixed by a seeded shuffle
        import random
        out = []
        for k in ("known_positive", "known_negative", "keyword_trap"):
            ks = sorted(p["pair_id"] for p in pairs.values() if p.get("sentinel_kind") == k)
            random.Random(f"20261129:repeat:{k}").shuffle(ks); out += [pairs[x] for x in sorted(ks[:10])]
        return out
    ps = sorted((p for p in pairs.values() if p["chunk"] == chunk[0]), key=lambda p: p["pair_id"])
    if len(chunk) == 2:
        h = len(ps) // 2
        ps = ps[:h] if chunk[1] == "1" else ps[h:]
    return ps


def plan(a):
    pf = prices(a.work, max_age=None); pairs = load_pairs(a.pairs); rows = []
    for j in C.JUDGES:
        for ch in ("smoke", "A", "B"):
            ps = chunk_pairs(pairs, ch); e, w, tin = cost_est(ps, j, pf, C.MAX_TOKENS)
            rows.append({"judge": j, "chunk": ch, "n": len(ps), "input_tokens_est": tin, "expected": e, "worst": w})
    tot_e = round(sum(r["expected"] for r in rows), 2); tot_w = round(sum(r["worst"] for r in rows), 2)
    print(json.dumps({"rows": rows, "total_expected": tot_e, "total_worst": tot_w, "stage_cap": a.stage_cap}, indent=1))
    return 0


def submit(a, chunk=None, retry=False, pair_ids=None):
    prompt = getattr(a, "prompt", "v1")
    pf = prices(a.work); pairs = load_pairs(a.pairs); L = Ledger(a.work); j = a.judge; cfg = C.JUDGES[j]
    att = L.attempts(j, a.stage)
    chunk_of = {bid: b["chunk"] for bid, b in L.batches().items()}
    main_res = [r for r in L.rows if r["event"] == "result" and r["judge"] == j and r["stage"] == a.stage and chunk_of.get(r["batch_id"]) not in CHECK_CHUNKS]
    done_ok = {r["pair_id"] for r in main_res if r["valid"]}
    if retry:
        failed = {r["pair_id"] for r in main_res if not r["valid"]}
        ps = [pairs[p] for p in sorted(failed - done_ok) if len(att.get(p, [])) < 3]
        mt = getattr(a, "max_tokens_retry", None) or C.MAX_TOKENS_RETRY; label = "retry"
    else:
        ps = [pairs[x] for x in sorted(pair_ids)] if pair_ids is not None else chunk_pairs(pairs, chunk)
        mt = getattr(a, 'max_tokens', None) or C.MAX_TOKENS; label = chunk
        dup = [p["pair_id"] for p in ps if p["pair_id"] in att and chunk not in CHECK_CHUNKS]
        if chunk in CHECK_CHUNKS:
            dup = [p["pair_id"] for p in ps if any(r["event"] == "submitted" and r["judge"] == j and r["stage"] == a.stage and r["chunk"] == chunk
                                                   for r in L.rows)]
        if dup:
            raise SystemExit(f"refused: {len(dup)} pairs of chunk {chunk} already submitted for {j} in stage {a.stage} (use retry for failures)")
    if not ps:
        print("nothing to submit"); return 0
    expected, worst, tin = cost_est(ps, j, pf, mt, prompt)
    act, pend = L.committed(a.stage); gact, gpend = L.committed(None)
    for pl in (getattr(a, 'prior_ledger', None) or []):          # earlier E3 judging work dirs count toward the global cap
        pa, pp = Ledger(os.path.dirname(os.path.abspath(pl))).committed(None)
        gact += pa; gpend += pp
    if act + pend + worst > a.stage_cap:
        raise SystemExit(f"refused by stage cap: actual {act:.4f} + pending {pend:.4f} + new worst {worst:.4f} > {a.stage_cap}")
    if gact + gpend + worst > GLOBAL_CAP:
        raise SystemExit(f"refused by global cap {GLOBAL_CAP}")
    api = Api(C.load_key())
    code, k = api.call("GET", "/key")
    rem = ((k or {}).get("data") or {}).get("limit_remaining")
    if code != 200 or rem is None or rem < worst:
        raise SystemExit(f"refused: key limit_remaining {rem} < new worst {worst:.4f} (http {code})")
    body = {"endpoint": "/v1/chat/completions", "model": cfg["model"], "provider": {"only": [cfg["provider_slug"]], "allow_fallbacks": False},
            "completion_window": "24h",
            "requests": [{"custom_id": p["pair_id"], "body": C.request_body(p, j, mt, prompt)} for p in ps]}
    req_sha = C.sha(body)
    os.makedirs(os.path.join(a.work, "requests"), exist_ok=True)
    rp = os.path.join(a.work, "requests", f"{a.stage}-{j}-{prompt}-{label}-{req_sha[:12]}.json")
    with open(rp, "w", encoding="utf-8") as fh:
        json.dump(body, fh, ensure_ascii=False)
    ref = f"{a.stage}:{j}:{label}:{req_sha[:12]}"
    try:
        code, resp = api.call("POST", "/batches", body=body, retries=1, timeout=300)
    except RuntimeError as e:
        L.add(event="submit_uncertain", ref=ref, stage=a.stage, judge=j, chunk=label, worst_cost=worst, error=str(e)[:300])
        raise SystemExit("submit outcome unknown (network). Run reconcile before anything else.")
    if code not in (200, 201, 202) or not isinstance(resp, dict) or not resp.get("id"):
        L.add(event="submit_rejected", ref=ref, stage=a.stage, judge=j, chunk=label, http=code, error=C.redact(resp)[:500])
        raise SystemExit(f"submit rejected http {code}: {C.redact(resp)[:300]}")
    L.add(event="submitted", ref=ref, batch_id=resp["id"], stage=a.stage, judge=j, chunk=label, model=cfg["model"],
          provider_only=cfg["provider_slug"], effort=cfg["effort"], max_tokens=mt, n=len(ps), pair_ids=[p["pair_id"] for p in ps],
          input_tokens_est=tin, expected_cost=expected, worst_cost=worst, request_sha256=req_sha, request_file=os.path.basename(rp),
          prompt_version=prompt, prompt_sha256=C.PROMPTS[prompt]["prompt_sha"], schema_sha256=C.PROMPTS[prompt]["schema_sha"],
          status_at_submit=resp.get("status"))
    print(json.dumps({"batch_id": resp["id"], "status": resp.get("status"), "n": len(ps), "expected": expected, "worst": worst,
                      "stage_committed_after": round(act + pend + worst, 4)}))
    return 0


def served_ok(cfg, served):
    norm = lambda s: "".join(ch for ch in (s or "").lower() if ch.isalnum())  # noqa: E731
    s = norm(served.split("/")[-1] if served else "")
    can = norm(cfg["canonical"].split("/")[-1]); base = norm(cfg["model"].split("/")[-1])
    if s == can:
        return "dated_match"
    if s == base:
        return "alias_match"
    return None


def fetch_results(api, bid):
    out, cursor = [], None
    while True:
        q = "?limit=500" + (f"&cursor={urllib.parse.quote(cursor)}" if cursor else "")
        code, r = api.call("GET", f"/batches/{bid}/results{q}")
        if code != 200:
            return None, code
        out += r.get("data") or []
        if not r.get("has_more"):
            return out, 200
        cursor = r.get("next_cursor")


def poll(a):
    L = Ledger(a.work); pairs = load_pairs(a.pairs); api = Api(C.load_key()); changed = 0
    os.makedirs(os.path.join(a.work, "raw"), exist_ok=True)
    for bid, b in L.batches().items():
        if b["status"] in TERMINAL:
            continue
        code, bo = api.call("GET", f"/batches/{bid}")
        if code != 200:
            print(f"{bid}: http {code}"); continue
        st = bo.get("status")
        if st != b["status"]:
            L.add(event="batch_status", batch_id=bid, status=st, request_counts=bo.get("request_counts"), provider=bo.get("provider")); changed += 1
        if st not in TERMINAL:
            continue
        cfg = C.JUDGES[b["judge"]]
        results, rc = fetch_results(api, bid) if st == "completed" else ([], 200)
        if results is None:
            print(f"{bid}: results http {rc}"); continue
        with open(os.path.join(a.work, "raw", f"{bid}.batch.json"), "w") as fh:
            json.dump(bo, fh, ensure_ascii=False)
        with open(os.path.join(a.work, "raw", f"{bid}.results.json"), "w") as fh:
            json.dump(results, fh, ensure_ascii=False)
        prov_ok = (bo.get("provider") == cfg["expected_provider"]) and (bo.get("model") in (cfg["model"], cfg["canonical"], None))
        seen = set()
        for res in results:
            pid = res.get("custom_id"); seen.add(pid); p = pairs.get(pid)
            rec = {"event": "result", "batch_id": bid, "stage": b["stage"], "judge": b["judge"], "pair_id": pid, "valid": False}
            if res.get("error") or not res.get("response"):
                rec["error"] = C.redact(res.get("error"))[:300]; L.add(**rec); continue
            body = (res["response"] or {}).get("body") or {}
            ch = (body.get("choices") or [{}])[0]; usage = body.get("usage") or {}
            served = body.get("model"); match = served_ok(cfg, served)
            rec.update(served_model=served, served_match=match, served_provider=body.get("provider"), finish_reason=ch.get("finish_reason"),
                       prompt_tokens=usage.get("prompt_tokens"), completion_tokens=usage.get("completion_tokens"),
                       reasoning_tokens=((usage.get("completion_tokens_details") or {}).get("reasoning_tokens")), cost=usage.get("cost"),
                       generation_id=body.get("id"))
            content = ((ch.get("message") or {}).get("content"))
            pv = b.get("prompt_version", "v1"); rec["prompt_version"] = pv
            j, err = C.parse_judgment(content if isinstance(content, str) else json.dumps(content) if content else None,
                                      C.PROMPTS[pv]["schema"])
            if ch.get("finish_reason") == "length":
                err = "length"
            if not prov_ok or not match or (body.get("provider") and body.get("provider") != cfg["expected_provider"]):
                err = f"model/provider check failed (batch provider {bo.get('provider')}, served {served}, body provider {body.get('provider')})"
            if j and not err:
                qok = C.quotes_verified(j, p["passage"])
                rec.update(valid=True, judgment=j, quote_verified=qok)
            else:
                rec["error"] = err
            L.add(**rec)
        for pid in set(b["pair_ids"]) - seen:
            L.add(event="result", batch_id=bid, stage=b["stage"], judge=b["judge"], pair_id=pid, valid=False, error=f"no result (batch {st})")
        cost = (bo.get("usage") or {}).get("cost")
        if cost is None:
            cost = sum((r.get("cost") or 0) for r in L.rows if r["event"] == "result" and r["batch_id"] == bid)
        L.add(event="batch_done", batch_id=bid, status=st, actual_cost=float(cost or 0), usage=bo.get("usage"), provider=bo.get("provider"),
              provider_model_ok=prov_ok, request_counts=bo.get("request_counts"))
        changed += 1
    print(json.dumps(status_summary(L, a.stage)))
    return changed


def status_summary(L, stage="pilot"):
    act, pend = L.committed(stage); gact, gpend = L.committed(None)
    per = {}
    for r in L.rows:
        if r["event"] == "result":
            d = per.setdefault(r["judge"], {"valid": 0, "invalid": 0})
            d["valid" if r["valid"] else "invalid"] += 1
    return {"pilot_actual": act, "pilot_pending_worst": pend, "global_actual": gact, "global_pending_worst": gpend,
            "batches": {k: {x: v[x] for x in ("judge", "chunk", "status", "n", "actual_cost", "worst_cost")} for k, v in L.batches().items()},
            "results": per}


def watch(a):
    job = kda_state.Job(a.job_id, kind="e3-judge", run_id=a.run_id, heartbeat_s=60) if (kda_state and a.job_id) else None
    L = Ledger(a.work)
    if job:
        job.start(total=sum(b["n"] for b in L.batches().values()), unit="requests", summary=f"E3 judge {a.stage}: watching batches")
    stop = threading.Event()

    def beat():
        while not stop.wait(60):
            if job:
                s = status_summary(Ledger(a.work), a.stage)
                job.progress(done=sum(v["valid"] + v["invalid"] for v in s["results"].values()),
                             stage=f"{a.stage} actual ${s['pilot_actual']:.2f} pending<=${s['pilot_pending_worst']:.2f}")

    threading.Thread(target=beat, daemon=True).start()
    try:
        while True:
            poll(a)
            L = Ledger(a.work)
            if not any(b["status"] not in TERMINAL for b in L.batches().values()):
                break
            time.sleep(60)
    except BaseException as e:  # noqa: BLE001
        if job:
            job.fail(exc_type=type(e).__name__, code="watch_error", summary=C.redact(e)[:200])
        raise
    finally:
        stop.set()
    s = status_summary(Ledger(a.work), a.stage)
    if job:
        job.finish(result={"ok": True}, summary=f"E3 judge {a.stage}: batches finished, actual ${s['pilot_actual']:.2f}")
    print(json.dumps(s, indent=1))
    return 0


def reconcile(a):
    L = Ledger(a.work); api = Api(C.load_key())
    code, r = api.call("GET", "/batches?limit=100")
    known = {b for b in L.batches()}
    remote = [{"id": x.get("id"), "status": x.get("status"), "model": x.get("model"), "created_at": x.get("created_at"),
               "request_counts": x.get("request_counts")} for x in (r.get("data") or [])] if code == 200 else []
    print(json.dumps({"http": code, "unknown_remote": [x for x in remote if x["id"] not in known], "known": sorted(known)}, indent=1))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=("preflight", "plan", "submit", "retry", "poll", "watch", "reconcile", "status"))
    ap.add_argument("--work", required=True); ap.add_argument("--pairs"); ap.add_argument("--stage", default="pilot")
    ap.add_argument("--stage-cap", type=float, default=15.0); ap.add_argument("--judge", choices=tuple(C.JUDGES))
    ap.add_argument("--chunk"); ap.add_argument("--key-check", action="store_true")
    ap.add_argument("--job-id"); ap.add_argument("--run-id", default="")
    ap.add_argument("--key-limit-max", type=float, default=15.0)
    ap.add_argument("--prompt", choices=tuple(C.PROMPTS), default="v1")
    ap.add_argument("--max-tokens", type=int, help=f"first-attempt max_tokens (default {C.MAX_TOKENS})")
    ap.add_argument("--prior-ledger", action="append", help="ledger.jsonl of earlier E3 judging work (counts toward the global cap)")
    a = ap.parse_args()
    if a.cmd == "preflight":
        return preflight(a)
    if a.cmd == "plan":
        return plan(a)
    if a.cmd == "submit":
        return submit(a, a.chunk)
    if a.cmd == "retry":
        return submit(a, retry=True)
    if a.cmd == "poll":
        poll(a); return 0
    if a.cmd == "watch":
        return watch(a)
    if a.cmd == "reconcile":
        return reconcile(a)
    print(json.dumps(status_summary(Ledger(a.work), a.stage), indent=1)); return 0


if __name__ == "__main__":
    raise SystemExit(main())

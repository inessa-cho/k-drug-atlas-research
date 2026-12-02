#!/usr/bin/env python3
"""E3 C1 main judging driver (stdlib; runs detached on Parrot, resumable).

  python3 -I judge_main.py run --work <W3> --pairs pairs_main.jsonl --config judge_config_main.json \
      --prior-ledger <W1>/ledger.jsonl --prior-ledger <W2>/ledger.jsonl --stage-cap 17 --job-id J --run-id RUN \
      --label-src argon=<W2>:pilot-v2 --label-src astra=<W1>:pilot --label-src opus=<W1>:pilot
  python3 -I judge_main.py check-config --config judge_config_main.json

Phases: (1) primaries Argon v2 + Astra, chunks M01..M08, submitted one at a time whenever the budget guard allows
(actual + pending worst case <= stage cap, global cap, key limit); (2) up to 2 retries of invalid responses per judge;
(3) Opus arbitration of the new pairs that need it (+ up to 2 retries); (4) labels. Re-running continues where it stopped:
submitted chunks are refused as duplicates and skipped. A budget refusal with nothing pending stops the run (kda job fail).
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import judge_common as C  # noqa: E402
import judge_run as R  # noqa: E402

PREFLIGHT_REFRESH_S = 3600


def check_config(cfg):
    """The frozen per-judge settings must match the code exactly (model, provider, effort, prompt and schema hashes)."""
    bad = []
    for j, c in cfg["judges"].items():
        code = C.JUDGES[j]; pv = C.PROMPTS[c["prompt"]]
        for k in ("model", "canonical", "provider_slug", "effort"):
            if c[k] != code[k]:
                bad.append(f"{j}.{k}: frozen {c[k]} != code {code[k]}")
        if c["prompt_sha256"] != pv["prompt_sha"]:
            bad.append(f"{j}: prompt sha differs")
        if c["schema_sha256"] != pv["schema_sha"]:
            bad.append(f"{j}: schema sha differs")
    return bad


def ns(a, judge, cfg, **kw):
    c = cfg["judges"][judge]
    return argparse.Namespace(work=a.work, pairs=a.pairs, stage=a.stage, stage_cap=a.stage_cap, judge=judge, prompt=c["prompt"],
                              max_tokens=c["max_tokens"], max_tokens_retry=c["max_tokens_retry"], prior_ledger=a.prior_ledger,
                              key_check=True, key_limit_max=a.key_limit_max, **kw)


def pending(a):
    return [b for b in R.Ledger(a.work).batches().values() if b["status"] not in R.TERMINAL]


def refresh_preflight(a):
    p = os.path.join(a.work, "preflight.json")
    if os.path.exists(p) and time.time() - os.path.getmtime(p) < PREFLIGHT_REFRESH_S:
        return
    rc = R.preflight(argparse.Namespace(work=a.work, key_check=True, key_limit_max=a.key_limit_max))
    if rc != 0:
        raise RuntimeError("preflight failed (model / batch route / provider / price / key limit); see preflight.json")


class BudgetStop(RuntimeError):
    pass


def try_submit(a, cfg, judge, chunk=None, retry=False, pair_ids=None):
    """-> 'submitted' | 'duplicate' | 'nothing' | 'wait' (budget guard with batches pending)."""
    refresh_preflight(a)
    try:
        rc = R.submit(ns(a, judge, cfg), chunk, retry=retry, pair_ids=pair_ids)
        return "submitted" if rc == 0 else "nothing"
    except SystemExit as e:
        msg = str(e.code)
        if "already submitted" in msg:
            return "duplicate"
        if msg.startswith("refused by") or "key limit_remaining" in msg:
            if pending(a):
                return "wait"
            raise BudgetStop(msg) from None
        raise RuntimeError(msg) from None


def wait_all(a, job, note):
    while pending(a):
        R.poll(argparse.Namespace(work=a.work, pairs=a.pairs, stage=a.stage))
        progress(a, job, note)
        if pending(a):
            time.sleep(60)
    R.poll(argparse.Namespace(work=a.work, pairs=a.pairs, stage=a.stage))


def progress(a, job, note):
    if not job:
        return
    s = R.status_summary(R.Ledger(a.work), a.stage)
    done = sum(v["valid"] + v["invalid"] for v in s["results"].values())
    job.progress(done=done, stage=f"{note} · actual ${s['pilot_actual']:.2f} pending<=${s['pilot_pending_worst']:.2f}")


def failed_count(a, judge):
    L = R.Ledger(a.work); ok = set(); bad = set()
    for r in L.rows:
        if r["event"] == "result" and r["judge"] == judge and r["stage"] == a.stage:
            (ok if r["valid"] else bad).add(r["pair_id"])
    return len(bad - ok)


def run(a):
    cfg = json.load(open(a.config))
    bad = check_config(cfg)
    if bad:
        raise SystemExit("frozen config does not match the code: " + "; ".join(bad))
    pairs = R.load_pairs(a.pairs)
    chunks = sorted({p["chunk"] for p in pairs.values() if p["chunk"].startswith("M")})
    job = R.kda_state.Job(a.job_id, kind="e3-judge", run_id=a.run_id, heartbeat_s=60) if (R.kda_state and a.job_id) else None
    n_new = sum(1 for p in pairs.values() if not p["pilot_reused"])
    if job:
        job.start(total=2 * n_new, unit="requests", summary=f"E3 C1 main judging: {n_new} new pairs x 2 primaries + arbitration")
    try:
        # (1) primaries
        queue = [(j, c) for c in chunks for j in cfg["primaries"]]
        while queue:
            j, c = queue[0]
            st = try_submit(a, cfg, j, chunk=c)
            if st in ("submitted", "duplicate", "nothing"):
                queue.pop(0); continue
            R.poll(argparse.Namespace(work=a.work, pairs=a.pairs, stage=a.stage)); progress(a, job, f"primaries ({len(queue)} batches left)")
            time.sleep(60)
        wait_all(a, job, "primaries")
        # (2) retries (<= 2 per judge)
        for j in cfg["primaries"]:
            for _ in range(2):
                if not failed_count(a, j):
                    break
                while try_submit(a, cfg, j, retry=True) == "wait":
                    time.sleep(60)
                wait_all(a, job, f"retry {j}")
        # (3) arbitration
        arb = os.path.join(a.work, "arb_list.json")
        lab = [sys.executable, "-I", os.path.join(HERE, "judge_labels.py"), "--pairs", a.pairs, "--main", f"{a.work}:{a.stage}",
               "--out", os.path.join(a.work, "data")] + sum((["--src", s] for s in a.label_src), [])
        subprocess.run(lab + ["--arb-list", arb], check=True)
        need = json.load(open(arb))["pairs"]
        if need:
            for i in range(0, len(need), 200):
                part = need[i:i + 200]
                while (st := try_submit(a, cfg, cfg["arbiter"], chunk=f"ARB{i // 200 + 1}", pair_ids=part)) == "wait":
                    time.sleep(60)
            wait_all(a, job, f"arbitration ({len(need)} pairs)")
            for _ in range(2):
                if not failed_count(a, cfg["arbiter"]):
                    break
                while try_submit(a, cfg, cfg["arbiter"], retry=True) == "wait":
                    time.sleep(60)
                wait_all(a, job, "retry arbiter")
        # (4) labels
        subprocess.run(lab, check=True)
    except BudgetStop as e:
        if job:
            job.fail(exc_type="BudgetStop", code="budget", summary=C.redact(e)[:200])
        raise SystemExit(f"budget stop: {e}")
    except BaseException as e:  # noqa: BLE001
        if job:
            job.fail(exc_type=type(e).__name__, code="judge_main", summary=C.redact(e)[:200])
        raise
    s = R.status_summary(R.Ledger(a.work), a.stage)
    if job:
        job.finish(result={"ok": True}, summary=f"E3 C1 main judging done: actual ${s['pilot_actual']:.2f}")
    print(json.dumps(s, indent=1))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=("run", "check-config"))
    ap.add_argument("--config", required=True); ap.add_argument("--work"); ap.add_argument("--pairs"); ap.add_argument("--stage", default="main")
    ap.add_argument("--stage-cap", type=float, default=17.0); ap.add_argument("--prior-ledger", action="append", default=[])
    ap.add_argument("--key-limit-max", type=float, default=25.0); ap.add_argument("--job-id"); ap.add_argument("--run-id", default="")
    ap.add_argument("--label-src", action="append", default=[])
    a = ap.parse_args()
    if a.cmd == "check-config":
        bad = check_config(json.load(open(a.config)))
        print(json.dumps({"ok": not bad, "problems": bad})); return 0 if not bad else 1
    return run(a)


if __name__ == "__main__":
    raise SystemExit(main())

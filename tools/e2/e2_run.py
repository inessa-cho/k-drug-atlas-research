#!/usr/bin/env python3
"""E2 orchestrator (Parrot, stdlib): initial transfer, then every phase of plan_e2.json in order, as one kda job.

  python3 -I e2_run.py --plan plan_e2.json --job-id <id> [--only A,B2] [--smoke]

Phase 0 (transfer.json): copy the input sample to Darek/Marek staging and the M4 snapshot to Darek's node cache
(rsync, timed, bytes from --stats, sha256 checked on the node). Marek already holds M4 in its model-cache.
Before each phase: cooldown (>= min_s, until Parrot <= parrot_temp_c or max_s), node probe recorded.
Phase output: <work>/<phase>/run.json (+ leases/, logs/). A phase that already has run.json with status finished is
skipped (resume). Failures are recorded and the next phase runs; exit 1 if any phase failed.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from e2_coord import SSH, probe, sha  # noqa: E402

sys.path.insert(0, os.path.expanduser("~/.local/lib/kda"))
try:
    import kda_state
except ImportError:  # noqa: BLE001
    kda_state = None


def log(msg):
    print(time.strftime("%H:%M:%S ") + msg, flush=True)


def rsync(src, dst, ssh=True):
    t = time.time()
    p = subprocess.run(["rsync", "-a", "--partial", "--stats"] + (["-e", " ".join(SSH)] if ssh else []) + [src, dst],
                       capture_output=True, text=True, timeout=7200)
    sent = next((int(l.split(":")[1].strip().replace(",", "").split()[0]) for l in p.stdout.splitlines() if l.startswith("Total bytes sent:")), 0)
    return {"rc": p.returncode, "s": round(time.time() - t, 3), "bytes_sent": sent, "err": p.stderr[-300:]}


def remote(host, cmd, timeout=600):
    return subprocess.run(SSH + ["-n", host, cmd], capture_output=True, text=True, timeout=timeout)


def transfer(plan) -> dict:
    out = {"t": time.time()}
    sample = plan["sample_parrot"]; h = sha(sample); out["sample_sha256"] = h; out["sample_bytes"] = os.path.getsize(sample)
    for k in ("darek", "marek"):
        n = plan["nodes"][k]
        remote(n["host"], f"mkdir -p {n['staging']}/input")
        r = rsync(sample, f"{n['host']}:{n['staging']}/input/sample.jsonl.gz")
        chk = remote(n["host"], f"sha256sum {n['staging']}/input/sample.jsonl.gz").stdout.split()[:1]
        out[f"sample_to_{k}"] = {**r, "sha_ok": chk == [h]}
    d = plan["nodes"]["darek"]; repo = "models--Alibaba-NLP--gte-multilingual-base"
    src = os.path.join(plan["nodes"]["parrot"]["hf_home"], "hub", repo) + "/"
    remote(d["host"], f"mkdir -p {d['hf_home']}/hub/{repo}")
    pre = remote(d["host"], f"du -sb {d['hf_home']}/hub/{repo} | cut -f1").stdout.strip()
    r = rsync(src, f"{d['host']}:{d['hf_home']}/hub/{repo}/")
    t = time.time()
    v = remote(d["host"], f"cd {d['e1_code']} && HF_HUB_OFFLINE=1 {d['python']} -I -c \"import sys,json; sys.path.insert(0,'.'); import e1_lib as L; "
                          f"s=L.model_spec(json.load(open('model_sources.json')),'M4','{d['hf_home']}'); print(json.dumps(L.verify_files(s)))\"")
    out["model_to_darek"] = {**r, "bytes_before": int(pre or 0), "verify_rc": v.returncode, "verify_s": round(time.time() - t, 3),
                             "verify": v.stdout.strip()[-2000:], "verify_err": v.stderr[-300:]}
    m = plan["nodes"]["marek"]
    t = time.time()
    v = remote(m["host"], f"cd {m['e1_code']} && HF_HUB_OFFLINE=1 {m['python']} -I -c \"import sys,json; sys.path.insert(0,'.'); import e1_lib as L; "
                          f"s=L.model_spec(json.load(open('model_sources.json')),'M4','{m['hf_home']}'); print(len(L.verify_files(s)))\"")
    out["model_marek_verify"] = {"rc": v.returncode, "s": round(time.time() - t, 3), "out": v.stdout.strip()}
    code = {}
    for k, n in plan["nodes"].items():
        cmd = f"sha256sum {os.path.dirname(n['worker'])}/*.py {n['e1_code']}/e1_lib.py {n['sources']}"
        res = subprocess.run(["bash", "-c", cmd], capture_output=True, text=True) if not n.get("host") else remote(n["host"], cmd)
        code[k] = {os.path.basename(l.split()[1]): l.split()[0] for l in res.stdout.splitlines() if l.strip()}
    out["code_sha256"] = code
    out["code_same_on_all_nodes"] = all(code[k] == code["parrot"] for k in code)
    out["s"] = round(time.time() - out["t"], 3)
    return out


def wait_orphans(plan, nodes, max_s=600) -> dict:
    t0 = time.time(); trace = []
    while True:
        left = {}
        for k in nodes:
            n = plan["nodes"][k]; cmd = "pgrep -f '[e]2_worker.py' | wc -l"
            r = subprocess.run(["bash", "-c", cmd], capture_output=True, text=True) if not n.get("host") else remote(n["host"], cmd)
            left[k] = int((r.stdout.strip() or "0"))
        trace.append([round(time.time() - t0), left])
        if not any(left.values()) or time.time() - t0 > max_s:
            return {"s": round(time.time() - t0, 1), "left": left, "trace": trace}
        time.sleep(5)


def cooldown(plan) -> dict:
    c = plan["cooldown"]; t0 = time.time(); trace = []
    while True:
        p = probe(plan["nodes"]["parrot"]); trace.append([round(time.time() - t0), p.get("temp_c")])
        el = time.time() - t0
        if el >= c["min_s"] and ((p.get("temp_c") or 0) <= c["parrot_temp_c"] or el >= c["max_s"]):
            break
        time.sleep(15)
    return {"s": round(time.time() - t0, 1), "trace": trace, "probe": {k: probe(n) for k, n in plan["nodes"].items()}}


def main() -> int:
    ap = argparse.ArgumentParser(); ap.add_argument("--plan", required=True); ap.add_argument("--job-id", required=True)
    ap.add_argument("--only"); ap.add_argument("--skip-transfer", action="store_true")
    a = ap.parse_args()
    plan = json.load(open(a.plan)); W = plan["work"]
    phases = [p for p in plan["phases"] if not a.only or p["name"] in a.only.split(",")]
    job = kda_state.Job(a.job_id, kind="e2-bench", run_id=plan["run_id"], heartbeat_s=60) if kda_state else None
    total = len(phases) + 1
    if job:
        job.start(total=total, unit="phases", summary=f"E2 distributed embedding benchmark (M4, {len(phases)} phases)")
    state = {"done": 0, "stage": "transfer"}

    def push():
        if job:
            job.progress(done=state["done"], stage=state["stage"][:120])

    def beat():
        while True:
            time.sleep(60); push()

    threading.Thread(target=beat, daemon=True).start()
    failed = []
    tj = os.path.join(W, "transfer.json")
    if not a.skip_transfer and not os.path.exists(tj):
        log("transfer: sample -> darek/marek, M4 -> darek")
        tr = transfer(plan)
        with open(tj, "w") as fh:
            json.dump(tr, fh, indent=1)
        log(f"transfer done {tr['s']}s model_to_darek={tr['model_to_darek']['s']}s rc={tr['model_to_darek']['rc']} "
            f"verify_rc={tr['model_to_darek']['verify_rc']} code_same={tr['code_same_on_all_nodes']}")
        if tr["model_to_darek"]["rc"] or tr["model_to_darek"]["verify_rc"] or not tr["code_same_on_all_nodes"] or \
                not all(tr[f"sample_to_{k}"]["sha_ok"] for k in ("darek", "marek")):
            if job:
                job.fail(exc_type="TransferFailed", code="transfer_failed", summary="E2 initial transfer/verification failed")
            return 1
    state["done"] = 1; push()
    for p in phases:
        d = os.path.join(W, p["name"]); rj = os.path.join(d, "run.json")
        if os.path.exists(rj) and json.load(open(rj)).get("status") == "finished" and not p.get("resume_after"):
            log(f"skip {p['name']} (finished)"); state["done"] += 1; push(); continue
        state["stage"] = f"{p['name']} cooldown"; push()
        cd = cooldown(plan)
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "cooldown.json"), "w") as fh:
            json.dump(cd, fh, indent=1)
        log(f"start {p['name']} nodes={p['nodes']} after cooldown {cd['s']}s (parrot {cd['trace'][-1][1]} C)")
        state["stage"] = f"{p['name']} {p['nodes']}"; push()
        if p["tool"] == "coord":
            cmd = [sys.executable, "-I", os.path.join(HERE, "e2_coord.py")]
        else:
            cmd = [os.path.expanduser("~/Venvs/ray-head/bin/python"), "-I", os.path.join(HERE, "e2_ray.py")]
        cmd += ["--config", p["name"], "--nodes", p["nodes"], "--plan", a.plan, "--work", d]
        if p.get("subset"):
            cmd += ["--subset", p["subset"]]
        if p.get("kill"):
            cmd += ["--kill", p["kill"]]
        extra = ["--abort-at", str(p["abort_at"])] if p.get("abort_at") else []
        t = time.time()
        with open(os.path.join(d, "driver.log"), "a") as fh:
            rc = subprocess.run(cmd + extra, stdout=fh, stderr=subprocess.STDOUT).returncode
            log(f"{p['name']} rc={rc} {round(time.time() - t)}s")
            if p.get("resume_after"):
                if rc != 3:
                    failed.append(p["name"]); log(f"FAIL {p['name']}: expected abort rc 3, got {rc}")
                orphan = wait_orphans(plan, p["nodes"].split(","))   # orphaned workers finish their lease, exit on EOF
                log(f"{p['name']} orphaned workers gone after {orphan['s']}s: {orphan['left']}")
                with open(os.path.join(d, "orphans.json"), "w") as oh:
                    json.dump(orphan, oh, indent=1)
                state["stage"] = f"{p['name']} resume"; push()
                t = time.time()
                rc = subprocess.run([x for x in cmd if x not in ("--kill", p["kill"])] + ["--resume"], stdout=fh, stderr=subprocess.STDOUT).returncode
                log(f"{p['name']} resume rc={rc} {round(time.time() - t)}s")
        if rc != 0:
            failed.append(p["name"]); log(f"FAIL {p['name']} rc={rc}")
        else:
            log(f"done {p['name']}")
        state["done"] += 1; push()
    msg = f"E2: {len(phases) - len(failed)}/{len(phases)} phases ok" + (f", failed {failed}" if failed else "")
    log(msg)
    if job:
        if failed:
            job.fail(exc_type="PhasesFailed", code="phases_failed", summary=msg)
        else:
            job.finish(result={"phases": len(phases), "ok": True}, summary=msg)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())

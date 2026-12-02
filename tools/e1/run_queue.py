#!/usr/bin/env python3
"""E1 runner: execute the plan's groups for one node, one fresh process per group, resumable, with kda job state.

  ~/Venvs/kda-embed/bin/python -I run_queue.py --plan plan_e1.json --node parrot --work <dir> --job-id <id> --run-id <rsm run>
      [--remote marek]          (Parrot only: also start the Marek queue over ssh, follow it, then pull its results)

A group whose groups/<gid>/result.json exists is skipped (resume). A failing group is recorded in error.json and
the queue continues; the job fails at the end if any group failed. Child env: HF_HUB_OFFLINE=1,
RAYON_NUM_THREADS=2, TMPDIR=<work>/tmp (Parrot /tmp is tmpfs without swap), nice 10.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.expanduser("~/.local/lib/kda"))
try:
    import kda_state
except ImportError:
    kda_state = None
SSH = ["ssh", "-n", "-i", os.path.expanduser("~/.ssh/id_ed25519_research"), "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes",
       "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=15"]


def sha256_file(p):
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for b in iter(lambda: fh.read(1 << 22), b""):
            h.update(b)
    return h.hexdigest()


def mem_avail_mb():
    for line in open("/proc/meminfo"):
        if line.startswith("MemAvailable:"):
            return int(line.split()[1]) // 1024
    return 0


def log(msg):
    print(f"{time.strftime('%H:%M:%S')} {msg}", flush=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    for k in ("plan", "node", "work", "job-id", "run-id"):
        ap.add_argument(f"--{k}", required=True)
    ap.add_argument("--remote")
    a = ap.parse_args()
    plan = json.load(open(a.plan))
    work = os.path.abspath(os.path.expanduser(a.work))
    nodes = plan["nodes"]
    me = nodes[a.node]
    groups = [g for g in plan["groups"] if g["node"] == a.node]
    rgroups = [g for g in plan["groups"] if a.remote and g["node"] == a.remote]
    os.makedirs(os.path.join(work, "tmp"), exist_ok=True)
    kind = "e1-bench-node" if a.node != "parrot" else "e1-bench"
    job = kda_state.Job(a.job_id, kind=kind, run_id=a.run_id, heartbeat_s=60) if kda_state else None
    total = len(groups) + len(rgroups)
    if job:
        job.start(total=total, unit="groups", summary=f"E1 benchmark {a.node}: {len(groups)} groups"
                  + (f" + {a.remote} {len(rgroups)}" if a.remote else ""))
    state = {"done": 0, "remote_done": 0, "remote_status": None, "stage": ""}
    lock = threading.Lock()

    def push():
        if job:
            with lock:
                stage = state["stage"] + (f" | {a.remote} {state['remote_done']}/{len(rgroups)} {state['remote_status'] or ''}"
                                          if a.remote else "")
                job.progress(done=state["done"] + state["remote_done"], stage=stage.strip()[:120])

    remote_job = None
    stop = threading.Event()

    def beat():                                   # kda marks a job stale after max(300 s, 3 x heartbeat) without updates
        while not stop.wait(60):
            push()
    threading.Thread(target=beat, daemon=True).start()
    if a.remote:
        rn = nodes[a.remote]
        remote_job = a.job_id + "-" + a.remote
        cmd = (f"mkdir -p {rn['work']} && cd {rn['work']} && setsid nohup env HF_HUB_OFFLINE=1 {rn['python']} -I {rn['code']}/run_queue.py "
               f"--plan {rn['code']}/plan_e1.json --node {a.remote} --work {rn['work']} --job-id {remote_job} --run-id {a.run_id} "
               f"> {rn['work']}/queue.log 2>&1 < /dev/null & echo started")
        chk = subprocess.run(SSH + [rn["host"], f"cat ~/.local/state/kda/jobs/{remote_job}.json"], capture_output=True, text=True, timeout=60)
        try:
            existing = json.loads(chk.stdout).get("status")
        except ValueError:
            existing = None
        if existing in ("running", "done"):      # already started earlier (e.g. before Parrot was free): follow only
            log(f"remote {a.remote} job {remote_job} already {existing}: following")
        else:
            out = subprocess.run(SSH + [rn["host"], cmd], capture_output=True, text=True, timeout=60)
            log(f"remote {a.remote} start: {out.stdout.strip()} {out.stderr.strip()[-200:]}")

        def follow():
            while not stop.wait(60):
                try:
                    o = subprocess.run(SSH + [rn["host"], f"cat ~/.local/state/kda/jobs/{remote_job}.json"],
                                       capture_output=True, text=True, timeout=60)
                    st = json.loads(o.stdout)
                    with lock:
                        state["remote_done"] = st["progress"]["done"] or 0
                        state["remote_status"] = st["status"]
                    push()
                    if st["status"] in ("done", "failed"):
                        return
                except Exception as e:  # noqa: BLE001
                    with lock:
                        state["remote_status"] = f"unreachable:{type(e).__name__}"
        th = threading.Thread(target=follow, daemon=True); th.start()

    failed = []
    for g in groups:
        gdir = os.path.join(work, "groups", g["gid"])
        if os.path.exists(os.path.join(gdir, "result.json")):
            log(f"skip {g['gid']} (complete)"); state["done"] += 1; push(); continue
        os.makedirs(gdir, exist_ok=True)
        avail = mem_avail_mb()
        if g.get("min_mem_avail_mb") and avail < g["min_mem_avail_mb"]:
            with open(os.path.join(gdir, "error.json"), "w") as fh:
                json.dump({"rc": None, "skipped": "insufficient_memory", "mem_avail_mb": avail, "need_mb": g["min_mem_avail_mb"],
                           "stderr_tail": f"skipped: MemAvailable {avail} MB < {g['min_mem_avail_mb']} MB"}, fh, indent=1)
            failed.append(g["gid"]); log(f"SKIP {g['gid']}: MemAvailable {avail} MB < {g['min_mem_avail_mb']}")
            state["done"] += 1; push(); continue
        with open(os.path.join(gdir, "group.json"), "w") as fh:
            json.dump(g, fh, indent=1)
        env = dict(os.environ, HF_HUB_OFFLINE="1", RAYON_NUM_THREADS="2", TMPDIR=os.path.join(work, "tmp"))
        cmd = ["nice", "-n", "10", me["python"], "-I", os.path.join(HERE, "bench_group.py"), "--group", os.path.join(gdir, "group.json"),
               "--sources", os.path.join(HERE, "model_sources.json"), "--hf-home", me["hf_home"], "--sample", me["sample"], "--out", gdir]
        state["stage"] = g["gid"]; push()
        log(f"start {g['gid']} ({len(g['runs'])} runs)")
        t0 = time.time()
        with open(os.path.join(gdir, "stdout.txt"), "w") as so, open(os.path.join(gdir, "stderr.txt"), "w") as se:
            p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=se, text=True, env=env)
            for line in p.stdout:
                so.write(line); so.flush()
                log(f"  {line.strip()[:300]}")
                push()
            rc = p.wait()
        if rc != 0 or not os.path.exists(os.path.join(gdir, "result.json")):
            tail = open(os.path.join(gdir, "stderr.txt")).read()[-3000:]
            with open(os.path.join(gdir, "error.json"), "w") as fh:
                json.dump({"rc": rc, "elapsed_s": round(time.time() - t0, 1), "stderr_tail": tail}, fh, indent=1)
            failed.append(g["gid"]); log(f"FAIL {g['gid']} rc={rc}: {tail.strip().splitlines()[-1][:200] if tail.strip() else ''}")
        else:
            log(f"done {g['gid']} {round(time.time() - t0)}s")
        state["done"] += 1; push()

    if a.remote:
        state["stage"] = f"waiting for {a.remote}"; push()
        while th.is_alive():
            th.join(30); push()
        rn = nodes[a.remote]
        dst = os.path.join(work, "remote", a.remote)
        os.makedirs(dst, exist_ok=True)
        rsh = " ".join(x for x in SSH if x != "-n")          # rsync needs stdin: no -n here
        r = subprocess.run(["rsync", "-a", "--partial", "-e", rsh, f"{rn['host']}:{rn['work']}/", dst + "/"],
                           capture_output=True, text=True)
        log(f"pull {a.remote}: rc={r.returncode} {r.stderr.strip()[-200:]}")
        rem = subprocess.run(SSH + [rn["host"], f"cd {rn['work']} && find . -type f ! -name queue.log -print0 | sort -z | xargs -0 sha256sum"],
                             capture_output=True, text=True, timeout=600)
        mism = 0
        for line in rem.stdout.splitlines():
            h, f = line.split("  ", 1)
            lp = os.path.join(dst, f[2:])
            if not os.path.exists(lp) or sha256_file(lp) != h:
                mism += 1
        log(f"pull verify {a.remote}: {len(rem.stdout.splitlines())} files, {mism} mismatches")
        if mism or r.returncode:
            failed.append(f"pull:{a.remote}")
        for gd in rgroups:
            if not os.path.exists(os.path.join(dst, "groups", gd["gid"], "result.json")):
                failed.append(gd["gid"])
    stop.set()
    msg = f"E1 {a.node}: {len(groups) + len(rgroups) - len(failed)}/{len(groups) + len(rgroups)} groups ok"
    log(msg + (f", failed {failed}" if failed else ""))
    if job:
        if failed:
            job.fail(exc_type="GroupsFailed", code="groups_failed", summary=msg)
        else:
            job.finish(result={"groups": total, "ok": True}, summary=msg)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""N-5 Ray benchmark (N-5_PLAN.md §5, B1–B4b). Same workload (n5_core.process_permit_part) in every mode; outputs compared.

  B1/B2 (stdlib python):   python3 -I bench_n5.py --mode B1|B2 --parts <list.json> --out <dir>
  B3/B4a/B4b (Ray venv):   ~/Venvs/ray-head/bin/python -I bench_n5.py --mode B3|B4a|B4b --parts <list.json> --out <dir>

<list.json> = {"parrot": [paths...], "darek": [paths...], "marek": [paths...]}: the same 8 parts, by node (B4b uses the
node-local copies; every other mode uses the Parrot paths). Ray settings (temp-dir, spill, start scripts) are not touched.
Results are temporary (not rsm); only the summary report is committed.
"""
from __future__ import annotations

import argparse
import json
import os
import resource
import socket
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
NODES = {"parrot": os.environ.get("KDA_HOST_PARROT", "parrot"), "darek": os.environ.get("KDA_HOST_DAREK", "darek"), "marek": os.environ.get("KDA_HOST_MAREK", "marek")}
USERS = {"darek": "user", "marek": "user"}
SSH = ["ssh", "-n", "-i", os.path.expanduser("~/.ssh/id_ed25519_research"), "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes",
       "-o", "StrictHostKeyChecking=yes"]


def proc_io():
    try:
        with open("/proc/self/io") as fh:
            return {k: int(v) for k, v in (l.split(": ") for l in fh.read().splitlines())}
    except OSError:
        return {}


def net_bytes(node):
    cmd = "cat /proc/net/dev"
    out = subprocess.run(cmd, shell=True, capture_output=True, text=True).stdout if node == "parrot" else \
        subprocess.run(SSH + [f"{USERS[node]}@{NODES[node]}", cmd], capture_output=True, text=True, timeout=30).stdout
    rx = tx = 0
    for line in out.splitlines()[2:]:
        name, data = line.split(":", 1)
        if name.strip() == "lo":
            continue
        f = data.split(); rx += int(f[0]); tx += int(f[8])
    return {"rx": rx, "tx": tx}


def work(src, label):
    """Run one part; return result + measurements of this task."""
    import n5_core as c  # noqa: PLC0415  (shipped with runtime_env py_modules for Ray)
    t0, c0, io0 = time.time(), time.process_time(), proc_io()
    res = c.process_permit_part(src)
    io1 = proc_io()
    return {"label": label, "host": socket.gethostname(), "pid": os.getpid(), "wall_s": round(time.time() - t0, 3),
            "cpu_s": round(time.process_time() - c0, 3), "worker_peak_rss_mb": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024,
            "read_bytes": io1.get("read_bytes", 0) - io0.get("read_bytes", 0), "rchar": io1.get("rchar", 0) - io0.get("rchar", 0),
            "result": res}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", required=True, choices=["B1", "B2", "B3", "B4a", "B4b"])
    ap.add_argument("--parts", required=True); ap.add_argument("--out", required=True)
    ap.add_argument("--workers", type=int, default=4); ap.add_argument("--address", default=os.environ.get("KDA_HOST_PARROT", "parrot") + ":6379")
    a = ap.parse_args()
    sys.path.insert(0, HERE)
    import n5_core as c  # noqa: PLC0415
    parts = json.load(open(a.parts))
    P = parts["parrot"]
    os.makedirs(a.out, exist_ok=True)
    net0 = {n: net_bytes(n) for n in NODES}
    t0 = time.time()
    extra = {}
    if a.mode == "B1":
        rs = [work(p, f"p{i}") for i, p in enumerate(P)]
    elif a.mode == "B2":
        import multiprocessing as mp  # noqa: PLC0415
        with mp.get_context("fork").Pool(a.workers) as pool:
            rs = pool.starmap(work, [(p, f"p{i}") for i, p in enumerate(P)])
    else:
        import ray  # noqa: PLC0415
        t_init = time.time()
        pkg = os.path.join(a.out, "pkg", "n5_core")      # n5_core.py shipped as a package of the same name
        os.makedirs(pkg, exist_ok=True)
        with open(os.path.join(HERE, "n5_core.py"), "rb") as src, open(os.path.join(pkg, "__init__.py"), "wb") as dst:
            dst.write(src.read())
        ray.init(address=a.address, runtime_env={"py_modules": [pkg]}, log_to_driver=False)
        extra["ray_init_s"] = round(time.time() - t_init, 2)
        rwork = ray.remote(num_cpus=1)(work)
        pin = lambda node: {"resources": {f"node:{NODES[node]}": 0.001}}  # noqa: E731
        t_sub = time.time()
        if a.mode == "B3":
            refs = [rwork.options(**pin("parrot")).remote(p, f"p{i}") for i, p in enumerate(P)]
        elif a.mode == "B4a":
            t_put = time.time()
            objs = []
            for p in P:
                with open(p, "rb") as fh:
                    objs.append(ray.put(fh.read()))
            extra["put_s"] = round(time.time() - t_put, 2)
            refs = [rwork.options(scheduling_strategy="SPREAD").remote(o, f"p{i}") for i, o in enumerate(objs)]
        else:                                           # B4b: 4 parts on Parrot, 2 on Darek, 2 on Marek, node-local copies
            plan = [("parrot", i) for i in range(4)] + [("darek", 4), ("darek", 5), ("marek", 6), ("marek", 7)]
            refs = [rwork.options(**pin(n)).remote(parts[n][i] if n != "parrot" else P[i], f"p{i}") for n, i in plan]
        pending = list(refs)
        done_at = {}
        while pending:
            ready, pending = ray.wait(pending, num_returns=1)
            done_at[ready[0].hex()] = time.time()
        t_get = time.time()
        rs = ray.get(refs)
        extra["get_s"] = round(time.time() - t_get, 2)
        extra["submit_to_last_done_s"] = round(max(done_at.values()) - t_sub, 2)
        try:
            mem = subprocess.run([os.path.join(os.path.dirname(sys.executable), "ray"), "memory", "--stats-only", "--address", a.address],
                                 capture_output=True, text=True, timeout=60).stdout
            extra["ray_memory_stats"] = [l.strip() for l in mem.splitlines() if l.strip()][:20]
        except Exception as e:  # noqa: BLE001
            extra["ray_memory_stats_error"] = repr(e)
        ray.shutdown()
    wall = time.time() - t0
    net1 = {n: net_bytes(n) for n in NODES}
    per = []
    for r in sorted(rs, key=lambda r: int(r["label"][1:])):
        res = r.pop("result")
        r["digest"] = c.result_digest(res)
        r["n_docs"], r["n_units"], r["n_chunks"] = len(res["docs"]), len(res["units"]), len(res["chunks"])
        per.append(r)
    ru = resource.getrusage(resource.RUSAGE_SELF); rc = resource.getrusage(resource.RUSAGE_CHILDREN)
    rep = {"mode": a.mode, "wall_s": round(wall, 2), "parts": len(per), "tasks": per,
           "driver": {"cpu_s": round(ru.ru_utime + ru.ru_stime, 2), "peak_rss_mb": ru.ru_maxrss // 1024,
                      "children_cpu_s": round(rc.ru_utime + rc.ru_stime, 2), "children_peak_rss_mb": rc.ru_maxrss // 1024},
           "cpu_s_tasks": round(sum(t["cpu_s"] for t in per), 2), "hosts": sorted({t["host"] for t in per}),
           "net_delta": {n: {k: net1[n][k] - net0[n][k] for k in ("rx", "tx")} for n in NODES}, **extra}
    with open(os.path.join(a.out, f"{a.mode}.json"), "w") as fh:
        json.dump(rep, fh, indent=1, sort_keys=True)
    print(json.dumps({k: rep[k] for k in ("mode", "wall_s", "cpu_s_tasks", "hosts")} | {k: v for k, v in extra.items() if k != "ray_memory_stats"}))
    return 0


if __name__ == "__main__":
    sys.exit(main())

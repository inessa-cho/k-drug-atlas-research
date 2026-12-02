#!/usr/bin/env python3
"""E2 independent-worker coordinator (Parrot, stdlib only). Configurations A (Parrot alone) and B (Parrot + Darek [+ Marek]).

  python3 -I e2_coord.py --config B3 --nodes parrot,darek,marek --plan plan_e2.json --work <dir> [--subset S2000]
      [--kill marek@0.3] [--abort-at 0.6] [--resume]

Workers (e2_worker.py) are started over ssh with stdin/stdout pipes (Parrot -> node key, no new keys, no listening port);
the Parrot worker is a local process. The coordinator hands out leases (e2_sched.Scheduler), a finished remote lease is
pulled with rsync into <work>/leases/<lid>/ and its MANIFEST is verified before the units count as done; then
LEASE.json is written (resume marker). --kill: SIGKILL the node's worker once the done fraction reaches f (while it has a
lease running), detect, requeue, restart once. --abort-at: the coordinator exits abruptly at that fraction (exit 3);
a later --resume run skips every lease that has LEASE.json and a matching MANIFEST.
Writes <work>/run.json (or run-attempt-N.json). Exit 0 when every unit is done.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import queue
import shlex
import signal
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from e2_sched import Scheduler, make_units  # noqa: E402

KEY = os.path.expanduser("~/.ssh/id_ed25519_research")
SSH = ["ssh", "-i", KEY, "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
       "-o", "ServerAliveInterval=10", "-o", "ServerAliveCountMax=3"]
PROBE = ("cat /proc/net/dev; for k in core package; do echo throttle_$k $(cat /sys/devices/system/cpu/cpu[0-9]*/thermal_throttle/"
         "${k}_throttle_count 2>/dev/null | awk '{s+=$1} END {print s+0}'); done; "
         "echo temp $(cat /sys/class/thermal/thermal_zone*/temp 2>/dev/null | sort -n | tail -1); "
         "awk '/MemAvailable/ {print \"memavail\", $2}' /proc/meminfo; cat /proc/loadavg")


def sha(p):
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for b in iter(lambda: fh.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def probe(n: dict) -> dict:
    t = time.time()
    if n.get("host"):
        out = subprocess.run(SSH + ["-n", n["host"], PROBE], capture_output=True, text=True, timeout=60).stdout
    else:
        out = subprocess.run(["bash", "-c", PROBE], capture_output=True, text=True, timeout=60).stdout
    rx = tx = 0; r = {"t": round(t, 3)}
    for line in out.splitlines():
        if ":" in line and not line.startswith(("Inter", " face")):
            name, v = line.split(":", 1); f = v.split()
            if len(f) >= 9 and not name.strip().startswith(("lo", "docker", "veth", "br-", "tailscale")):
                rx += int(f[0]); tx += int(f[8])
        elif line.startswith("throttle_"):
            k, v = line.split(); r[k] = int(v)
        elif line.startswith("temp "):
            r["temp_c"] = int(line.split()[1]) / 1000 if len(line.split()) > 1 else None
        elif line.startswith("memavail"):
            r["mem_avail_mb"] = int(line.split()[1]) // 1024
        elif line.count(" ") >= 4 and "/" in line:
            r["load1"] = float(line.split()[0])
    r["net_rx"], r["net_tx"] = rx, tx
    return r


class Worker:
    def __init__(self, name: str, n: dict, plan: dict, evq: queue.Queue, gen: int, errdir: str):
        self.name, self.n, self.gen, self.evq = name, n, gen, evq
        self.pid = None; self.busy = None; self.ready = False; self.dead = False
        args = ["--node", name, "--key", plan["model"], "--sources", n["sources"], "--hf-home", n["hf_home"], "--sample", n["sample"],
                "--out", n["out"], "--threads", str(n["threads"]), "--batch", str(n["batch"]), "--e1-code", n["e1_code"]]
        env = {"HF_HUB_OFFLINE": "1", "OMP_NUM_THREADS": str(n["threads"]), "MKL_NUM_THREADS": str(n["threads"]),
               "TOKENIZERS_PARALLELISM": "false"}
        if n.get("host"):
            remote = "exec env " + " ".join(f"{k}={v}" for k, v in env.items()) + " " + \
                     " ".join(shlex.quote(x) for x in [n["python"], "-I", n["worker"]] + args)
            argv = SSH + [n["host"], remote]
            penv = None
        else:
            argv = [n["python"], "-I", n["worker"]] + args
            penv = {**os.environ, **env}
        self.t_launch = time.time()
        self.err = open(os.path.join(errdir, f"{name}.gen{gen}.stderr.txt"), "ab")
        self.p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.err, text=True, bufsize=1, env=penv)
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.p.stdout:
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            self.evq.put((self.name, self.gen, ev))
        self.p.wait()
        self.evq.put((self.name, self.gen, {"ev": "eof", "t": time.time(), "rc": self.p.returncode}))

    def send(self, obj) -> bool:
        try:
            self.p.stdin.write(json.dumps(obj) + "\n"); self.p.stdin.flush(); return True
        except (BrokenPipeError, OSError, ValueError):
            return False

    def kill_remote(self) -> float:
        t = time.time()
        if self.n.get("host"):
            subprocess.run(SSH + ["-n", self.n["host"], f"kill -9 {int(self.pid)}"], timeout=30)
        else:
            os.kill(int(self.pid), signal.SIGKILL)
        return t


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", required=True); ap.add_argument("--nodes", required=True); ap.add_argument("--plan", required=True)
    ap.add_argument("--work", required=True); ap.add_argument("--subset"); ap.add_argument("--kill"); ap.add_argument("--abort-at", type=float)
    ap.add_argument("--resume", action="store_true"); ap.add_argument("--target-s", type=float)
    a = ap.parse_args()
    plan = json.load(open(a.plan)); nodes = a.nodes.split(",")
    work = a.work; lease_dir = os.path.join(work, "leases"); os.makedirs(lease_dir, exist_ok=True)
    logs = os.path.join(work, "logs"); os.makedirs(logs, exist_ok=True)
    attempt = 1 + sum(1 for f in os.listdir(work) if f.startswith("run") and f.endswith(".json"))
    out_json = os.path.join(work, "run.json" if attempt == 1 else f"run-attempt-{attempt}.json")
    rows = [json.loads(l) for l in gzip.open(plan["sample_parrot"], "rt", encoding="utf-8")]
    sel = [i for i, r in enumerate(rows) if not a.subset or a.subset in r["subsets"]]
    toks = [min(r["tokens"][plan["model"]], plan["max_len"]) for r in rows]
    units = make_units(len(sel), [toks[i] for i in sel], seed=plan["seed"])
    for u in units:
        u["idx"] = [sel[j] for j in u["idx"]]
    ncfg = {k: dict(plan["nodes"][k]) for k in nodes}
    for k in nodes:
        if k == "parrot":
            ncfg[k]["out"] = lease_dir
        else:
            ncfg[k]["out"] = os.path.join(ncfg[k]["staging"], a.config, "leases")
    sched = Scheduler(units, {k: plan["prior_tok_s"][k] for k in nodes}, target_s=a.target_s or plan["target_s"])
    rec = {"config": a.config, "kind": "independent", "nodes": nodes, "subset": a.subset, "attempt": attempt, "units": len(units),
           "inputs": len(sel), "tokens": sum(u["tokens"] for u in units), "target_s": sched.target_s, "kill": a.kill, "abort_at": a.abort_at,
           "node_cfg": ncfg, "events": [], "leases": {}, "workers": {}}
    T0 = time.time(); rec["t0"] = T0

    def ev(kind, **kw):
        e = {"t": round(time.time() - T0, 3), "ev": kind, **kw}; rec["events"].append(e)
        print(json.dumps(e), flush=True)

    if a.resume:
        tr = time.time(); got = 0
        for lid in sorted(os.listdir(lease_dir)):
            d = os.path.join(lease_dir, lid); lj = os.path.join(d, "LEASE.json")
            if not os.path.exists(lj):
                continue
            man = dict(reversed(l.strip().split("  ", 1)) for l in open(os.path.join(d, "MANIFEST.sha256")) if l.strip())
            if all(sha(os.path.join(d, f)) == h for f, h in man.items()):
                sched.mark_done(json.load(open(lj))["uids"]); got += 1
        ev("resume", leases_reused=got, units_done=len(sched.done), scan_s=round(time.time() - tr, 3))

    rec["probe_start"] = {k: probe(plan["nodes"][k]) for k in nodes}
    evq: queue.Queue = queue.Queue()
    W = {k: Worker(k, ncfg[k], plan, evq, 0, logs) for k in nodes}
    for k in nodes:
        rec["workers"][f"{k}.gen0"] = {"t_launch": round(W[k].t_launch - T0, 3)}
    colq: dict[str, queue.Queue] = {k: queue.Queue() for k in nodes}

    def collector(node):
        n = ncfg[node]
        while True:
            lease = colq[node].get()
            if lease is None:
                return
            lid, t = lease["lid"], time.time()
            dst = os.path.join(lease_dir, lid); ok, nbytes, err = False, 0, ""
            try:
                if n.get("host"):
                    os.makedirs(dst, exist_ok=True)
                    p = subprocess.run(["rsync", "-a", "--partial", "--stats", "-e", " ".join(SSH),
                                        f"{n['host']}:{n['out']}/{lid}/", dst + "/"], capture_output=True, text=True, timeout=600)
                    err = p.stderr[-300:]
                    for line in p.stdout.splitlines():
                        if line.startswith("Total bytes received:"):
                            nbytes = int(line.split(":")[1].strip().replace(",", ""))
                man = dict(reversed(l.strip().split("  ", 1)) for l in open(os.path.join(dst, "MANIFEST.sha256")) if l.strip())
                ok = man == lease["manifest"] and all(sha(os.path.join(dst, f)) == h for f, h in man.items())
            except Exception as e:  # noqa: BLE001
                err = repr(e)[:300]
            evq.put((node, -1, {"ev": "collected", "lid": lid, "ok": ok, "collect_s": round(time.time() - t, 3), "bytes": nbytes, "err": err}))

    for k in nodes:
        threading.Thread(target=collector, args=(k,), daemon=True).start()

    kill_node, kill_frac = (a.kill.split("@")[0], float(a.kill.split("@")[1])) if a.kill else (None, None)
    killed = {"done": False, "t": None, "lid": None}
    restarted = set()
    pending_collect = set()
    idle_since = {}

    def assign(node):
        w = W[node]
        if not w.ready or w.busy or w.dead or node not in sched.alive:
            return
        lease = sched.next_lease(node, time.time())
        if lease is None:
            idle_since.setdefault(node, time.time()); return
        if node in idle_since:
            rec["workers"][f"{node}.gen{w.gen}"].setdefault("idle", []).append([round(idle_since.pop(node) - T0, 3), round(time.time() - T0, 3)])
        w.busy = lease["lid"]
        rec["leases"][lease["lid"]] = {"node": node, "gen": w.gen, "uids": lease["uids"], "n": len(lease["idx"]), "tokens": lease["tokens"],
                                       "t_assign": round(lease["t_assign"] - T0, 3), "expect_s": round(lease["expect_s"], 2), "dup_of": lease["dup_of"]}
        if not w.send({"cmd": "lease", "lid": lease["lid"], "idx": lease["idx"]}):
            w.busy = None; sched.fail(lease["lid"]); rec["leases"][lease["lid"]]["status"] = "send_failed"

    status = "running"
    while True:
        try:
            node, gen, e = evq.get(timeout=2.0)
        except queue.Empty:
            node, gen, e = None, None, None
        now = time.time()
        if e is not None and gen >= 0 and gen != W[node].gen:
            continue                                         # event from a replaced worker
        if e is not None:
            k = e["ev"]; w = W[node]; wk = f"{node}.gen{w.gen}"
            if k == "hello":
                w.pid = e["pid"]; rec["workers"][wk].update({"pid": e["pid"], "host": e["host"], "t_hello": round(now - T0, 3)})
            elif k == "ready":
                w.ready = True; sched.alive.add(node)
                rec["workers"][wk].update({"t_ready": round(now - T0, 3), **{x: e[x] for x in ("verify_s", "load_s", "ready_s", "rss_mb", "cpu",
                                           "throttle", "net", "versions", "load_info", "threads", "batch", "dim")}})
                if gen > 0:
                    ev("restart_ready", node=node, gen=gen, since_kill_s=round(now - (killed["t"] or now), 3), load_s=e["load_s"])
                assign(node)
            elif k == "hb":
                rec["workers"][wk].setdefault("hb", []).append([round(now - T0, 1), e["rss_mb"], e["mhz"], e["temp_c"], e["load1"], e["busy"]])
            elif k == "done":
                lid = e["lid"]; w.busy = None
                if lid in sched.inflight:
                    sched.complete(lid, e["wall_s"])
                L = rec["leases"].setdefault(lid, {})
                L.update({"t_done": round(now - T0, 3), **{x: e[x] for x in ("n", "tokens", "padded", "tokenize_s", "model_s", "write_s",
                          "wall_s", "bytes", "nan", "rss_mb", "temp_max", "mhz_mean", "mhz_min", "throttle")}})
                pending_collect.add(lid); colq[node].put({"lid": lid, "manifest": e["manifest"]})
                assign(node)
            elif k == "collected":
                lid = e["lid"]; pending_collect.discard(lid); L = rec["leases"][lid]
                L.update({"t_collected": round(now - T0, 3), "collect_s": e["collect_s"], "collect_bytes": e["bytes"], "collect_ok": e["ok"]})
                if lid in sched.inflight:
                    if e["ok"]:
                        new = sched.accept(lid); L["status"] = "accepted" if new else "redundant"; L["new_units"] = len(new)
                        with open(os.path.join(lease_dir, lid, "LEASE.json"), "w") as fh:
                            json.dump({"lid": lid, "uids": new, "all_uids": L["uids"], "node": node}, fh)
                    else:
                        sched.fail(lid); L["status"] = "collect_failed"; L["err"] = e["err"]; ev("collect_failed", lid=lid, err=e["err"])
                else:
                    L["status"] = L.get("status") or "late"
            elif k == "eof":
                w.dead = True; w.ready = False; sched.alive.discard(node)
                lost = [lid for lid in sched.leases_of(node) if lid not in pending_collect]
                for lid in lost:
                    sched.fail(lid); rec["leases"][lid]["status"] = "lost"
                rec["workers"][wk].update({"t_eof": round(now - T0, 3), "rc": e.get("rc")})
                if status == "running":
                    ev("worker_exit", node=node, gen=w.gen, rc=e.get("rc"), lost=lost,
                       detect_s=round(now - killed["t"], 3) if killed["t"] and node == kill_node and not killed.get("detected") else None)
                    if node == kill_node and killed["t"] and not killed.get("detected"):
                        killed["detected"] = now
                    if node not in restarted and status == "running":
                        restarted.add(node); g = w.gen + 1
                        W[node] = Worker(node, ncfg[node], plan, evq, g, logs)
                        rec["workers"][f"{node}.gen{g}"] = {"t_launch": round(time.time() - T0, 3)}
                        ev("restart", node=node, gen=g)
                for x in nodes:
                    assign(x)
        # periodic duties
        for x in nodes:
            if W[x].ready and not W[x].busy:
                assign(x)
        for lid, l in list(sched.inflight.items()):
            if lid in pending_collect or rec["leases"].get(lid, {}).get("t_done") is not None:
                continue
            if now - l["t_assign"] > max(4 * l["expect_s"], 300):
                ev("lease_timeout", lid=lid, node=l["node"]); W[l["node"]].p.kill()
        frac = len(sched.done) / len(units)
        if kill_node and not killed["done"] and frac >= kill_frac and W[kill_node].busy and W[kill_node].pid:
            killed.update(done=True, lid=W[kill_node].busy); killed["t"] = W[kill_node].kill_remote()
            ev("kill", node=kill_node, pid=W[kill_node].pid, lid=killed["lid"], frac=round(frac, 3),
               lease_age_s=round(killed["t"] - sched.inflight[killed["lid"]]["t_assign"], 3) if killed["lid"] in sched.inflight else None)
        if a.abort_at and frac >= a.abort_at and status == "running":
            ev("abort", frac=round(frac, 3)); rec["status"] = "aborted"; rec["t_end"] = time.time(); rec["wall_s"] = round(rec["t_end"] - T0, 3)
            with open(out_json, "w") as fh:
                json.dump(rec, fh, indent=1)
            os._exit(3)
        if all(W[x].dead for x in nodes) and status == "running":
            status = "failed"; rec["t_finish"] = round(now - T0, 3); ev("all_workers_dead", done_units=len(sched.done)); break
        if sched.finished() and not pending_collect and status == "running":
            status = "finished"; rec["t_finish"] = round(now - T0, 3); ev("finished", leases=len(rec["leases"]))
            for x in nodes:
                w = W[x]
                if w.busy and not w.dead:
                    w.kill_remote(); rec["leases"][w.busy]["status"] = "cancelled_redundant"
                else:
                    w.send({"cmd": "exit"})
            break
    # collect the final worker messages (bye: samples, throttle, net) for a short while
    t_end = time.time() + 45; alive = {x for x in nodes if not W[x].dead}
    while alive and time.time() < t_end:
        try:
            node, gen, e = evq.get(timeout=1.0)
        except queue.Empty:
            continue
        if gen != W[node].gen:
            continue
        if e["ev"] == "bye":
            rec["workers"][f"{node}.gen{gen}"].update({"bye_throttle": e["throttle"], "bye_net": e["net"], "samples": e["samples"]})
        elif e["ev"] == "eof":
            alive.discard(node)
    for k in nodes:
        colq[k].put(None)
    rec["probe_end"] = {k: probe(plan["nodes"][k]) for k in nodes}
    rec["sched_history"] = sched.history; rec["status"] = status
    rec["t_end"] = time.time(); rec["wall_s"] = round(rec["t_finish"], 3)
    with open(out_json, "w") as fh:
        json.dump(rec, fh, indent=1)
    print(json.dumps({"config": a.config, "status": status, "wall_s": rec["wall_s"], "leases": len(rec["leases"])}), flush=True)
    return 0 if status == "finished" else 1


if __name__ == "__main__":
    raise SystemExit(main())

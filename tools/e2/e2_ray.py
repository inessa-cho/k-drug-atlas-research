#!/usr/bin/env python3
"""E2 Ray distributed inference (configuration C). Driver runs on Parrot with the existing Ray venv (not modified):

  ~/Venvs/ray-head/bin/python -I e2_ray.py --config C3 --nodes parrot,darek,marek --plan plan_e2.json --work <dir>
      [--subset S2000] [--kill marek@0.3]

The Ray venvs have no numpy/torch and are not changed, so each actor (one per node, num_cpus = node threads, pinned with
the node:<ip> resource) runs e2_worker.py as a child process with the node's kda-embed python, over a pipe. Ray does
the scheduling, placement, failure detection (RayActorError) and result transport: run() returns the lease files as
bytes through the object store and the driver writes them to <work>/leases/<lid>/, verifies the MANIFEST, then
LEASE.json. Same dynamic distribution as the independent workers (e2_sched). --kill: SIGKILL the actor process and its
worker child on that node at done fraction f, detect via Ray, start a replacement actor once.
Ray temp-dir, spill, start scripts and the cluster are not touched.
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from e2_coord import SSH, probe, sha  # noqa: E402
from e2_sched import Scheduler, make_units  # noqa: E402

import ray  # noqa: E402


@ray.remote(max_restarts=0, max_task_retries=0)
class EmbedActor:
    def __init__(self, node: str, n: dict, model: str, errlog: str):
        import socket
        self.t_init = time.time(); self.node = node; self.hb = []
        args = ["--node", node, "--key", model, "--sources", n["sources"], "--hf-home", n["hf_home"], "--sample", n["sample"],
                "--out", n["out"], "--threads", str(n["threads"]), "--batch", str(n["batch"]), "--e1-code", n["e1_code"]]
        env = {**os.environ, "HF_HUB_OFFLINE": "1", "OMP_NUM_THREADS": str(n["threads"]), "MKL_NUM_THREADS": str(n["threads"]),
               "TOKENIZERS_PARALLELISM": "false"}
        os.makedirs(os.path.dirname(errlog), exist_ok=True)
        self.p = subprocess.Popen([n["python"], "-I", n["worker"]] + args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=open(errlog, "ab"), text=True, bufsize=1, env=env)
        self.out = n["out"]; self.host = socket.gethostname()
        self.hello = self._until("hello"); self.ready = self._until("ready"); self.t_ready = time.time()

    def _until(self, kind):
        while True:
            line = self.p.stdout.readline()
            if not line:
                raise RuntimeError(f"worker on {self.node} exited (rc={self.p.poll()}) while waiting for {kind}")
            e = json.loads(line)
            if e["ev"] == kind:
                return e
            if e["ev"] == "hb":
                self.hb.append([e["t"], e["rss_mb"], e["mhz"], e["temp_c"], e["load1"], e["busy"]])

    def info(self):
        return {"actor_pid": os.getpid(), "worker_pid": self.hello["pid"], "host": self.host, "t_init": self.t_init,
                "t_ready": self.t_ready, "ready": self.ready}

    def run(self, lid: str, idx: list):
        t = time.time()
        self.p.stdin.write(json.dumps({"cmd": "lease", "lid": lid, "idx": idx}) + "\n"); self.p.stdin.flush()
        d = self._until("done")
        t_read = time.time()
        files = {}
        for f in ("vectors.npy", "ids.txt", "MANIFEST.sha256"):
            with open(os.path.join(self.out, lid, f), "rb") as fh:
                files[f] = fh.read()
        return {"done": d, "files": files, "actor_s": round(time.time() - t, 3), "read_s": round(time.time() - t_read, 3),
                "t_return": time.time()}

    def stop(self):
        hb = self.hb
        try:
            self.p.stdin.write(json.dumps({"cmd": "exit"}) + "\n"); self.p.stdin.flush()
            bye = self._until("bye")
        except Exception as e:  # noqa: BLE001
            bye = {"error": repr(e)}
        return {"bye": bye, "hb": hb}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", required=True); ap.add_argument("--nodes", required=True); ap.add_argument("--plan", required=True)
    ap.add_argument("--work", required=True); ap.add_argument("--subset"); ap.add_argument("--kill"); ap.add_argument("--target-s", type=float)
    a = ap.parse_args()
    plan = json.load(open(a.plan)); nodes = a.nodes.split(",")
    work = a.work; lease_dir = os.path.join(work, "leases"); os.makedirs(lease_dir, exist_ok=True)
    rows = [json.loads(l) for l in gzip.open(plan["sample_parrot"], "rt", encoding="utf-8")]
    sel = [i for i, r in enumerate(rows) if not a.subset or a.subset in r["subsets"]]
    toks = [min(r["tokens"][plan["model"]], plan["max_len"]) for r in rows]
    units = make_units(len(sel), [toks[i] for i in sel], seed=plan["seed"])
    for u in units:
        u["idx"] = [sel[j] for j in u["idx"]]
    ncfg = {}
    for k in nodes:
        n = dict(plan["nodes"][k]); n["python"] = n["python"]
        n["out"] = os.path.join(n["staging"], a.config, "ray-leases")
        n["errlog"] = os.path.join(n["staging"], a.config, "logs", f"{k}.worker.stderr.txt")
        ncfg[k] = n
    sched = Scheduler(units, {k: plan["prior_tok_s"][k] for k in nodes}, target_s=a.target_s or plan["target_s"])
    rec = {"config": a.config, "kind": "ray", "nodes": nodes, "subset": a.subset, "attempt": 1, "units": len(units), "inputs": len(sel),
           "tokens": sum(u["tokens"] for u in units), "target_s": sched.target_s, "kill": a.kill, "node_cfg": ncfg, "events": [],
           "leases": {}, "workers": {}}
    T0 = time.time(); rec["t0"] = T0

    def ev(kind, **kw):
        e = {"t": round(time.time() - T0, 3), "ev": kind, **kw}; rec["events"].append(e)
        print(json.dumps(e), flush=True)

    rec["probe_start"] = {k: probe(plan["nodes"][k]) for k in nodes}
    t = time.time()
    ray.init(address=plan["ray_address"], log_to_driver=False, namespace="kda-e2")
    rec["ray_init_s"] = round(time.time() - t, 3); rec["ray_version"] = ray.__version__
    rec["cluster_resources"] = {k: v for k, v in ray.cluster_resources().items() if not k.startswith("node:__")}

    actors, gen, pend = {}, {k: 0 for k in nodes}, {}

    def create(k):
        n = ncfg[k]; g = gen[k]
        act = EmbedActor.options(num_cpus=n["threads"], resources={f"node:{n['ip']}": 0.001}, name=f"e2-{a.config}-{k}-g{g}",
                                 max_concurrency=1).remote(k, n, plan["model"], n["errlog"])
        actors[k] = act; rec["workers"][f"{k}.gen{g}"] = {"t_launch": round(time.time() - T0, 3)}
        pend[act.info.remote()] = k

    for k in nodes:
        create(k)
    inflight = {}                    # ref -> (node, lid)
    busy = {k: None for k in nodes}
    info = {}
    kill_node, kill_frac = (a.kill.split("@")[0], float(a.kill.split("@")[1])) if a.kill else (None, None)
    killed = {"done": False, "t": None}
    restarted = set(); status = "running"; idle_since = {}

    def assign(k):
        if k not in sched.alive or busy[k]:
            return
        lease = sched.next_lease(k, time.time())
        if lease is None:
            idle_since.setdefault(k, time.time()); return
        if k in idle_since:
            rec["workers"][f"{k}.gen{gen[k]}"].setdefault("idle", []).append([round(idle_since.pop(k) - T0, 3), round(time.time() - T0, 3)])
        busy[k] = lease["lid"]
        rec["leases"][lease["lid"]] = {"node": k, "gen": gen[k], "uids": lease["uids"], "n": len(lease["idx"]), "tokens": lease["tokens"],
                                       "t_assign": round(lease["t_assign"] - T0, 3), "expect_s": round(lease["expect_s"], 2), "dup_of": lease["dup_of"]}
        inflight[actors[k].run.remote(lease["lid"], lease["idx"])] = (k, lease["lid"])

    def node_failed(k, why):
        sched.alive.discard(k); lid = busy[k]; busy[k] = None
        for r, (kk, l) in list(inflight.items()):
            if kk == k:
                inflight.pop(r)
        lost = [l for l in sched.leases_of(k)]
        for l in lost:
            sched.fail(l); rec["leases"][l]["status"] = "lost"
        now = time.time()
        ev("actor_failed", node=k, gen=gen[k], why=why[:300], lost=lost,
           detect_s=round(now - killed["t"], 3) if killed["t"] and k == kill_node and not killed.get("detected") else None)
        if k == kill_node and killed["t"]:
            killed["detected"] = now
        rec["workers"][f"{k}.gen{gen[k]}"]["t_failed"] = round(now - T0, 3)
        if k not in restarted:
            restarted.add(k); gen[k] += 1
            try:
                ray.kill(actors[k])
            except Exception:  # noqa: BLE001
                pass
            create(k); ev("restart", node=k, gen=gen[k])
        for x in nodes:
            assign(x)

    while status == "running":
        refs = list(inflight) + list(pend)
        done, _ = ray.wait(refs, num_returns=1, timeout=2.0) if refs else ([], [])
        now = time.time()
        for r in done:
            if r in pend:
                k = pend.pop(r)
                try:
                    inf = ray.get(r)
                except Exception as e:  # noqa: BLE001
                    ev("actor_start_failed", node=k, err=repr(e)[:300]); continue
                info[k] = inf; wk = f"{k}.gen{gen[k]}"
                rec["workers"][wk].update({"t_ready": round(now - T0, 3), "actor_pid": inf["actor_pid"], "pid": inf["worker_pid"], "host": inf["host"],
                                           "actor_init_to_ready_s": round(inf["t_ready"] - inf["t_init"], 3),
                                           **{x: inf["ready"][x] for x in ("verify_s", "load_s", "ready_s", "rss_mb", "cpu", "throttle", "net",
                                                                            "versions", "load_info", "threads", "batch", "dim")}})
                sched.alive.add(k)
                if gen[k] > 0:
                    ev("restart_ready", node=k, gen=gen[k], since_kill_s=round(now - (killed["t"] or now), 3), load_s=inf["ready"]["load_s"])
                assign(k); continue
            k, lid = inflight.pop(r)
            try:
                res = ray.get(r)
            except Exception as e:  # noqa: BLE001  (RayActorError, worker exit, ...)
                node_failed(k, repr(e)); continue
            t_got = time.time(); busy[k] = None
            d = res["done"]; L = rec["leases"][lid]
            L.update({"t_done": round(d["t"] - T0, 3), "t_received": round(t_got - T0, 3), "ray_transfer_s": round(t_got - res["t_return"], 3),
                      "actor_s": res["actor_s"], **{x: d[x] for x in ("n", "tokens", "padded", "tokenize_s", "model_s", "write_s", "wall_s",
                                                                      "bytes", "nan", "rss_mb", "temp_max", "mhz_mean", "mhz_min", "throttle")}})
            if lid in sched.inflight:
                sched.complete(lid, d["wall_s"])
            dst = os.path.join(lease_dir, lid); os.makedirs(dst, exist_ok=True); tw = time.time()
            for f, b in res["files"].items():
                with open(os.path.join(dst, f), "wb") as fh:
                    fh.write(b)
            man = dict(reversed(l.strip().split("  ", 1)) for l in open(os.path.join(dst, "MANIFEST.sha256")) if l.strip())
            ok = man == d["manifest"] and all(sha(os.path.join(dst, f)) == h for f, h in man.items())
            L.update({"collect_s": round(time.time() - tw, 3), "collect_bytes": sum(len(b) for b in res["files"].values()), "collect_ok": ok,
                      "t_collected": round(time.time() - T0, 3)})
            if lid in sched.inflight:
                if ok:
                    new = sched.accept(lid); L["status"] = "accepted" if new else "redundant"; L["new_units"] = len(new)
                    with open(os.path.join(dst, "LEASE.json"), "w") as fh:
                        json.dump({"lid": lid, "uids": new, "all_uids": L["uids"], "node": k}, fh)
                else:
                    sched.fail(lid); L["status"] = "collect_failed"; ev("collect_failed", lid=lid)
            else:
                L["status"] = "late"
            assign(k)
        for x in nodes:
            assign(x)
        for lid, l in list(sched.inflight.items()):
            if now - l["t_assign"] > max(4 * l["expect_s"], 300) and busy.get(l["node"]) == lid:
                ev("lease_timeout", lid=lid, node=l["node"]); ray.kill(actors[l["node"]])
        frac = len(sched.done) / len(units)
        if kill_node and not killed["done"] and frac >= kill_frac and busy.get(kill_node) and kill_node in info:
            inf = info[kill_node]; n = plan["nodes"][kill_node]
            killed["done"] = True; killed["t"] = time.time()
            cmd = f"kill -9 {int(inf['actor_pid'])} {int(inf['worker_pid'])}"
            if n.get("host"):
                subprocess.run(SSH + ["-n", n["host"], cmd], timeout=30)
            else:
                subprocess.run(["bash", "-c", cmd], timeout=30)
            ev("kill", node=kill_node, actor_pid=inf["actor_pid"], worker_pid=inf["worker_pid"], lid=busy[kill_node], frac=round(frac, 3))
        if sched.finished():
            status = "finished"; rec["t_finish"] = round(now - T0, 3); ev("finished", leases=len(rec["leases"]))
        elif not sched.alive and not pend:
            status = "failed"; rec["t_finish"] = round(now - T0, 3); ev("all_actors_dead", done_units=len(sched.done))
    stops = {}
    for k in nodes:
        if busy[k]:
            rec["leases"][busy[k]]["status"] = "cancelled_redundant"; ray.kill(actors[k])
        elif k in sched.alive:
            stops[k] = actors[k].stop.remote()
    for k, r in stops.items():
        try:
            s = ray.get(r, timeout=60)
            rec["workers"][f"{k}.gen{gen[k]}"].update({"bye_throttle": s["bye"].get("throttle"), "bye_net": s["bye"].get("net"),
                                                       "samples": s["bye"].get("samples"), "hb": s["hb"]})
        except Exception as e:  # noqa: BLE001
            rec["workers"][f"{k}.gen{gen[k]}"]["stop_error"] = repr(e)[:300]
        ray.kill(actors[k])
    rec["probe_end"] = {k: probe(plan["nodes"][k]) for k in nodes}
    rec["sched_history"] = sched.history; rec["status"] = status
    rec["t_end"] = time.time(); rec["wall_s"] = rec["t_finish"]
    with open(os.path.join(work, "run.json"), "w") as fh:
        json.dump(rec, fh, indent=1)
    ray.shutdown()
    print(json.dumps({"config": a.config, "status": status, "wall_s": rec["wall_s"], "leases": len(rec["leases"])}), flush=True)
    return 0 if status == "finished" else 1


if __name__ == "__main__":
    raise SystemExit(main())

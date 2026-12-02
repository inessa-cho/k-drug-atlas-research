#!/usr/bin/env python3
"""E2 analysis (kda-embed venv on Parrot): per phase throughput, per-node utilisation, cost breakdown, resources,
fault recovery, vector consistency (vs A and vs E1), full-corpus projection.

  ~/Venvs/kda-embed/bin/python -I e2_analyze.py --plan plan_e2.json --e1 <E1 run dir> --out reports/e2_report.json

Cost terms per phase (seconds from coordinator start):
  startup   = last node ready                      (process start, weight verify, model load)
  steady    = startup -> queue empty (last lease handed out, excluding speculative duplicates)
  tail      = queue empty -> every unit verified at Parrot (finish)
  capacity  = sum over nodes of the node's median lease tok/s;  efficiency = tokens / (finish - startup) / capacity
Corpus projection: V1 M4 tokens (H4, 51,276,554) / (tokens / (finish - startup)) + startup.
"""
from __future__ import annotations

import argparse
import json
import os
import statistics as st

import numpy as np

CORPUS_TOKENS_M4 = 51276554


def load_vecs(work: str, run: dict) -> dict:
    out = {}
    for lid, L in run["leases"].items():
        if L.get("status") not in ("accepted", "redundant"):
            continue
        d = os.path.join(work, "leases", lid)
        if not os.path.exists(os.path.join(d, "vectors.npy")):
            continue
        v = np.load(os.path.join(d, "vectors.npy")); ids = open(os.path.join(d, "ids.txt")).read().split()
        for i, x in zip(ids, v):
            out.setdefault(i, []).append((L["node"], lid, L["status"], x))
    return out


def cos_stats(pairs):
    if not pairs:
        return None
    a = np.array([p[0] for p in pairs], dtype=np.float64); b = np.array([p[1] for p in pairs], dtype=np.float64)
    c = (a * b).sum(1) / (np.linalg.norm(a, axis=1) * np.linalg.norm(b, axis=1))
    return {"n": len(pairs), "cos_min": float(c.min()), "cos_mean": float(c.mean()), "max_abs": float(np.abs(a - b).max())}


def phase_summary(run: dict) -> dict:
    nodes = run["nodes"]; fin = run.get("t_finish") or run.get("wall_s")
    ws = {k: v for k, v in run["workers"].items()}
    ready = [v["t_ready"] for k, v in ws.items() if k.endswith(".gen0") and v.get("t_ready") is not None]
    startup = max(ready) if ready else None
    leases = run["leases"]
    real = [L for L in leases.values() if not L.get("dup_of")]
    q_empty = max((L["t_assign"] for L in real), default=None)
    per = {}
    for k in nodes:
        ls = [L for L in leases.values() if L["node"] == k and L.get("t_done") is not None]
        acc = [L for L in ls if L.get("status") == "accepted"]
        rates = [L["tokens"] / L["wall_s"] for L in ls if L.get("wall_s")]
        g0 = ws.get(f"{k}.gen0", {})
        hb = [h for kk, v in ws.items() if kk.startswith(k + ".") for h in v.get("hb", [])]
        rss = [L.get("rss_mb") or 0 for L in ls] + [h[1] or 0 for h in hb]
        temps = [L["temp_max"] for L in ls if L.get("temp_max")] + [h[3] for h in hb if h[3]]
        mhz = [L["mhz_mean"] for L in ls if L.get("mhz_mean")]; mzmin = [L["mhz_min"] for L in ls if L.get("mhz_min")]
        ps, pe = run.get("probe_start", {}).get(k, {}), run.get("probe_end", {}).get(k, {})
        busy = sum(L["wall_s"] for L in ls)
        last_done = max((L["t_done"] for L in ls), default=None)
        per[k] = {"leases": len(ls), "accepted": len(acc), "redundant": sum(1 for L in ls if L.get("status") == "redundant"),
                  "lost": sum(1 for L in leases.values() if L["node"] == k and L.get("status") == "lost"),
                  "dups_run": sum(1 for L in ls if L.get("dup_of")),
                  "tokens_accepted": sum(L["tokens"] for L in acc), "inputs_accepted": sum(L["n"] for L in acc),
                  "tok_s_median": round(st.median(rates), 1) if rates else None, "tok_s_min": round(min(rates), 1) if rates else None,
                  "tok_s_max": round(max(rates), 1) if rates else None,
                  "startup": {x: g0.get(x) for x in ("t_launch", "t_hello", "t_ready", "verify_s", "load_s", "ready_s", "rss_mb",
                                                      "actor_init_to_ready_s")},
                  "busy_s": round(busy, 1), "utilisation": round(busy / (fin - g0["t_ready"]), 3) if fin and g0.get("t_ready") is not None else None,
                  "idle_tail_s": round(fin - last_done, 1) if fin and last_done is not None else None,
                  "peak_rss_mb": max(rss) if rss else None, "temp_max_c": max(temps) if temps else None,
                  "mhz_mean": round(st.mean(mhz)) if mhz else None, "mhz_min": min(mzmin) if mzmin else None,
                  "throttle_core_delta": (pe.get("throttle_core", 0) - ps.get("throttle_core", 0)) if pe else None,
                  "throttle_pkg_delta": (pe.get("throttle_package", 0) - ps.get("throttle_package", 0)) if pe else None,
                  "net_rx_mb": round((pe.get("net_rx", 0) - ps.get("net_rx", 0)) / 1e6, 2) if pe else None,
                  "net_tx_mb": round((pe.get("net_tx", 0) - ps.get("net_tx", 0)) / 1e6, 2) if pe else None,
                  "collect_s_sum": round(sum(L.get("collect_s") or 0 for L in ls), 2),
                  "collect_bytes": sum(L.get("collect_bytes") or 0 for L in ls),
                  "collect_lag_max_s": round(max(((L.get("t_collected") or L["t_done"]) - L["t_done"]) for L in ls), 3) if ls else None,
                  "ray_transfer_s_sum": round(sum(L.get("ray_transfer_s") or 0 for L in ls), 3) if run["kind"] == "ray" else None,
                  "write_s_sum": round(sum(L.get("write_s") or 0 for L in ls), 2),
                  "tokenize_s_sum": round(sum(L.get("tokenize_s") or 0 for L in ls), 2)}
    cap = sum(p["tok_s_median"] or 0 for p in per.values())
    done_tok = sum(p["tokens_accepted"] for p in per.values())      # this attempt only (resume / abort aware)
    eff_rate = done_tok / (fin - startup) if fin and startup is not None and fin > startup else None
    return {"kind": run["kind"], "nodes": nodes, "status": run["status"], "inputs": run["inputs"], "tokens": run["tokens"], "units": run["units"],
            "tokens_this_attempt": done_tok, "inputs_this_attempt": sum(p["inputs_accepted"] for p in per.values()),
            "wall_s": round(fin, 1) if fin else None, "tok_per_s": round(done_tok / fin, 1) if fin else None,
            "inputs_per_s": round(sum(p["inputs_accepted"] for p in per.values()) / fin, 3) if fin else None,
            "startup_s": round(startup, 2) if startup is not None else None, "queue_empty_s": round(q_empty, 1) if q_empty else None,
            "steady_s": round(q_empty - startup, 1) if q_empty and startup is not None else None,
            "tail_s": round(fin - q_empty, 1) if fin and q_empty else None,
            "rate_after_startup": round(eff_rate, 1) if eff_rate else None, "capacity_tok_s": round(cap, 1),
            "efficiency": round(eff_rate / cap, 3) if eff_rate and cap else None,
            "leases": len(leases), "speculative": sum(1 for L in leases.values() if L.get("dup_of")),
            "ray_init_s": run.get("ray_init_s"), "events": [e for e in run["events"] if e["ev"] not in ("finished",)],
            "per_node": per,
            "corpus_hours": round((CORPUS_TOKENS_M4 / eff_rate + (startup or 0)) / 3600, 2) if eff_rate else None}


def main() -> int:
    ap = argparse.ArgumentParser(); ap.add_argument("--plan", required=True); ap.add_argument("--e1", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    plan = json.load(open(a.plan)); W = plan["work"]
    rep = {"version": "e2-v1", "phases": {}, "consistency": {}, "fault": {}}
    tj = os.path.join(W, "transfer.json")
    if os.path.exists(tj):
        t = json.load(open(tj))
        rep["transfer"] = {k: (v if not isinstance(v, dict) else {x: y for x, y in v.items() if x not in ("verify",)}) for k, v in t.items()
                           if k != "code_sha256"}
        m = t["model_to_darek"]; rep["transfer"]["model_to_darek_MBps"] = round(m["bytes_sent"] / 1e6 / m["s"], 2) if m["s"] else None
    runs, vecs = {}, {}
    for p in plan["phases"]:
        d = os.path.join(W, p["name"])
        files = sorted(f for f in os.listdir(d) if f.startswith("run") and f.endswith(".json")) if os.path.isdir(d) else []
        for f in files:
            run = json.load(open(os.path.join(d, f))); name = p["name"] if f == "run.json" else f"{p['name']}:{f[4:-5]}"
            runs[name] = run
            if run.get("t_finish") is None and run.get("wall_s") is not None:
                run["t_finish"] = run["wall_s"]
            rep["phases"][name] = phase_summary(run)
            cd = os.path.join(d, "cooldown.json")
            if os.path.exists(cd) and f == "run.json":
                c = json.load(open(cd)); rep["phases"][name]["cooldown_s"] = c["s"]
                rep["phases"][name]["start_temp_c"] = {k: v.get("temp_c") for k, v in c["probe"].items()}
        if files:
            vecs[p["name"]] = load_vecs(d, runs[p["name"]] if p["name"] in runs else runs[f"{p['name']}:{files[-1][4:-5]}"])
    A = rep["phases"].get("A", {}).get("wall_s")
    for n, s in rep["phases"].items():
        if A and s.get("wall_s") and ":" not in n and s["inputs"] == rep["phases"]["A"]["inputs"]:
            s["speedup_vs_A"] = round(A / s["wall_s"], 3)
    # consistency: every phase vs A (first vector per input), by computing node; duplicates (winner vs loser)
    if "A" in vecs:
        ref = {i: v[0][3] for i, v in vecs["A"].items()}
        for n, V in vecs.items():
            if n == "A":
                continue
            by = {}
            for i, lst in V.items():
                if i in ref:
                    for node, lid, stt, x in lst:
                        by.setdefault(node, []).append((ref[i], x))
            rep["consistency"][f"{n} vs A"] = {node: cos_stats(pr) for node, pr in by.items()}
    for n, V in vecs.items():
        dup = [(lst[0][3], lst[1][3]) for lst in V.values() if len(lst) > 1]
        if dup:
            rep["consistency"][f"{n} duplicate leases (winner vs loser)"] = cos_stats(dup)
    e1d = os.path.join(a.e1, "shard-0001", "groups", "P-M4-torch")
    if "A" in vecs and os.path.exists(os.path.join(e1d, "main.npy")):
        v1 = np.load(os.path.join(e1d, "main.npy")); i1 = open(os.path.join(e1d, "main.ids.txt")).read().split()
        rep["consistency"]["A vs E1 P-M4-torch main (bs1)"] = cos_stats([(x, vecs["A"][i][0][3]) for i, x in zip(i1, v1) if i in vecs["A"]])
    # fault recovery
    for n, run in runs.items():
        if not run.get("kill") and not run.get("abort_at") and not n.startswith("FB:"):
            continue
        evs = run["events"]; kill = next((e for e in evs if e["ev"] == "kill"), None)
        det = next((e for e in evs if e["ev"] in ("worker_exit", "actor_failed") and e.get("detect_s") is not None), None)
        rr = next((e for e in evs if e["ev"] == "restart_ready"), None)
        lost = [x for e in evs if e["ev"] in ("worker_exit", "actor_failed") for x in e.get("lost", [])]
        rep["fault"][n] = {"kill": kill, "detect_s": det["detect_s"] if det else None, "restart_ready_since_kill_s": rr["since_kill_s"] if rr else None,
                           "restart_load_s": rr["load_s"] if rr else None, "lost_leases": lost,
                           "lost_tokens": sum(run["leases"][x]["tokens"] for x in lost if x in run["leases"]),
                           "lost_compute_s": kill.get("lease_age_s") if kill else None,
                           "abort": next((e for e in evs if e["ev"] == "abort"), None), "resume": next((e for e in evs if e["ev"] == "resume"), None),
                           "wall_s": rep["phases"][n]["wall_s"], "status": run["status"]}
    fbo = os.path.join(W, "FB", "orphans.json")
    if os.path.exists(fbo):
        rep["fault"]["FB orphan wait"] = json.load(open(fbo))
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    with open(a.out, "w") as fh:
        json.dump(rep, fh, indent=1, sort_keys=True, default=str)
    for n, s in rep["phases"].items():
        print(n, s["status"], s["wall_s"], s["tok_per_s"], s.get("speedup_vs_A"), s["efficiency"], s["startup_s"], s["tail_s"],
              {k: (v["tok_s_median"], v["accepted"], v["utilisation"]) for k, v in s["per_node"].items()})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

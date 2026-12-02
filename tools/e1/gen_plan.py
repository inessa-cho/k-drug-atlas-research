#!/usr/bin/env python3
"""Generate plan_e1.json (E1 benchmark matrix). Stdlib only.

  python3 gen_plan.py --run-id k-drug-atlas-20261128-e1-bench-01 > plan_e1.json

Parrot (4C/8T AVX2+FMA), per model M4, M3, M5 (fastest first):
  torch-fp32  batch 1 on S100, batch sweep 4/8/16/32 on S300 @4 threads -> threads 1/2/4(ref)/8 on S100 @best batch -> main S2000 @best
  ort-fp32    batch sweep 8/16/32 on S300 @4 -> threads 4(ref)/8 on S100 @best
  ort-int8rr  models in --int8-pass (passed the S100 cosine gate): sweep 8/16/32, threads 4/8, main S2000 (+M3 stability),
              plus int8u8 on S300; other models: S300 batch 16 only (speed/error record)
  M3 also: 10-minute stability run (S100 repeated) for torch-fp32
  M4 bf16 compute check: 8 inputs (S100 head), torch bf16 (CPU has no BF16/FP16 arithmetic: expected slow)
Marek (2C/4T, AVX only — no AVX2/FMA), M4 and M3:
  torch-fp32  batch 8/16 on S300 @2 -> threads 1/2(ref)/4 on S100 @best ; M4: 10-minute stability
  (no ORT on Marek: INT8 failed the gate, FP32 ONNX export needs >7GB RAM there; exports are made on Parrot)
Darek: not installed (E2 approval).
"""
import os
import argparse
import json

P_HOME = "~"
M_HOME = "~"


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--run-id", required=True)
    ap.add_argument("--int8-pass", default="", help="models whose INT8 (all MatMul, reduce_range) passed the cosine gate")
    a = ap.parse_args()
    pw = f"{P_HOME}/.cache/research-staging/{a.run_id}/.work/main"
    mw = f"{M_HOME}/research-scratch/temporary/{a.run_id}-marek"
    nodes = {
        "parrot": {"python": f"{P_HOME}/Venvs/kda-embed/bin/python", "hf_home": f"{P_HOME}/.cache/kda-models",
                   "derived": f"{P_HOME}/.cache/kda-models/derived", "sample": f"{pw}/input/sample.jsonl.gz", "work": pw,
                   "code": f"{P_HOME}/.local/lib/kda-e1", "threads": 4},
        "marek": {"host": os.environ.get("KDA_SSH_MAREK", "user@marek"), "python": f"{M_HOME}/Venvs/kda-embed/bin/python",
                  "hf_home": f"{M_HOME}/research-scratch/model-cache", "derived": f"{M_HOME}/research-scratch/model-cache/derived",
                  "sample": f"{mw}/input/sample.jsonl.gz", "work": mw, "code": f"{M_HOME}/.local/lib/kda-e1", "threads": 2},
    }
    G = []

    def grp(node, model, backend, precision, runs):
        n = nodes[node]
        gid = f"{node[0].upper()}-{model}-" + {("torch", "fp32"): "torch", ("ort", "fp32"): "ort32", ("ort", "int8rr"): "ort8", ("ort", "int8u8"): "ort8u",
                                                ("torch", "bf16"): "bf16"}[(backend, precision)]
        g = {"gid": gid, "node": node, "model": model, "backend": backend, "precision": precision, "runs": runs}
        if backend == "ort":
            g["onnx"] = f"{n['derived']}/{model}/{precision}/model.onnx"
        G.append(g)

    def R(rid, subset, batch, threads, sweep=False, **kw):
        return {"rid": rid, "subset": subset, "batch": batch, "threads": threads, "sweep": sweep, "save": True, **kw}

    INT8_PASS = set(a.int8_pass.split(",")) if a.int8_pass else set()
    MEM = {"M4": 2500, "M3": 4000, "M5": 4500}       # MemAvailable (MB) required before a group starts
    for m in ("M4", "M3", "M5"):
        t = 4
        torch_runs = [R("bs-1", "S100", 1, t, sweep=True)] + [R(f"bs-{b}", "S300", b, t, sweep=True) for b in (4, 8, 16, 32)]
        torch_runs += [R("th-ref", "S100", "best", t)] + [R(f"th-{x}", "S100", "best", x) for x in (1, 2, 8)]
        torch_runs += [R("main", "S2000", "best", t)]
        if m == "M3":
            torch_runs += [R("stability", "S100", "best", t, repeat_s=600, save=False)]
        grp("parrot", m, "torch", "fp32", torch_runs)
        grp("parrot", m, "ort", "fp32", [R(f"bs-{b}", "S300", b, t, sweep=True) for b in (8, 16, 32)]
            + [R("th-ref", "S100", "best", t), R("th-8", "S100", "best", 8)])
        # INT8: dynamic quantization failed the >=0.99 cosine gate in the sensitivity check (no VNNI on any node);
        # the fastest variant (all MatMul weights, QInt8 per channel, reduce_range) is measured once for speed + error.
        if m in INT8_PASS:     # passed the >=0.99 gate on S100 (int8_sensitivity.py): full INT8 measurement
            grp("parrot", m, "ort", "int8rr", [R(f"bs-{b}", "S300", b, t, sweep=True) for b in (8, 16, 32)]
                + [R("th-ref", "S100", "best", t), R("th-8", "S100", "best", 8), R("main", "S2000", "best", t)]
                + ([R("stability", "S100", "best", t, repeat_s=600, save=False)] if m == "M3" else []))
            grp("parrot", m, "ort", "int8u8", [R("bs-16", "S300", 16, t)])
        else:
            grp("parrot", m, "ort", "int8rr", [R("bs-16", "S300", 16, t)])
    grp("parrot", "M4", "torch", "bf16", [R("bf16", "S100", 8, 4, limit=8)])
    for m in ("M4", "M3"):
        t = 2
        runs = [R(f"bs-{b}", "S300", b, t, sweep=True) for b in (8, 16)]
        runs += [R("th-ref", "S100", "best", t)] + [R(f"th-{x}", "S100", "best", x) for x in (1, 4)]
        if m == "M4":
            runs += [R("stability", "S100", "best", t, repeat_s=600, save=False)]
        grp("marek", m, "torch", "fp32", runs)
    for g in G:
        g["min_mem_avail_mb"] = MEM[g["model"]]
    print(json.dumps({"run_id": a.run_id, "nodes": nodes, "groups": G}, indent=1))


if __name__ == "__main__":
    main()

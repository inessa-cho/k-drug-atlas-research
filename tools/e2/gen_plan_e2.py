#!/usr/bin/env python3
"""Generate plan_e2.json (E2 distributed embedding benchmark). Stdlib only.

  python3 gen_plan_e2.py --run-id k-drug-atlas-20261129-e2-bench-01 > plan_e2.json

Model M4 (gte-multilingual-base), torch FP32, batch 8, threads = physical cores (Parrot 4, Darek 2, Marek 2).
Input: S10K (E1 S2000 + 8,000 proportional, sample.jsonl.gz). Phases (in order, cooldown before each):
  A   Parrot alone                      (independent worker, local process)
  B2  Parrot + Darek                    independent workers, Parrot lease queue, rsync collection
  B3  Parrot + Darek + Marek            "
  C2  Ray: Parrot + Darek               actors pinned per node, object-store results
  C3  Ray: Parrot + Darek + Marek       "
  FB  failure/recovery, independent: B3 on S2000, SIGKILL Marek worker at 30 %, coordinator abort at 60 %, then --resume
  FC  failure/recovery, Ray: C3 on S2000, SIGKILL Marek actor + worker at 30 %
Priors (tokens/s, replaced by the first measured lease): Parrot 738 and Marek 167 (E1, batch 8), Darek 360 (E2 smoke, S300 leases).
"""
import argparse
import json
import os

H = {"parrot": "~", "darek": "~", "marek": "~"}


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--run-id", required=True); a = ap.parse_args()
    R = a.run_id
    pw = f"{H['parrot']}/.cache/research-staging/{R}/.work"
    st = {"parrot": f"{pw}/node-parrot", "darek": f"{H['darek']}/.cache/research-staging/{R}",
          "marek": f"{H['marek']}/research-scratch/temporary/{R}"}
    hf = {"parrot": f"{H['parrot']}/.cache/kda-models", "darek": f"{H['darek']}/.cache/kda-models",
          "marek": f"{H['marek']}/research-scratch/model-cache"}
    ip = {"parrot": os.environ.get("KDA_HOST_PARROT", "parrot"), "darek": os.environ.get("KDA_HOST_DAREK", "darek"), "marek": os.environ.get("KDA_HOST_MAREK", "marek")}
    user = {"parrot": None, "darek": "user", "marek": "user"}
    nodes = {}
    for k in H:
        nodes[k] = {"host": f"{user[k]}@{ip[k]}" if user[k] else None, "ip": ip[k], "python": f"{H[k]}/Venvs/kda-embed/bin/python",
                    "worker": f"{H[k]}/.local/lib/kda-e2/e2_worker.py", "e1_code": f"{H[k]}/.local/lib/kda-e1",
                    "sources": f"{H[k]}/.local/lib/kda-e1/model_sources.json", "hf_home": hf[k], "staging": st[k],
                    "sample": f"{pw}/input/sample.jsonl.gz" if k == "parrot" else f"{st[k]}/input/sample.jsonl.gz",
                    "threads": 4 if k == "parrot" else 2, "batch": 8}
    phases = [
        {"name": "A", "tool": "coord", "nodes": "parrot"},
        {"name": "B2", "tool": "coord", "nodes": "parrot,darek"},
        {"name": "B3", "tool": "coord", "nodes": "parrot,darek,marek"},
        {"name": "C2", "tool": "ray", "nodes": "parrot,darek"},
        {"name": "C3", "tool": "ray", "nodes": "parrot,darek,marek"},
        {"name": "FB", "tool": "coord", "nodes": "parrot,darek,marek", "subset": "S2000", "kill": "marek@0.3", "abort_at": 0.6, "resume_after": True},
        {"name": "FC", "tool": "ray", "nodes": "parrot,darek,marek", "subset": "S2000", "kill": "marek@0.3"},
    ]
    print(json.dumps({"run_id": R, "model": "M4", "max_len": 8192, "seed": 20261129, "target_s": 120, "ray_address": os.environ.get("KDA_HOST_PARROT", "parrot") + ":6379",
                      "prior_tok_s": {"parrot": 738.0, "darek": 360.0, "marek": 167.0}, "sample_parrot": f"{pw}/input/sample.jsonl.gz",
                      "work": pw, "nodes": nodes, "phases": phases,
                      "cooldown": {"min_s": 120, "max_s": 600, "parrot_temp_c": 60}}, indent=1))


if __name__ == "__main__":
    main()

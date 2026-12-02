#!/usr/bin/env python3
"""E1: run one benchmark group (one model x backend x precision) in a fresh process.

  HF_HUB_OFFLINE=1 ~/Venvs/kda-embed/bin/python -I bench_group.py --group <group.json> --sources model_sources.json
      --hf-home <dir> --sample sample.jsonl.gz --out <work>/groups/<gid>

group.json: {"gid", "node", "model", "backend": torch|ort, "precision": fp32|int8|bf16, "onnx": <path for ort>,
             "runs": [{"rid", "subset": S100|S300|S2000, "batch": int|"best", "threads": int|"best", "limit": int?,
                       "sweep": bool, "save": bool}]}
"batch": "best" / "threads": "best" = the value with the highest real-token throughput among earlier sweep runs
(ties: smaller value). Per run: tokenisation time, one untimed warm-up batch, then every batch timed
(n, padded length, real tokens, seconds). Vectors (FP32, L2-normalised, rows in input-id order) -> <rid>.npy.
Load: cold (page cache of the weight files dropped with posix_fadvise DONTNEED) and warm (second load) are both timed.
Writes result.json last (atomic rename); a group with result.json is complete.
"""
from __future__ import annotations

import argparse
import gc
import gzip
import hashlib
import json
import os
import platform
import resource
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import e1_lib as L  # noqa: E402

OPENED: set[str] = set()


def _audit(event, args):
    if event == "open" and args and isinstance(args[0], str):
        OPENED.add(os.path.realpath(args[0]))
    elif event.startswith("socket.") and event not in ("socket.gethostname", "socket.__new__"):
        raise RuntimeError("E1 benchmark must not use the network")


def summarize(batches, wall):
    real = sum(b[2] for b in batches); padded = sum(b[0] * b[1] for b in batches); n = sum(b[0] for b in batches)
    sec = sum(b[3] for b in batches)
    return {"inputs": n, "real_tokens": real, "padded_tokens": padded, "pad_overhead": round(padded / real - 1, 4) if real else None,
            "model_s": round(sec, 3), "wall_s": round(wall, 3), "tok_per_s": round(real / sec, 2) if sec else None,
            "inputs_per_s": round(n / sec, 3) if sec else None, "padded_tok_per_s": round(padded / sec, 2) if sec else None}


def main() -> int:
    ap = argparse.ArgumentParser()
    for k in ("group", "sources", "hf-home", "sample", "out"):
        ap.add_argument(f"--{k}", required=True)
    a = ap.parse_args()
    os.environ["HF_HUB_OFFLINE"] = "1"
    sys.addaudithook(_audit)
    t_proc = time.time()
    import numpy as np

    g = json.load(open(a.group))
    os.makedirs(a.out, exist_ok=True)
    src = json.load(open(a.sources))
    spec = L.model_spec(src, g["model"], a.hf_home)
    sampler = L.Sampler(5.0); sampler.start()
    res = {"version": L.E1_VERSION, "group": g, "cpu": L.cpu_info(), "python": platform.python_version(),
           "spec": {k: spec[k] for k in ("key", "repo", "revision", "pooling", "max_len", "dim", "model_type", "config_dtype")}}
    sampler.mark = "verify"
    res["weights_verified"] = L.verify_files(spec) if g["backend"] == "torch" else None
    if g["backend"] == "ort":
        exp = json.load(open(os.path.join(os.path.dirname(os.path.dirname(g["onnx"])), "EXPORT.json")))
        sub = os.path.basename(os.path.dirname(g["onnx"]))
        for rel, f in exp["files"][sub].items():
            p = os.path.join(os.path.dirname(g["onnx"]), rel)
            if os.path.getsize(p) != f["size"] or L.sha256_file(p) != f["sha256"]:
                raise SystemExit(f"derived ONNX mismatch {p}")
        res["onnx_files"] = exp["files"][sub]; res["onnx_export"] = {k: exp[k] for k in ("torch", "onnx", "onnxruntime", "opset", "checks")}
    weight_files = ([os.path.join(spec["dir"], "model.safetensors")] if g["backend"] == "torch" else
                    [os.path.join(os.path.dirname(g["onnx"]), r) for r in res["onnx_files"]])
    weight_files = [os.path.realpath(p) for p in weight_files]

    rows = [json.loads(l) for l in gzip.open(a.sample, "rt", encoding="utf-8")]
    tk = L.load_tokenizer(spec); pid = L.pad_id_of(tk)
    first_threads = next(r["threads"] for r in g["runs"] if isinstance(r["threads"], int))

    def load():
        if g["backend"] == "torch":
            r = L.TorchRunner(spec, g["precision"]); r.set_threads(first_threads); return r
        return L.OrtRunner(g["onnx"], first_threads)

    # cold load
    sampler.mark = "load_cold"
    dropped = L.drop_page_cache(weight_files)
    rss0 = sampler.snap()["rss_mb"]
    t = time.time(); runner = load(); t_load = time.time() - t
    res["load"] = {"cold_s": round(t_load, 2), "page_cache_dropped_files": dropped, "weight_bytes": sum(os.path.getsize(p) for p in weight_files),
                   "rss_before_mb": rss0, "rss_after_load_mb": sampler.snap()["rss_mb"]}
    if g["backend"] == "torch":
        res["load"]["load_info"] = runner.load_info
    # first batch latency right after a cold load (8 shortest S100 inputs)
    s100 = [r for r in rows if "S100" in r["subsets"]]
    fb = sorted(s100, key=lambda r: r["tokens"][g["model"]])[:8]
    fids = L.encode(tk, [r["text"] for r in fb]); x, m = L.pad(fids, list(range(len(fids))), pid)
    t = time.time(); runner(x, m); res["load"]["first_batch_s"] = round(time.time() - t, 3)
    res["load"]["cold_to_first_vector_s"] = round(t_load + res["load"]["first_batch_s"], 2)

    runs = []
    for r in g["runs"]:
        sweeps = [x for x in runs if x["spec"].get("sweep") and x["summary"]["tok_per_s"]]
        def best(field):
            return max(sweeps, key=lambda x: (x["summary"]["tok_per_s"], -x[field]))[field] if sweeps else None
        bs = r["batch"] if isinstance(r["batch"], int) else best("batch")
        th = r["threads"] if isinstance(r["threads"], int) else best("threads")
        sel = [x for x in rows if r["subset"] in x["subsets"]][: r.get("limit") or None]
        sampler.mark = r["rid"]
        t = time.time(); ids = L.encode(tk, [x["text"] for x in sel]); tok_s = time.time() - t
        runner.set_threads(th)
        bl = L.make_batches(ids, bs)
        wx, wm = L.pad(ids, bl[-1], pid); runner(wx, wm)          # warm-up (shortest batch), untimed
        vec = np.zeros((len(sel), spec["dim"]), dtype=np.float32)
        brec = []
        t_run = time.time()
        for idx in bl:
            x, m = L.pad(ids, idx, pid)
            t = time.perf_counter(); out = runner(x, m); dt = time.perf_counter() - t
            vec[idx] = out
            brec.append([len(idx), int(x.shape[1]), int(m.sum()), round(dt, 5), round(time.time() - sampler.t0, 1)])
        wall = time.time() - t_run
        passes = []
        if r.get("repeat_s"):                                       # stability: repeat the same batches for repeat_s seconds
            t_rep = time.time()
            while time.time() - t_rep < r["repeat_s"] or len(passes) < 2:   # repeat_s after the first pass, >= 2 passes
                tp = time.time(); sec = 0.0
                for idx in bl:
                    x, m = L.pad(ids, idx, pid)
                    t = time.perf_counter(); runner(x, m); sec += time.perf_counter() - t
                s_ = sampler.snap()
                passes.append({"t_end": round(time.time() - sampler.t0, 1), "model_s": round(sec, 3),
                               "tok_per_s": round(sum(len(i) for i in ids) / sec, 2), "mhz": s_["mhz"], "temp_c": s_["temp_c"]})
        norms = np.linalg.norm(vec, axis=1)
        rec = {"rid": r["rid"], "spec": r, "batch": bs, "threads": th, "n": len(sel), "tokenize_s": round(tok_s, 3),
               "truncated_inputs": sum(1 for x in sel if x["tokens"][g["model"]] > spec["max_len"]),
               "summary": summarize(brec, wall), "batches": brec, "passes": passes,
               "norm_min": float(norms.min()), "norm_max": float(norms.max()), "nan": int(np.isnan(vec).sum()),
               "input_ids_sha256": hashlib.sha256("\n".join(x["input_id"] for x in sel).encode()).hexdigest()}
        if r.get("save", True):
            np.save(os.path.join(a.out, f"{r['rid']}.npy"), vec)
            with open(os.path.join(a.out, f"{r['rid']}.ids.txt"), "w") as fh:
                fh.write("\n".join(x["input_id"] for x in sel) + "\n")
        runs.append(rec)
        print(json.dumps({"gid": g["gid"], "rid": r["rid"], "bs": bs, "th": th, **rec["summary"]}), flush=True)
    res["runs"] = runs

    # warm load (weights now in page cache)
    sampler.mark = "load_warm"
    del runner; gc.collect()
    t = time.time(); runner = load(); res["load"]["warm_s"] = round(time.time() - t, 2)
    del runner; gc.collect()
    sampler.stop()
    ru = resource.getrusage(resource.RUSAGE_SELF)
    res["resources"] = {"peak_rss_mb": ru.ru_maxrss // 1024, "cpu_user_s": round(ru.ru_utime, 1), "cpu_sys_s": round(ru.ru_stime, 1),
                        "elapsed_s": round(time.time() - t_proc, 1), "samples": sampler.samples}
    skip = (sys.prefix, sys.base_prefix, "/usr/", "/proc/", "/sys/", "/dev/", "/etc/", os.path.realpath(a.out))
    res["files_opened"] = sorted(p for p in OPENED if not p.startswith(skip) and not p.endswith(".pyc"))
    import numpy, tokenizers
    res["versions"] = {"numpy": numpy.__version__, "tokenizers": tokenizers.__version__}
    if g["backend"] == "torch":
        import torch, transformers
        res["versions"].update(torch=torch.__version__, transformers=transformers.__version__,
                               torch_cpu_capability=torch.backends.cpu.get_cpu_capability())
    else:
        import onnxruntime
        res["versions"]["onnxruntime"] = onnxruntime.__version__
    tmp = os.path.join(a.out, "result.json.tmp")
    with open(tmp, "w") as fh:
        json.dump(res, fh, indent=1)
    os.replace(tmp, os.path.join(a.out, "result.json"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

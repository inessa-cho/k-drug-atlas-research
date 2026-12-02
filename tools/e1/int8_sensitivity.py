#!/usr/bin/env python3
"""E1: INT8 sensitivity by MatMul category (which weight matmuls can be quantized without breaking the embedding).

  ~/Venvs/kda-embed/bin/python -I int8_sensitivity.py --fp32 <derived>/<key>/fp32/model.onnx --out <derived>/<key>/sens
      --sample sample.jsonl.gz --sources model_sources.json --hf-home <dir> --key <key> [--threads 4] [--variants a,b]

Each variant = quantize_dynamic (QInt8 weights per channel, reduce_range, MatMul with const B only) with some
categories excluded (kept FP32). Scored on S100 against ORT FP32 (same graph): min / p01 / mean cosine and time.
Variant directories are deleted after scoring unless --keep <name>; the scores go to SENSITIVITY.json.
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import re
import shutil
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import e1_lib as L  # noqa: E402

CATS = {"attn_qkv": r"/(q_proj|k_proj|v_proj|query|key|value)/", "attn_out": r"/(o_proj|attention/output/dense|out_proj)/",
        "ffn_in": r"/(gate_proj|up_proj|intermediate/dense|up_gate_proj)/", "ffn_out": r"/(down_proj|output/dense)/"}


def main() -> int:
    ap = argparse.ArgumentParser()
    for k in ("fp32", "out", "sample", "sources", "hf-home", "key"):
        ap.add_argument(f"--{k}", required=True)
    ap.add_argument("--threads", type=int, default=4); ap.add_argument("--variants"); ap.add_argument("--keep", default="")
    a = ap.parse_args()
    import numpy as np
    import onnx
    import onnxruntime as ort
    from onnxruntime.quantization import QuantType, quantize_dynamic

    src = json.load(open(a.sources)); spec = L.model_spec(src, a.key, a.hf_home)
    tk = L.load_tokenizer(spec); pid = L.pad_id_of(tk)
    rows = [json.loads(l) for l in gzip.open(a.sample, "rt", encoding="utf-8")]
    sel = [r for r in rows if "S100" in r["subsets"]]
    ids = L.encode(tk, [r["text"] for r in sel]); bl = L.make_batches(ids, 16)
    g = onnx.load(a.fp32, load_external_data=False)
    inits = {i.name for i in g.graph.initializer}
    names = [n.name for n in g.graph.node if n.op_type == "MatMul" and n.input[1] in inits]
    cat_of = {n: next((c for c, p in CATS.items() if re.search(p, n)), "other") for n in names}
    layers = sorted({int(m.group(1)) for n in names for m in [re.search(r"layers?\.(\d+)", n)] if m})
    del g
    so = ort.SessionOptions(); so.intra_op_num_threads = a.threads; so.inter_op_num_threads = 1

    def run(path):
        s = ort.InferenceSession(path, so, providers=["CPUExecutionProvider"])
        out = np.zeros((len(ids), spec["dim"]), dtype=np.float32); t = time.perf_counter()
        for idx in bl:
            x, m = L.pad(ids, idx, pid); out[idx] = s.run(["embedding"], {"input_ids": x, "attention_mask": m})[0]
        return out, time.perf_counter() - t

    ref, t_ref = run(a.fp32)
    tokens = sum(len(i) for i in ids)
    variants = {"all": [], "no_ffn_out": ["ffn_out"], "no_ffn": ["ffn_in", "ffn_out"], "no_attn": ["attn_qkv", "attn_out"],
                "only_attn_qkv": ["attn_out", "ffn_in", "ffn_out"], "no_ffn_out_no_attn_out": ["ffn_out", "attn_out"]}
    if layers:
        variants["no_first_last_layer"] = [f"L{layers[0]}", f"L{layers[-1]}"]
    if a.variants:
        variants = {k: v for k, v in variants.items() if k in a.variants.split(",")}
    res = {"key": a.key, "inputs": len(ids), "tokens": tokens, "threads": a.threads, "batch": 16, "categories": CATS,
           "matmuls": {c: sum(1 for v in cat_of.values() if v == c) for c in sorted(set(cat_of.values()))},
           "fp32": {"s": round(t_ref, 2), "tok_per_s": round(tokens / t_ref, 1)}, "variants": {}}
    for name, excl in variants.items():
        ex = [n for n in names if cat_of[n] in excl or any(e.startswith("L") and re.search(rf"layers?\.{e[1:]}/", n) for e in excl)]
        d = os.path.join(a.out, name); os.makedirs(d, exist_ok=True); p = os.path.join(d, "model.onnx")
        t = time.time()
        quantize_dynamic(a.fp32, p, weight_type=QuantType.QInt8, per_channel=True, reduce_range=True, op_types_to_quantize=["MatMul"],
                         nodes_to_exclude=ex, use_external_data_format=True, extra_options={"MatMulConstBOnly": True})
        tq = time.time() - t
        v, tv = run(p)
        c = (ref * v).sum(1)
        res["variants"][name] = {"excluded_categories": excl, "excluded_matmuls": len(ex), "quantized_matmuls": len(names) - len(ex),
                                 "cos_min": float(c.min()), "cos_p01": float(np.quantile(c, 0.01)), "cos_mean": float(c.mean()),
                                 "s": round(tv, 2), "tok_per_s": round(tokens / tv, 1), "speedup_vs_fp32": round(t_ref / tv, 3),
                                 "quantize_s": round(tq, 1), "bytes": sum(os.path.getsize(os.path.join(d, f)) for f in os.listdir(d))}
        print(json.dumps({name: res["variants"][name]}), flush=True)
        if name not in a.keep.split(","):
            shutil.rmtree(d)
    with open(os.path.join(a.out, "SENSITIVITY.json"), "w") as fh:
        json.dump(res, fh, indent=1)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

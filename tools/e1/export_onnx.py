#!/usr/bin/env python3
"""E1: export a pinned model (+ pooling + L2 normalisation) to ONNX FP32 and make a dynamic INT8 copy. Derived files only.

  HF_HUB_OFFLINE=1 ~/Venvs/kda-embed/bin/python -I export_onnx.py --key M4 --sources model_sources.json --hf-home <dir>
      --out <derived dir>/<key> --sample sample.jsonl.gz [--threads 4]

  fp32/model.onnx (+ model.onnx.data)   torch.onnx.export (TorchScript exporter, dynamo=False), opset 17, dynamic batch/seq
  int8*/model.onnx (+ .data)            onnxruntime.quantization.quantize_dynamic, MatMul weights only (embedding table and
                                        LayerNorm stay FP32), activations U8 per tensor (dynamic), 3 weight variants:
                                          int8    QInt8 per channel
                                          int8rr  QInt8 per channel, reduce_range (7-bit; avoids u8s8 int16 saturation
                                                  on CPUs without VNNI — none of our nodes has VNNI)
                                          int8u8  QUInt8 per channel (u8u8 kernels)
Validation before use (EXPORT.json): ONNX checker, then ORT FP32 vs torch FP32 on 3 shapes from the sample
(1 x short, 4 x mixed with padding, 2 x longest) -> min cosine must be >= 0.9999, else exit 1.
The source weights are opened only through safetensors (build_torch); nothing is downloaded.
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import e1_lib as L  # noqa: E402


def files_of(d):
    out = {}
    for root, _, fs in os.walk(d):
        for f in sorted(fs):
            p = os.path.join(root, f)
            out[os.path.relpath(p, d)] = {"size": os.path.getsize(p), "sha256": L.sha256_file(p)}
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    for k in ("key", "sources", "hf-home", "out", "sample"):
        ap.add_argument(f"--{k}", required=True)
    ap.add_argument("--threads", type=int, default=4)
    ap.add_argument("--opset", type=int, default=17)
    a = ap.parse_args()
    os.environ["HF_HUB_OFFLINE"] = "1"
    import numpy as np
    import onnx
    import onnxruntime as ort
    import torch
    from onnxruntime.quantization import QuantType, quantize_dynamic

    torch.set_num_threads(a.threads)
    src = json.load(open(a.sources))
    spec = L.model_spec(src, a.key, a.hf_home)
    rec = {"version": L.E1_VERSION, "key": a.key, "repo": spec["repo"], "revision": spec["revision"], "torch": torch.__version__,
           "onnx": onnx.__version__, "onnxruntime": ort.__version__, "opset": a.opset, "source_files": L.verify_files(spec)}
    t0 = time.time()
    model, info = L.build_torch(spec)
    rec["load_info"] = info
    tk = L.load_tokenizer(spec); pid = L.pad_id_of(tk)
    texts = [json.loads(l)["text"] for l in gzip.open(a.sample, "rt", encoding="utf-8")]
    ids = L.encode(tk, texts)
    order = sorted(range(len(ids)), key=lambda i: len(ids[i]))
    shapes = {"1_short": [order[len(order) // 4]], "4_mixed_padded": [order[10], order[len(order) // 2], order[-300], order[-200]],
              "2_longest": [order[-1], order[-2]]}
    fp32 = os.path.join(a.out, "fp32"); os.makedirs(fp32, exist_ok=True)
    p32 = os.path.join(fp32, "model.onnx")
    VARIANTS = {"int8": dict(weight_type=QuantType.QInt8, per_channel=True, reduce_range=False),
                "int8rr": dict(weight_type=QuantType.QInt8, per_channel=True, reduce_range=True),
                "int8u8": dict(weight_type=QuantType.QUInt8, per_channel=True, reduce_range=False)}
    ea, em = L.pad(ids, shapes["4_mixed_padded"], pid)        # trace with padding so the mask path is exported
    with torch.inference_mode():
        torch.onnx.export(model, (torch.from_numpy(ea), torch.from_numpy(em)), p32, input_names=["input_ids", "attention_mask"],
                          output_names=["embedding"], opset_version=a.opset, dynamo=False, external_data=True,
                          dynamic_axes={"input_ids": {0: "batch", 1: "seq"}, "attention_mask": {0: "batch", 1: "seq"},
                                        "embedding": {0: "batch"}})
    rec["export_s"] = round(time.time() - t0, 1)
    onnx.checker.check_model(p32)
    rec["quantize_s"] = {}; rec["int8_variants"] = {k: {kk: str(vv) for kk, vv in v.items()} for k, v in VARIANTS.items()}
    for name, kw in VARIANTS.items():
        d = os.path.join(a.out, name); os.makedirs(d, exist_ok=True)
        t1 = time.time()
        quantize_dynamic(p32, os.path.join(d, "model.onnx"), op_types_to_quantize=["MatMul"], use_external_data_format=True,
                         extra_options={"MatMulConstBOnly": True}, **kw)
        rec["quantize_s"][name] = round(time.time() - t1, 1)
        onnx.checker.check_model(os.path.join(d, "model.onnx"))

    checks = {}
    so = ort.SessionOptions(); so.intra_op_num_threads = a.threads; so.inter_op_num_threads = 1
    s32 = ort.InferenceSession(p32, so, providers=["CPUExecutionProvider"])
    s8 = {n: ort.InferenceSession(os.path.join(a.out, n, "model.onnx"), so, providers=["CPUExecutionProvider"]) for n in VARIANTS}
    ok = True
    for name, idx in shapes.items():
        x, m = L.pad(ids, idx, pid)
        with torch.inference_mode():
            ref = model(torch.from_numpy(x), torch.from_numpy(m)).numpy()
        o32 = s32.run(["embedding"], {"input_ids": x, "attention_mask": m})[0]
        c32 = (ref * o32).sum(1)
        checks[name] = {"shape": list(x.shape), "cos_ort_fp32_min": float(c32.min()), "max_abs_fp32": float(np.abs(ref - o32).max())}
        for n, sess in s8.items():
            o8 = sess.run(["embedding"], {"input_ids": x, "attention_mask": m})[0]
            checks[name][f"cos_{n}_min"] = float((ref * o8).sum(1).min())
        ok &= bool(c32.min() >= 0.9999)
    rec["checks"] = checks
    rec["ok"] = ok
    rec["files"] = {"fp32": files_of(fp32), **{n: files_of(os.path.join(a.out, n)) for n in VARIANTS}}
    rec["elapsed_s"] = round(time.time() - t0, 1)
    with open(os.path.join(a.out, "EXPORT.json"), "w") as fh:
        json.dump(rec, fh, indent=1)
    print(json.dumps({"key": a.key, "ok": ok, "checks": checks, "export_s": rec["export_s"], "quantize_s": rec["quantize_s"],
                      "bytes": {k: sum(f["size"] for f in v.values()) for k, v in rec["files"].items()}}))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())

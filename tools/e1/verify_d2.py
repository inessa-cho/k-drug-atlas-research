#!/usr/bin/env python3
"""D2 verification: BGE-M3 (M1, safetensors from refs/pr/130) and KURE-v1 (M2). Runs where the weights are (Marek).

  HF_HUB_OFFLINE=1 ~/Venvs/kda-embed/bin/python -I verify_d2.py --sources model_sources.json --hf-home <dir> --out D2_VERIFY.json
      [--sample sample.jsonl.gz]

Per model: pinned file hashes (size + sha256 / git blob sha1), pooling/modules check (model_spec), safetensors header
(tensor count, dtypes, parameter count; read from the header only), torch load with trust_remote_code=False and
use_safetensors=True (missing / unexpected / mismatched keys must be empty), and the dense similarity example published
in the model card at the pinned revision (README.md), within a tolerance (BGE-M3 card values come from fp16
inference, hence 0.003; KURE-v1 card values from sentence-transformers fp32, 0.001). Optional: 16 sample inputs for
NaN / norm and timing. Nothing is downloaded (HF_HUB_OFFLINE), no pickle file is opened.
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import struct
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import e1_lib as L  # noqa: E402

CARD = {
    "M1": {"source": "BAAI/bge-m3 README.md @5617a9f6 lines 127-138 (BGEM3FlagModel, use_fp16=True)", "tol": 0.003,
           "a": ["What is BGE M3?", "Defination of BM25"],
           "b": ["BGE M3 is an embedding model supporting dense retrieval, lexical matching and multi-vector interaction.",
                 "BM25 is a bag-of-words retrieval function that ranks a set of documents based on the query terms appearing in each document"],
           "expected": [[0.6265, 0.3477], [0.3499, 0.678]]},
    "M2": {"source": "nlpai-lab/KURE-v1 README.md @444abe2a lines 65-80 (sentence-transformers similarity)", "tol": 0.001,
           "a": None, "b": [
               "헌법과 법원조직법은 어떤 방식을 통해 기본권 보장 등의 다양한 법적 모색을 가능하게 했어",
               "4. 시사점과 개선방향 앞서 살펴본 바와 같이 우리 헌법과 ｢법원조직 법｣은 대법원 구성을 다양화하여 기본권 보장과 민주주의 확립에 있어 다각적인 법적 모색을 가능하게 하는 것을 근본 규범으로 하고 있다. 더욱이 합의체로서의 대법원 원리를 채택하고 있는 것 역시 그 구성의 다양성을 요청하는 것으로 해석된다. 이와 같은 관점에서 볼 때 현직 법원장급 고위법관을 중심으로 대법원을 구성하는 관행은 개선할 필요가 있는 것으로 보인다.",
               "연방헌법재판소는 2001년 1월 24일 5:3의 다수견해로 「법원조직법」 제169조 제2문이 헌법에 합치된다는 판결을 내렸음 ○ 5인의 다수 재판관은 소송관계인의 인격권 보호, 공정한 절차의 보장과 방해받지 않는 법과 진실 발견 등을 근거로 하여 텔레비전 촬영에 대한 절대적인 금지를 헌법에 합치하는 것으로 보았음 ○ 그러나 나머지 3인의 재판관은 행정법원의 소송절차는 특별한 인격권 보호의 이익도 없으며, 텔레비전 공개주의로 인해 법과 진실 발견의 과정이 언제나 위태롭게 되는 것은 아니라면서 반대의견을 제시함 ○ 왜냐하면 행정법원의 소송절차에서는 소송당사자가 개인적으로 직접 심리에 참석하기보다는 변호사가 참석하는 경우가 많으며, 심리대상도 사실문제가 아닌 법률문제가 대부분이기 때문이라는 것임 □ 한편, 연방헌법재판소는 「연방헌법재판소법」(Bundesverfassungsgerichtsgesetz: BVerfGG) 제17a조에 따라 제한적이나마 재판에 대한 방송을 허용하고 있음 ○ 「연방헌법재판소법」 제17조에서 「법원조직법」 제14절 내지 제16절의 규정을 준용하도록 하고 있지만, 녹음이나 촬영을 통한 재판공개와 관련하여서는 「법원조직법」과 다른 내용을 규정하고 있음"],
           "expected": [[1.0, 0.6967, 0.5306], [0.6967, 1.0, 0.4427], [0.5306, 0.4427, 1.0]]},
}


def st_header(path: str) -> dict:
    with open(path, "rb") as fh:
        n = struct.unpack("<Q", fh.read(8))[0]
        h = json.loads(fh.read(n))
    meta = h.pop("__metadata__", None)
    dt, params = {}, 0
    for v in h.values():
        dt[v["dtype"]] = dt.get(v["dtype"], 0) + 1
        p = 1
        for s in v["shape"]:
            p *= s
        params += p
    return {"tensors": len(h), "dtypes": dt, "params": params, "metadata": meta, "header_bytes": n,
            "names_sample": sorted(h)[:3] + sorted(h)[-3:]}


def main() -> int:
    ap = argparse.ArgumentParser()
    for k in ("sources", "hf-home", "out"):
        ap.add_argument(f"--{k}", required=True)
    ap.add_argument("--sample"); ap.add_argument("--threads", type=int, default=2); ap.add_argument("--keys", default="M1,M2")
    a = ap.parse_args()
    os.environ["HF_HUB_OFFLINE"] = "1"
    import numpy as np
    import torch
    torch.set_num_threads(a.threads)
    src = json.load(open(a.sources)); out = {"version": "d2-v1", "models": {}, "ok": True}
    rows = [json.loads(l) for l in gzip.open(a.sample, "rt", encoding="utf-8")][:16] if a.sample else []
    for key in a.keys.split(","):
        r = {}; t = time.time()
        spec = L.model_spec(src, key, a.hf_home)
        r["spec"] = {k: spec[k] for k in ("repo", "revision", "pooling", "max_len", "dim", "model_type", "config_dtype")}
        r["files"] = L.verify_files(spec); r["verify_s"] = round(time.time() - t, 2)
        r["safetensors_header"] = st_header(os.path.join(spec["dir"], "model.safetensors"))
        t = time.time(); runner = L.TorchRunner(spec); r["load_s"] = round(time.time() - t, 2); r["load_info"] = runner.load_info
        clean = all(not runner.load_info.get(k) for k in ("missing_keys", "unexpected_keys", "mismatched_keys"))
        tk = L.load_tokenizer(spec); pid = L.pad_id_of(tk)

        def emb(texts):
            ids = L.encode(tk, texts); outv = np.zeros((len(ids), spec["dim"]), dtype=np.float32)
            for b in L.make_batches(ids, 4):
                x, m = L.pad(ids, b, pid); outv[b] = runner(x, m)
            return outv

        c = CARD[key]
        ea = emb(c["a"] if c["a"] else c["b"]); eb = emb(c["b"])
        sim = (ea.astype(np.float64) @ eb.astype(np.float64).T)
        diff = float(np.abs(sim - np.array(c["expected"])).max())
        r["card_check"] = {"source": c["source"], "similarity": np.round(sim, 4).tolist(), "expected": c["expected"], "max_abs_diff": round(diff, 5),
                           "tol": c["tol"], "ok": diff <= c["tol"]}
        if rows:
            t = time.time(); v = emb([x["text"] for x in rows]); s = time.time() - t
            toks = sum(min(len(e), spec["max_len"]) for e in L.encode(tk, [x["text"] for x in rows]))
            r["sample16"] = {"nan": int(np.isnan(v).sum()), "norm_min": float(np.linalg.norm(v, axis=1).min()),
                             "norm_max": float(np.linalg.norm(v, axis=1).max()), "s": round(s, 2), "tokens": toks, "tok_per_s": round(toks / s, 1)}
        r["ok"] = clean and r["card_check"]["ok"] and r["safetensors_header"]["dtypes"].keys() <= {"F32"}
        out["models"][key] = r; out["ok"] &= r["ok"]
        print(json.dumps({key: {"ok": r["ok"], "card": r["card_check"]["max_abs_diff"], "load_info_clean": clean,
                                "tensors": r["safetensors_header"]["tensors"], "params": r["safetensors_header"]["params"]}}, ensure_ascii=False), flush=True)
        del runner
    out["cpu"] = L.cpu_info()
    with open(a.out, "w") as fh:
        json.dump(out, fh, indent=1, ensure_ascii=False)
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

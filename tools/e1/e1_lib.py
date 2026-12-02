"""E1 shared code: model specs, tokenization/batching, torch and ONNX Runtime backends, system sampling.

Safety rules (E1 approval 2026-11-28): weights are loaded only from pinned safetensors files (no pickle), with
trust_remote_code=False and local_files_only=True; no network (HF_HUB_OFFLINE=1). Pooling and normalisation are
implemented here from the pinned 1_Pooling/config.json (mean / CLS / last token) followed by L2 normalisation.
"""
from __future__ import annotations

import glob
import hashlib
import json
import os
import threading
import time

E1_VERSION = "e1-v1"
POOL_KEYS = {"pooling_mode_mean_tokens": "mean", "pooling_mode_cls_token": "cls", "pooling_mode_lasttoken": "last_token"}


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for b in iter(lambda: fh.read(1 << 22), b""):
            h.update(b)
    return h.hexdigest()


def snapshot_dir(hf_home: str, repo: str, revision: str) -> str:
    return os.path.join(hf_home, "hub", "models--" + repo.replace("/", "--"), "snapshots", revision)


def model_spec(src: dict, key: str, hf_home: str) -> dict:
    m = next(x for x in src["models"] if x["key"] == key)
    d = snapshot_dir(hf_home, m["repo"], m["revision"])
    pool_cfg = json.load(open(os.path.join(d, "1_Pooling", "config.json")))
    modes = [v for k, v in POOL_KEYS.items() if pool_cfg.get(k)]
    if modes != [m["pooling"]]:
        raise SystemExit(f"{key}: pooling config {modes} != pinned {m['pooling']}")
    mods = [x["type"] for x in json.load(open(os.path.join(d, "modules.json")))]
    if not mods or mods[-1] != "sentence_transformers.models.Normalize":
        raise SystemExit(f"{key}: modules.json does not end with Normalize: {mods}")
    tc = json.load(open(os.path.join(d, "tokenizer_config.json")))
    sb = os.path.join(d, "sentence_bert_config.json")
    cfg = json.load(open(os.path.join(d, "config.json")))
    if os.path.exists(sb):
        max_len = int(json.load(open(sb))["max_seq_length"])
    elif tc.get("model_max_length") and tc["model_max_length"] < 10 ** 6 and tc["model_max_length"] <= cfg.get("max_position_embeddings", 10 ** 9):
        max_len = int(tc["model_max_length"])
    else:
        max_len = int(cfg["max_position_embeddings"])
    return {"key": key, "repo": m["repo"], "revision": m["revision"], "dir": d, "pooling": m["pooling"], "max_len": max_len,
            "dim": m["dim"], "model_type": cfg["model_type"], "config_dtype": cfg.get("torch_dtype") or cfg.get("dtype"),
            "files": m["files"]}


def verify_files(spec: dict) -> list[dict]:
    """Size + sha256 / git blob sha1 of every pinned file in the snapshot; raises on any mismatch."""
    out = []
    for f in spec["files"]:
        p = os.path.join(spec["dir"], f["file"])
        size = os.path.getsize(p)
        h = hashlib.sha256(); g = hashlib.sha1(b"blob %d\0" % size)
        with open(p, "rb") as fh:
            for b in iter(lambda: fh.read(1 << 22), b""):
                h.update(b); g.update(b)
        ok = size == f["size"] and (h.hexdigest() == f["sha256"] if "sha256" in f else g.hexdigest() == f["git_blob_sha1"])
        if not ok:
            raise SystemExit(f"{spec['key']}: file mismatch {f['file']}")
        out.append({"file": f["file"], "size": size, "sha256": h.hexdigest()})
    return out


# ---------------------------------------------------------------- tokenization / batching
def load_tokenizer(spec: dict):
    from tokenizers import Tokenizer
    tk = Tokenizer.from_file(os.path.join(spec["dir"], "tokenizer.json"))
    tk.no_padding()
    tk.enable_truncation(max_length=spec["max_len"])      # counts the special tokens (model input length)
    return tk


def encode(tk, texts: list[str]) -> list[list[int]]:
    return [e.ids for e in tk.encode_batch(texts, add_special_tokens=True)]


def make_batches(ids: list[list[int]], bs: int) -> list[list[int]]:
    """Indices grouped into batches after sorting by length (longest first, stable) to minimise padding."""
    order = sorted(range(len(ids)), key=lambda i: (-len(ids[i]), i))
    return [order[i:i + bs] for i in range(0, len(order), bs)]


def pad(ids: list[list[int]], idx: list[int], pad_id: int):
    import numpy as np
    L = max(len(ids[i]) for i in idx)
    a = np.full((len(idx), L), pad_id, dtype=np.int64); m = np.zeros((len(idx), L), dtype=np.int64)
    for r, i in enumerate(idx):
        a[r, :len(ids[i])] = ids[i]; m[r, :len(ids[i])] = 1
    return a, m


def pad_id_of(tk) -> int:
    for t in ("<pad>", "<|endoftext|>"):
        i = tk.token_to_id(t)
        if i is not None:
            return i
    return 0


# ---------------------------------------------------------------- torch backend
def build_torch(spec: dict, dtype: str = "fp32"):
    import torch
    from transformers import AutoModel
    td = {"fp32": torch.float32, "bf16": torch.bfloat16}[dtype]
    base, info = AutoModel.from_pretrained(spec["dir"], dtype=td, trust_remote_code=False, local_files_only=True,
                                           use_safetensors=True, output_loading_info=True)
    base.eval()
    pooling = spec["pooling"]

    class Embedder(torch.nn.Module):
        def __init__(self, b):
            super().__init__()
            self.base = b

        def forward(self, input_ids, attention_mask):
            kw = {"use_cache": False} if spec["model_type"] == "qwen3" else {}
            h = self.base(input_ids=input_ids, attention_mask=attention_mask, **kw).last_hidden_state
            if pooling == "mean":
                m = attention_mask.unsqueeze(-1).to(h.dtype)
                e = (h * m).sum(1) / m.sum(1).clamp(min=1e-9)
            elif pooling == "cls":
                e = h[:, 0]
            else:   # last real token (right padding)
                last = attention_mask.sum(1) - 1
                e = h[torch.arange(h.shape[0]), last]
            return torch.nn.functional.normalize(e.float(), p=2.0, dim=-1)

    emb = Embedder(base).eval()
    load_info = {k: sorted(v) if isinstance(v, (list, set)) else str(v) for k, v in info.items()}
    load_info["class"] = type(base).__name__
    load_info["attn_implementation"] = getattr(base.config, "_attn_implementation", None)
    return emb, load_info


class TorchRunner:
    def __init__(self, spec, dtype="fp32"):
        import torch
        self.torch = torch
        self.model, self.load_info = build_torch(spec, dtype)

    def set_threads(self, n):
        self.torch.set_num_threads(n)

    def __call__(self, a, m):
        with self.torch.inference_mode():
            return self.model(self.torch.from_numpy(a), self.torch.from_numpy(m)).numpy()


class OrtRunner:
    def __init__(self, path: str, threads: int):
        import onnxruntime as ort
        self.ort, self.path = ort, path
        self.set_threads(threads)

    def set_threads(self, n):
        so = self.ort.SessionOptions()
        so.intra_op_num_threads = n; so.inter_op_num_threads = 1
        so.execution_mode = self.ort.ExecutionMode.ORT_SEQUENTIAL
        so.graph_optimization_level = self.ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        self.sess = self.ort.InferenceSession(self.path, so, providers=["CPUExecutionProvider"])
        self.threads = n

    def __call__(self, a, m):
        return self.sess.run(["embedding"], {"input_ids": a, "attention_mask": m})[0]


def drop_page_cache(paths: list[str]) -> int:
    """posix_fadvise(DONTNEED) on the given files (no root needed for clean pages) -> a cold load from disk."""
    n = 0
    for p in paths:
        try:
            fd = os.open(p, os.O_RDONLY)
            try:
                os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED); n += 1
            finally:
                os.close(fd)
        except OSError:
            pass
    return n


# ---------------------------------------------------------------- system sampler
def _read(p):
    try:
        with open(p) as fh:
            return fh.read().strip()
    except OSError:
        return None


def thermal_zones() -> list[tuple[str, str]]:
    z = []
    for d in sorted(glob.glob("/sys/class/thermal/thermal_zone*")):
        t = _read(os.path.join(d, "type"))
        if t:
            z.append((t, os.path.join(d, "temp")))
    return z


class Sampler(threading.Thread):
    """Every `every` s: own RSS (MB), mean CPU MHz, max package temperature, load1."""

    def __init__(self, every: float = 5.0):
        super().__init__(daemon=True)
        self.every, self.samples, self.stop_ev, self.t0 = every, [], threading.Event(), time.time()
        zones = thermal_zones()
        self.zones = [p for t, p in zones if t in ("x86_pkg_temp", "coretemp", "acpitz")] or [p for _, p in zones]
        self.freq = sorted(glob.glob("/sys/devices/system/cpu/cpu[0-9]*/cpufreq/scaling_cur_freq"))
        self.mark = ""

    def snap(self) -> dict:
        rss = None
        for line in (_read("/proc/self/status") or "").splitlines():
            if line.startswith("VmRSS:"):
                rss = int(line.split()[1]) // 1024
        fr = [int(x) for x in (_read(p) for p in self.freq) if x and x.isdigit()]
        tp = [int(x) for x in (_read(p) for p in self.zones) if x and x.lstrip("-").isdigit()]
        return {"t": round(time.time() - self.t0, 1), "rss_mb": rss, "mhz": round(sum(fr) / len(fr) / 1000) if fr else None,
                "temp_c": max(tp) / 1000 if tp else None, "load1": os.getloadavg()[0], "mark": self.mark}

    def run(self):
        while not self.stop_ev.wait(self.every):
            self.samples.append(self.snap())

    def stop(self):
        self.stop_ev.set()


def cpu_info() -> dict:
    flags, model = set(), None
    for line in (_read("/proc/cpuinfo") or "").splitlines():
        if line.startswith("flags") and not flags:
            flags = set(line.split(":", 1)[1].split())
        elif line.startswith("model name") and not model:
            model = line.split(":", 1)[1].strip()
    keep = ["sse4_2", "avx", "avx2", "fma", "f16c", "avx512f", "avx512_vnni", "avx_vnni", "avx512_bf16", "amx_tile"]
    mem = {}
    for line in (_read("/proc/meminfo") or "").splitlines():
        k, v = line.split(":", 1)
        if k in ("MemTotal", "MemAvailable", "SwapTotal"):
            mem[k] = int(v.split()[0]) // 1024
    return {"model": model, "logical_cpus": os.cpu_count(), "flags": {f: f in flags for f in keep}, "mem_mb": mem,
            "hostname": os.uname().nodename}

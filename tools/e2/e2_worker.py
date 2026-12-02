#!/usr/bin/env python3
"""E2 embedding worker (kda-embed venv). One process per node; the model is loaded once and reused for every lease.

  HF_HUB_OFFLINE=1 ~/Venvs/kda-embed/bin/python -I e2_worker.py --node darek --key M4 --sources model_sources.json
      --hf-home <dir> --sample sample.jsonl.gz --out <node staging>/leases --threads 2 --batch 8 [--e1-code <dir>]

Protocol: JSON lines. stdin <- {"cmd": "lease", "lid": ..., "idx": [...]} | {"cmd": "stats"} | {"cmd": "exit"}; EOF = exit.
stdout -> {"ev": "hello"} (pid, cpu) -> {"ev": "ready"} (weight verify, load) -> per lease {"ev": "done"} ... plus
{"ev": "hb"} every 15 s. Everything else the libraries print goes to stderr (stdout fd is duplicated for the protocol).
Lease output: <out>/<lid>/{vectors.npy (float32, n x dim, L2-normalised, idx order), ids.txt, MANIFEST.sha256},
written to <out>/.<lid>.tmp and renamed (atomic); a lease directory without MANIFEST.sha256 never exists.
Sockets are blocked (audit hook) after start-up: the worker cannot reach the network.
"""
from __future__ import annotations

import argparse
import glob
import gzip
import hashlib
import json
import os
import shutil
import sys
import threading
import time

T0 = time.time()
_proto = os.fdopen(os.dup(1), "w", buffering=1)
os.dup2(2, 1)
sys.stdout = sys.stderr
_lock = threading.Lock()


def emit(**kw):
    kw["t"] = round(time.time(), 3)
    with _lock:
        _proto.write(json.dumps(kw) + "\n"); _proto.flush()


def throttle_counts() -> dict:
    out = {}
    for kind in ("core", "package"):
        v = 0
        for p in glob.glob(f"/sys/devices/system/cpu/cpu[0-9]*/thermal_throttle/{kind}_throttle_count"):
            try:
                v += int(open(p).read())
            except (OSError, ValueError):
                pass
        out[kind] = v
    return out


def net_bytes() -> dict:
    rx = tx = 0
    for line in open("/proc/net/dev").read().splitlines()[2:]:
        name, v = line.split(":", 1)
        if name.strip() in ("lo",) or name.strip().startswith(("docker", "veth", "br-")):
            continue
        f = v.split(); rx += int(f[0]); tx += int(f[8])
    return {"rx": rx, "tx": tx}


def sha(p):
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for b in iter(lambda: fh.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser()
    for k in ("node", "key", "sources", "hf-home", "sample", "out"):
        ap.add_argument(f"--{k}", required=True)
    ap.add_argument("--threads", type=int, required=True); ap.add_argument("--batch", type=int, default=8)
    ap.add_argument("--e1-code", default=os.path.expanduser("~/.local/lib/kda-e1"))
    a = ap.parse_args()
    emit(ev="hello", node=a.node, pid=os.getpid(), host=os.uname().nodename, started=T0)
    for k in ("OMP_NUM_THREADS", "MKL_NUM_THREADS"):
        os.environ[k] = str(a.threads)
    os.environ["HF_HUB_OFFLINE"] = "1"; os.environ["TOKENIZERS_PARALLELISM"] = "false"
    sys.path.insert(0, a.e1_code)
    import e1_lib as L
    import numpy as np
    import torch

    torch.set_num_threads(a.threads); torch.set_num_interop_threads(1)
    smp = L.Sampler(every=5.0); smp.start()
    t = time.time()
    src = json.load(open(a.sources)); spec = L.model_spec(src, a.key, a.hf_home)
    L.verify_files(spec)
    verify_s = time.time() - t
    t = time.time()
    tk = L.load_tokenizer(spec); pid = L.pad_id_of(tk)
    rows = [json.loads(l) for l in gzip.open(a.sample, "rt", encoding="utf-8")]
    texts = [r["text"] for r in rows]; ids_of = [r["input_id"] for r in rows]
    runner = L.TorchRunner(spec)
    load_s = time.time() - t
    def no_net(ev, args):
        if ev in ("socket.connect", "socket.bind") and args and getattr(args[0], "family", None) not in (1,):   # AF_UNIX allowed
            raise RuntimeError("network blocked in E2 worker")

    sys.addaudithook(no_net)
    os.makedirs(a.out, exist_ok=True)
    busy = {"lid": None}

    def hb():
        while True:
            time.sleep(15)
            s = smp.snap()
            emit(ev="hb", busy=busy["lid"], rss_mb=s["rss_mb"], mhz=s["mhz"], temp_c=s["temp_c"], load1=s["load1"])

    threading.Thread(target=hb, daemon=True).start()
    s0 = smp.snap()
    emit(ev="ready", verify_s=round(verify_s, 3), load_s=round(load_s, 3), ready_s=round(time.time() - T0, 3), rss_mb=s0["rss_mb"],
         cpu=L.cpu_info(), throttle=throttle_counts(), net=net_bytes(), n_inputs=len(rows), dim=spec["dim"], max_len=spec["max_len"],
         versions={"torch": torch.__version__, "numpy": np.__version__, "python": sys.version.split()[0]},
         load_info=runner.load_info, threads=a.threads, batch=a.batch)
    for line in sys.stdin:
        msg = json.loads(line)
        if msg["cmd"] == "exit":
            break
        if msg["cmd"] == "stats":
            emit(ev="stats", throttle=throttle_counts(), net=net_bytes(), samples=smp.samples[-2000:]); continue
        lid, idx = msg["lid"], msg["idx"]
        busy["lid"] = lid; smp.mark = lid
        t_start = time.time(); n0 = len(smp.samples)
        enc = L.encode(tk, [texts[i] for i in idx])
        tok_s = time.time() - t_start
        out = np.zeros((len(idx), spec["dim"]), dtype=np.float32)
        padded = 0; tm = time.time()
        for b in L.make_batches(enc, a.batch):
            x, m = L.pad(enc, b, pid); padded += x.size
            out[b] = runner(x, m)
        model_s = time.time() - tm
        tw = time.time()
        tmp = os.path.join(a.out, f".{lid}.tmp"); fin = os.path.join(a.out, lid)
        shutil.rmtree(tmp, ignore_errors=True); os.makedirs(tmp)
        np.save(os.path.join(tmp, "vectors.npy"), out)
        with open(os.path.join(tmp, "ids.txt"), "w") as fh:
            fh.write("".join(ids_of[i] + "\n" for i in idx))
        man = {f: sha(os.path.join(tmp, f)) for f in ("ids.txt", "vectors.npy")}
        with open(os.path.join(tmp, "MANIFEST.sha256"), "w") as fh:
            fh.write("".join(f"{h}  {f}\n" for f, h in sorted(man.items())))
        if os.path.exists(fin):
            shutil.rmtree(fin)
        os.rename(tmp, fin)
        write_s = time.time() - tw
        ss = smp.samples[n0:] + [smp.snap()]
        tp = [s["temp_c"] for s in ss if s["temp_c"]]; mz = [s["mhz"] for s in ss if s["mhz"]]
        emit(ev="done", lid=lid, n=len(idx), tokens=sum(len(e) for e in enc), padded=padded, tokenize_s=round(tok_s, 3),
             model_s=round(model_s, 3), write_s=round(write_s, 3), wall_s=round(time.time() - t_start, 3),
             bytes=sum(os.path.getsize(os.path.join(fin, f)) for f in os.listdir(fin)), manifest=man,
             nan=int(np.isnan(out).sum()), rss_mb=max(s["rss_mb"] or 0 for s in ss),
             temp_max=max(tp) if tp else None, mhz_mean=round(sum(mz) / len(mz)) if mz else None, mhz_min=min(mz) if mz else None,
             throttle=throttle_counts())
        busy["lid"] = None; smp.mark = ""
    emit(ev="bye", throttle=throttle_counts(), net=net_bytes(), samples=smp.samples[-2000:])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

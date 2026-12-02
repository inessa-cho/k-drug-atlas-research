#!/usr/bin/env python3
"""H4: tokenizer profiling of the N-5 chunks (h4-v1). Needs only the `tokenizers` package (Rust, data-only loading).

  RAYON_NUM_THREADS=4 ~/Venvs/kda-tok/bin/python -I build_h4.py --n5 <N-5 run dir> --tok <dir with M1..M5/>
      --sources tokenizer_sources.json --out <dir> --job-id <id> [--code-sha X] [--limit-chunks N]

Inputs (read-only): N-5 shard-0002 chunks/{chunk_set,chunk_text,chunk}.jsonl.gz, shard-0001 extract/doc.jsonl.gz
(document title only), and per model tokenizer.json + configs (pinned revision, sha256 checked first).
Outputs: h4_tokens.sqlite, tokens/{input,chunk_input}.jsonl.gz, reports/{h4_report,inputs_opened,resources}.json,
         OUTPUT_MANIFEST.sha256. Token ids are not stored. No network: a sys.audit hook refuses socket use.

Embedding input variants (docs/data-audit/2026-11-28/H4_TOKENIZER_PLAN.md §4, approved 2026-11-28 incl. H4-b):
  V0  body only (the N-5 chunk text)                          -> one input per distinct text (text_id)
  V1  "<section> > <article>\\n<body>"                          -> section/article titles (N-5 plan §6 context prefix)
  V2  "<document title> > <section> > <article>\\n<body>"       -> + document title (e.g. 사용상의주의사항)
  Titles: HTML tags removed, entities unescaped, whitespace collapsed; empty parts, a part equal to the previous
  part, and a part equal to the body (heading chunks) are dropped; no parts left -> the input is the body itself.
Lengths are measured with the tokenizer's own special tokens (model input length); content length = minus specials.
Truncation and padding stored in tokenizer.json (KURE-v1 ships truncation=2048) are switched off before measuring.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import html
import json
import os
import re
import resource
import sqlite3
import sys
import time
from collections import Counter, defaultdict

sys.path.insert(0, os.path.expanduser("~/.local/lib/kda"))
try:
    import kda_state  # noqa: E402
except ImportError:
    kda_state = None

H4_VERSION = "h4-v1"
VARIANTS = ("V0", "V1", "V2")
THRESHOLDS = (256, 512, 1024, 2048)
TAG = re.compile(r"<[^>]*>")
WSP = re.compile(r"\s+")
BATCH = 4096

OPENED: set[str] = set()
SOCKETS: list[str] = []


def _audit(event, args):
    if event == "open" and args and isinstance(args[0], str):
        OPENED.add(os.path.realpath(args[0]))
    elif event.startswith("socket.") and event not in ("socket.gethostname", "socket.__new__"):
        SOCKETS.append(event)
        raise RuntimeError("H4 must not use the network")


def clean_title(t: str | None) -> str:
    if not t:
        return ""
    return WSP.sub(" ", html.unescape(TAG.sub("", t))).strip()


def build_input(body: str, parts: list[str]) -> str:
    kept: list[str] = []
    b = body.strip()
    for p in parts:
        if p and p != b and (not kept or kept[-1] != p):
            kept.append(p)
    return (" > ".join(kept) + "\n" + body) if kept else body


def hid(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()[:16]


def gz_lines(path: str):
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                yield json.loads(line)


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for b in iter(lambda: fh.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def doc_group(dt: str) -> str:
    return "easy" if dt.startswith("easy:") else "short" if dt.startswith(("dur_", "recall_")) else dt


# ---------------------------------------------------------------- statistics (deterministic)
def wstats(values: list[int], weights: list[int] | None = None) -> dict:
    """Weighted nearest-rank percentiles. values/weights aligned; weights None = 1 each."""
    if not values:
        return {"n": 0}
    w = weights or [1] * len(values)
    pairs = sorted(zip(values, w))
    tot = sum(w)
    out = {"n": tot, "mean": round(sum(v * c for v, c in pairs) / tot, 3), "min": pairs[0][0], "max": pairs[-1][0]}
    targets = {"p50": 0.50, "p90": 0.90, "p95": 0.95, "p99": 0.99}
    cum, ti = 0, sorted(targets.items(), key=lambda x: x[1])
    k = 0
    for v, c in pairs:
        cum += c
        while k < len(ti) and cum >= ti[k][1] * tot:
            out[ti[k][0]] = v
            k += 1
    return out


def exceed(values, weights, limit) -> dict:
    w = weights or [1] * len(values)
    tot = sum(w); over = sum(c for v, c in zip(values, w) if v > limit)
    tok = sum(v * c for v, c in zip(values, w)); cut = sum((v - limit) * c for v, c in zip(values, w) if v > limit)
    return {"limit": limit, "over": over, "rate": round(over / tot, 6) if tot else None,
            "truncated_token_share": round(cut / tok, 6) if tok else None}


# ---------------------------------------------------------------- main
def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    for k in ("n5", "tok", "sources", "out", "job-id"):
        ap.add_argument(f"--{k}", required=True)
    ap.add_argument("--code-sha", default="unknown"); ap.add_argument("--limit-chunks", type=int)
    a = ap.parse_args(argv)
    sys.addaudithook(_audit)
    os.environ["HF_HUB_OFFLINE"] = "1"
    t0 = time.time()
    from tokenizers import Tokenizer, __version__ as tok_version

    out = os.path.abspath(a.out); os.makedirs(os.path.join(out, "tokens"), exist_ok=True); os.makedirs(os.path.join(out, "reports"), exist_ok=True)
    src = json.load(open(a.sources))
    models = src["models"]
    job = kda_state.Job(a.job_id, kind="h4-tokens", run_id=a.job_id, heartbeat_s=60) if kda_state else None
    total_steps = 4 + len(models) * len(VARIANTS) + 2   # load, inputs V1/V2, weights | tokenize | export, report
    step = 0
    stage_t: dict[str, float] = {}

    def prog(stage):
        nonlocal step
        step += 1
        stage_t[stage] = round(time.time() - t0, 1)
        print(f"{time.strftime('%H:%M:%S')} [{step}/{total_steps}] {stage}", flush=True)
        if job:
            job.progress(done=step, stage=stage)

    if job:
        job.start(total=total_steps, unit="steps", summary=f"H4 tokenizer profiling {H4_VERSION}, {len(models)} models")
    try:
        # 0. tokenizer files: verify against the pinned sources before anything else
        prov = []
        for m in models:
            d = os.path.join(a.tok, m["key"])
            files = []
            for f in m["files"]:
                p = os.path.join(d, f["file"]); data = open(p, "rb").read()
                ok = len(data) == f["size"] and (hashlib.sha256(data).hexdigest() == f["sha256"] if "sha256" in f else
                                                 hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest() == f["git_blob_sha1"])
                if not ok:
                    raise SystemExit(f"tokenizer file mismatch: {m['key']}/{f['file']}")
                files.append({"file": f["file"], "size": len(data), "sha256": hashlib.sha256(data).hexdigest()})
            cfg = {n: json.load(open(os.path.join(d, n))) for n in ("sentence_bert_config.json", "tokenizer_config.json", "config.json",
                                                                     "config_sentence_transformers.json") if os.path.exists(os.path.join(d, n))}
            sb = (cfg.get("sentence_bert_config.json") or {}).get("max_seq_length")
            tml = (cfg.get("tokenizer_config.json") or {}).get("model_max_length")
            mpe = (cfg.get("config.json") or {}).get("max_position_embeddings")
            if sb:
                eff, why = int(sb), "sentence_bert_config.max_seq_length"
            elif tml and tml < 10**6 and (not mpe or tml <= mpe):
                eff, why = int(tml), "tokenizer_config.model_max_length"
            else:
                eff, why = int(mpe), "config.max_position_embeddings"
            raw_tok = json.load(open(os.path.join(d, "tokenizer.json")))
            prompts = (cfg.get("config_sentence_transformers.json") or {}).get("prompts") or {}
            prov.append({"key": m["key"], "repo": m["repo"], "revision": m["revision"], "license": m["license"], "files": files,
                         "max_tokens": eff, "max_tokens_source": why, "card_max_tokens": m["card_max_tokens"],
                         "config_values": {"sentence_bert_max_seq_length": sb, "tokenizer_model_max_length": tml, "max_position_embeddings": mpe},
                         "embedded_truncation": raw_tok.get("truncation"), "embedded_padding": bool(raw_tok.get("padding")),
                         "model_type": raw_tok["model"]["type"], "vocab_size": len(raw_tok["model"]["vocab"]),
                         "input_format": m["input_format"], "st_prompts": prompts, "dim": m["dim"]})
            del raw_tok

        # 1. N-5 inputs
        N5 = os.path.abspath(a.n5)
        P = {"chunk_set": f"{N5}/shard-0002/chunks/chunk_set.jsonl.gz", "chunk_text": f"{N5}/shard-0002/chunks/chunk_text.jsonl.gz",
             "chunk": f"{N5}/shard-0002/chunks/chunk.jsonl.gz", "doc": f"{N5}/shard-0001/extract/doc.jsonl.gz"}
        chunk_set = list(gz_lines(P["chunk_set"]))
        texts = {r["text_id"]: r["text"] for r in gz_lines(P["chunk_text"])}
        doc_title = {r["doc_uid"]: (r["doc_type"], clean_title(r.get("title"))) for r in gz_lines(P["doc"])}
        chunks = []   # (chunk_id, text_id, doc_type, kind, sec, art, doc_uid)
        for r in gz_lines(P["chunk"]):
            chunks.append((r["chunk_id"], r["text_id"], r["doc_type"], r["kind"], clean_title(r.get("section_title_raw")),
                           clean_title(r.get("article_title_raw")), r["doc_uid"]))
            if a.limit_chunks and len(chunks) >= a.limit_chunks:
                break
        chunks.sort()
        prog("load")

        # 2. inputs per variant (dedup by content hash)
        chunk_ids = {"V0": [c[1] for c in chunks]}
        inputs: dict[str, dict[str, str]] = {"V0": {}}
        meta: dict[str, dict[str, tuple]] = {"V0": {}}    # input_id -> (text_id, ctx_chars)
        for c in chunks:
            inputs["V0"].setdefault(c[1], texts[c[1]]); meta["V0"].setdefault(c[1], (c[1], 0))
        for v in ("V1", "V2"):
            ids, inp, mt = [], {}, {}
            for c in chunks:
                body = texts[c[1]]
                parts = [c[4], c[5]] if v == "V1" else [doc_title[c[6]][1], c[4], c[5]]
                s = build_input(body, parts)
                i = c[1] if s == body else hid(s)
                ids.append(i)
                if i not in inp:
                    inp[i] = s; mt[i] = (c[1], len(s) - len(body))
            chunk_ids[v], inputs[v], meta[v] = ids, inp, mt
            prog(f"inputs:{v}")
        # deterministic order of inputs
        order = {v: sorted(inputs[v]) for v in VARIANTS}
        weight = {v: Counter(chunk_ids[v]) for v in VARIANTS}
        prog("weights")

        # 3. tokenize
        ntok: dict[str, dict[str, list[int]]] = {v: {} for v in VARIANTS}    # variant -> model -> lengths (with specials), aligned to order[v]
        special: dict[str, int] = {}; unk: dict[str, dict] = {}; prompt_tokens: dict[str, dict] = {}
        tok_seconds: dict[str, float] = {}
        for m in models:
            tk = Tokenizer.from_file(os.path.join(a.tok, m["key"], "tokenizer.json"))
            tk.no_truncation(); tk.no_padding()
            probe = ["가", "의약품 설명서", "abc 123", "1) 이상반응\n두통"]
            sp = {len(e.ids) - len(f.ids) for e, f in zip(tk.encode_batch(probe, add_special_tokens=True),
                                                         tk.encode_batch(probe, add_special_tokens=False))}
            if len(sp) != 1:
                raise SystemExit(f"{m['key']}: special-token count not constant {sp}")
            special[m["key"]] = sp.pop()
            unk_tok = None
            try:
                mdl = json.loads(tk.to_str())["model"]
                if mdl.get("unk_id") is not None:
                    unk_tok = mdl["unk_id"]
                elif mdl.get("unk_token"):
                    unk_tok = tk.token_to_id(mdl["unk_token"])
            except (ValueError, KeyError):
                pass
            ex_task = "Given a web search query, retrieve relevant passages that answer the query"
            q = m["input_format"].get("query") or ""
            qp = (next((p for p in prov if p["key"] == m["key"]))["st_prompts"].get("query")) or q.replace("{task}", ex_task)
            prompt_tokens[m["key"]] = {"query_prompt": qp, "query_prompt_tokens": len(tk.encode(qp, add_special_tokens=False).ids) if qp else 0,
                                       "document_prompt": m["input_format"].get("doc") or "", "document_prompt_tokens": 0}
            ts = time.time()
            for v in VARIANTS:
                arr = []; n_unk = 0; n_all = 0
                seq = order[v]
                for i in range(0, len(seq), BATCH):
                    enc = tk.encode_batch([inputs[v][k] for k in seq[i:i + BATCH]], add_special_tokens=True)
                    if v == "V0" and unk_tok is not None:
                        for e in enc:
                            ids = e.ids; arr.append(len(ids)); n_unk += ids.count(unk_tok); n_all += len(ids)
                    else:
                        arr.extend(len(e) for e in enc)
                ntok[v][m["key"]] = arr
                if v == "V0":
                    unk[m["key"]] = {"unk_id": unk_tok, "unk_tokens": n_unk, "tokens": n_all,
                                     "rate": round(n_unk / n_all, 8) if n_all else None}
                prog(f"tokenize:{m['key']}:{v}")
            tok_seconds[m["key"]] = round(time.time() - ts, 1)
            del tk

        # 4. outputs
        K = [m["key"] for m in models]
        with gzip.GzipFile(os.path.join(out, "tokens/input.jsonl.gz"), "wb", mtime=0) as gz:
            for v in VARIANTS:
                for idx, k in enumerate(order[v]):
                    tid, ctx = meta[v][k]
                    rec = {"variant": v, "input_id": k, "text_id": tid, "n_chars": len(inputs[v][k]), "ctx_chars": ctx,
                           "n_chunks": weight[v][k], "tokens": {mk: ntok[v][mk][idx] for mk in K}}
                    gz.write((json.dumps(rec, ensure_ascii=False, sort_keys=True) + "\n").encode())
        with gzip.GzipFile(os.path.join(out, "tokens/chunk_input.jsonl.gz"), "wb", mtime=0) as gz:
            for n, c in enumerate(chunks):
                gz.write((json.dumps({"chunk_id": c[0], "V0": chunk_ids["V0"][n], "V1": chunk_ids["V1"][n], "V2": chunk_ids["V2"][n]},
                                     sort_keys=True) + "\n").encode())
        dbp = os.path.join(out, "h4_tokens.sqlite")
        if os.path.exists(dbp):
            os.remove(dbp)
        db = sqlite3.connect(dbp)
        db.execute("PRAGMA journal_mode=OFF"); db.execute("PRAGMA synchronous=OFF")
        db.execute("CREATE TABLE input (variant TEXT, input_id TEXT, text_id TEXT, n_chars INT, ctx_chars INT, n_chunks INT, "
                   + ", ".join(f"tok_{k} INT" for k in K) + ", PRIMARY KEY (variant, input_id)) WITHOUT ROWID")
        db.execute("CREATE TABLE chunk_input (chunk_id TEXT PRIMARY KEY, v0 TEXT, v1 TEXT, v2 TEXT) WITHOUT ROWID")
        db.execute("CREATE TABLE model (key TEXT PRIMARY KEY, repo TEXT, revision TEXT, max_tokens INT, special_tokens INT) WITHOUT ROWID")
        for v in VARIANTS:
            db.executemany(f"INSERT INTO input VALUES ({','.join('?' * (6 + len(K)))})",
                           ((v, k, meta[v][k][0], len(inputs[v][k]), meta[v][k][1], weight[v][k], *(ntok[v][mk][i] for mk in K))
                            for i, k in enumerate(order[v])))
        db.executemany("INSERT INTO chunk_input VALUES (?,?,?,?)", ((c[0], chunk_ids["V0"][n], chunk_ids["V1"][n], chunk_ids["V2"][n]) for n, c in enumerate(chunks)))
        db.executemany("INSERT INTO model VALUES (?,?,?,?,?)", ((p["key"], p["repo"], p["revision"], p["max_tokens"], special[p["key"]]) for p in prov))
        db.commit(); db.execute("VACUUM"); db.close()
        prog("export")

        # 5. report
        n_chunks = len(chunks)
        rep = {"version": H4_VERSION, "code_git_sha": a.code_sha, "tokenizers": tok_version, "n5_chunk_set": chunk_set,
               "n_chunks": n_chunks, "n_distinct_texts": len(inputs["V0"]), "models": [], "variants": {}, "doc_groups": {}, "kinds": {},
               "identity": {}, "unk_V0": unk, "special_tokens": special, "prompts": prompt_tokens, "thresholds": THRESHOLDS}
        for p in prov:
            rep["models"].append({k: p[k] for k in ("key", "repo", "revision", "license", "max_tokens", "max_tokens_source", "card_max_tokens",
                                                    "config_values", "embedded_truncation", "embedded_padding", "model_type", "vocab_size",
                                                    "input_format", "dim")})
        chars_total = {v: sum(len(inputs[v][k]) for k in order[v]) for v in VARIANTS}
        for v in VARIANTS:
            w = [weight[v][k] for k in order[v]]
            vr = {"distinct_inputs": len(order[v]), "chunks": n_chunks, "dedup_rate": round(1 - len(order[v]) / n_chunks, 6),
                  "distinct_chars": chars_total[v], "per_model": {}}
            for p in prov:
                mk = p["key"]; vals = ntok[v][mk]; s = special[mk]
                content = [x - s for x in vals]
                vr["per_model"][mk] = {
                    "distinct": wstats(vals), "chunk_weighted": wstats(vals, w),
                    "content_only_distinct_mean": round(sum(content) / len(content), 3),
                    "tokens_to_embed": sum(vals), "chars_per_token": round(chars_total[v] / sum(content), 4),
                    "exceed_model_max": {"distinct": exceed(vals, None, p["max_tokens"]), "chunk_weighted": exceed(vals, w, p["max_tokens"]),
                                         "content_only_distinct": exceed(content, None, p["max_tokens"])},
                    "exceed_thresholds": {str(t): {"distinct": exceed(vals, None, t), "chunk_weighted": exceed(vals, w, t),
                                                   "content_only_distinct": exceed(content, None, t)} for t in THRESHOLDS}}
                if v == "V0":
                    hist = Counter(min(x // 64, 32) for x in vals)
                    vr["per_model"][mk]["histogram_64"] = {f"{b * 64}-{b * 64 + 63}" if b < 32 else "2048+": hist[b] for b in sorted(hist)}
            rep["variants"][v] = vr
        # document groups and chunk kinds (V0 and V2, chunk-weighted: every position counts)
        idx = {v: {k: i for i, k in enumerate(order[v])} for v in VARIANTS}
        for field, dest in ((2, "doc_groups"), (3, "kinds")):
            groups = defaultdict(list)
            for n, c in enumerate(chunks):
                groups[doc_group(c[2]) if field == 2 else c[3]].append(n)
            for g, ns in sorted(groups.items()):
                rec = {"chunks": len(ns)}
                for v in ("V0", "V2"):
                    ii = [idx[v][chunk_ids[v][n]] for n in ns]
                    chars = sum(len(inputs[v][order[v][i]]) for i in ii)
                    rec[v] = {}
                    for p in prov:
                        mk = p["key"]; vals = [ntok[v][mk][i] for i in ii]; cont = sum(vals) - special[mk] * len(vals)
                        rec[v][mk] = {"mean": round(sum(vals) / len(vals), 2), "p95": wstats(vals)["p95"], "max": max(vals),
                                      "chars_per_token": round(chars / cont, 4) if cont else None,
                                      "tokens_per_1000_chars": round(1000 * cont / chars, 2) if chars else None,
                                      "over_model_max": sum(1 for x in vals if x > p["max_tokens"])}
                rep[dest][g] = rec
        for x, y in (("M3", "M4"), ("M1", "M2")):
            if x in special and y in special:
                rep["identity"][f"{x}={y}"] = {v: sum(1 for a_, b_ in zip(ntok[v][x], ntok[v][y]) if a_ != b_) for v in VARIANTS}
        rep["identity"]["tokenizer_json_sha256"] = {p["key"]: next(f["sha256"] for f in p["files"] if f["file"] == "tokenizer.json") for p in prov}
        prog("report")

        with open(os.path.join(out, "reports/h4_report.json"), "w") as fh:
            json.dump(rep, fh, ensure_ascii=False, indent=1, sort_keys=True)
        with open(os.path.join(out, "reports/provenance.json"), "w") as fh:
            json.dump({"models": prov, "sources_checked_at": src.get("checked_at")}, fh, ensure_ascii=False, indent=1, sort_keys=True)
        skip = (sys.prefix, sys.base_prefix, "/usr/", "/proc/", "/sys/", "/dev/", "/etc/", out,
                os.path.realpath(os.path.expanduser("~/.local/state/kda")))
        opened = sorted(p for p in OPENED if not p.startswith(skip) and not p.endswith(".pyc"))
        with open(os.path.join(out, "reports/inputs_opened.json"), "w") as fh:
            json.dump({"files": opened, "socket_events": SOCKETS}, fh, indent=1)
        ru = resource.getrusage(resource.RUSAGE_SELF)
        with open(os.path.join(out, "reports/resources.json"), "w") as fh:
            json.dump({"elapsed_s": round(time.time() - t0, 1), "cpu_user_s": round(ru.ru_utime, 1), "cpu_sys_s": round(ru.ru_stime, 1),
                       "peak_rss_mb": ru.ru_maxrss // 1024, "rayon_threads": os.environ.get("RAYON_NUM_THREADS"), "stage_elapsed_s": stage_t,
                       "tokenize_s_per_model": tok_seconds}, fh, indent=1)
        man = []
        for root, _, fs in os.walk(out):
            for f in sorted(fs):
                rel = os.path.relpath(os.path.join(root, f), out)
                if rel not in ("OUTPUT_MANIFEST.sha256", "reports/resources.json"):
                    man.append((rel, sha256_file(os.path.join(root, f))))
        with open(os.path.join(out, "OUTPUT_MANIFEST.sha256"), "w") as fh:
            fh.writelines(f"{h}  {r}\n" for r, h in sorted(man))
        msg = f"H4 done: {n_chunks} chunks, inputs V0/V1/V2 {len(order['V0'])}/{len(order['V1'])}/{len(order['V2'])}, {round(time.time() - t0)}s"
        print(msg, flush=True)
        if job:
            job.finish(result={"chunks": n_chunks, "ok": True}, summary=msg)
        return 0
    except BaseException as e:  # noqa: BLE001
        if job:
            job.fail(exc_type=type(e).__name__, code="exception")
        raise


if __name__ == "__main__":
    sys.exit(main())

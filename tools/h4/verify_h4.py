#!/usr/bin/env python3
"""Independent verification of an H4 output (does not import build_h4; re-reads N-5 and re-tokenizes a sample).

  ~/Venvs/kda-tok/bin/python -I verify_h4.py --out <main out> [--repro <repro out>] --n5 <N-5 run dir> --tok <dir>
      --sources tokenizer_sources.json [--partial] [--sample-rate 0.02]

V1 inputs      tokenizer files = pinned sha256/git sha1; N-5 input files = N-5 OUTPUT_MANIFEST
V2 coverage    every N-5 chunk once in chunk_input; every referenced input exists; V0 inputs = distinct N-5 texts;
               per-variant chunk weights sum to the chunk count; token counts positive for every model
V3 recount     seeded sample of chunks (+ 500 longest and 500 shortest texts): inputs rebuilt here, input ids and
               token counts recomputed with freshly loaded tokenizers (truncation/padding off)
V4 identity    M3 and M4 share tokenizer.json → identical counts; M1 vs M2 differences reported
V5 repro       main and repro OUTPUT_MANIFEST identical (when --repro is given)
V6 isolation   only the 4 N-5 files, the tokenizer dir and the sources file were opened; no socket use
V7 report      V0 distinct stats, model-max exceed counts and distinct-input counts recomputed from input.jsonl.gz
--partial: for a smoke run on a chunk subset (V2 compares against the subset, V5/V6 as given).
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import html as _html
import json
import os
import random
import re
import sys

_TAGS = re.compile(r"<[^>]*>")


def tidy(t):
    if not t:
        return ""
    return " ".join(_html.unescape(_TAGS.sub("", t)).split())


def make_input(body, parts):
    out = []
    for p in parts:
        if not p or p == body.strip():
            continue
        if out and out[-1] == p:
            continue
        out.append(p)
    if not out:
        return body
    return " > ".join(out) + "\n" + body


def rows(path):
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        return [json.loads(l) for l in fh if l.strip()]


def fsha(p):
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for b in iter(lambda: fh.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser()
    for k in ("out", "n5", "tok", "sources"):
        ap.add_argument(f"--{k}", required=True)
    ap.add_argument("--repro"); ap.add_argument("--partial", action="store_true"); ap.add_argument("--sample-rate", type=float, default=0.02)
    a = ap.parse_args()
    from tokenizers import Tokenizer
    res: dict = {}
    src = json.load(open(a.sources)); keys = [m["key"] for m in src["models"]]
    N5 = os.path.abspath(a.n5)
    files = {"chunk_set": "shard-0002/chunks/chunk_set.jsonl.gz", "chunk_text": "shard-0002/chunks/chunk_text.jsonl.gz",
             "chunk": "shard-0002/chunks/chunk.jsonl.gz", "doc": "shard-0001/extract/doc.jsonl.gz"}

    # V1
    bad = []
    for m in src["models"]:
        for f in m["files"]:
            d = open(os.path.join(a.tok, m["key"], f["file"]), "rb").read()
            ok = len(d) == f["size"] and (hashlib.sha256(d).hexdigest() == f["sha256"] if "sha256" in f
                                          else hashlib.sha1(b"blob %d\0" % len(d) + d).hexdigest() == f["git_blob_sha1"])
            if not ok:
                bad.append(f"{m['key']}/{f['file']}")
    man = {}
    for sh in ("shard-0001", "shard-0002"):
        for l in open(os.path.join(N5, sh, "MANIFEST.sha256")):
            h, p = l.rstrip("\n").split("  ", 1)
            man[f"{sh}/{p.lstrip('./')}"] = h
    n5bad = [k for k, rel in files.items() if man.get(rel) != fsha(os.path.join(N5, rel))]
    res["V1"] = {"ok": not bad and not n5bad, "tokenizer_mismatch": bad, "n5_mismatch": n5bad, "tokenizer_files": sum(len(m["files"]) for m in src["models"])}

    # load outputs and N-5
    inp = rows(os.path.join(a.out, "tokens/input.jsonl.gz"))
    ci = rows(os.path.join(a.out, "tokens/chunk_input.jsonl.gz"))
    by = {(r["variant"], r["input_id"]): r for r in inp}
    texts = {r["text_id"]: r["text"] for r in rows(os.path.join(N5, files["chunk_text"]))}
    dtitle = {r["doc_uid"]: tidy(r.get("title")) for r in rows(os.path.join(N5, files["doc"]))}
    n5chunks = {r["chunk_id"]: r for r in rows(os.path.join(N5, files["chunk"]))}

    # V2
    ids = [r["chunk_id"] for r in ci]
    sub = set(ids) if a.partial else set(n5chunks)
    missing_ref = sum(1 for r in ci for v in ("V0", "V1", "V2") if (v, r[v]) not in by)
    weights = {v: sum(r["n_chunks"] for r in inp if r["variant"] == v) for v in ("V0", "V1", "V2")}
    v0_texts = {r["input_id"] for r in inp if r["variant"] == "V0"}
    expect_texts = {n5chunks[c]["text_id"] for c in sub}
    nonpos = sum(1 for r in inp for k in keys if not isinstance(r["tokens"].get(k), int) or r["tokens"][k] <= 0)
    res["V2"] = {"chunks": len(ids), "duplicates": len(ids) - len(set(ids)), "missing_chunks": len(sub - set(ids)), "extra_chunks": len(set(ids) - sub),
                 "missing_refs": missing_ref, "v0_inputs": len(v0_texts), "v0_expected": len(expect_texts), "weights": weights, "nonpositive_counts": nonpos}
    res["V2"]["ok"] = (res["V2"]["duplicates"] == 0 and not res["V2"]["missing_chunks"] and not res["V2"]["extra_chunks"] and not missing_ref
                       and v0_texts == expect_texts and all(w == len(ids) for w in weights.values()) and nonpos == 0)

    # V3
    rng = random.Random(20261128)
    sample = sorted(c for c in ids if rng.random() < a.sample_rate)
    by_len = sorted(v0_texts, key=lambda t: (len(texts[t]), t))
    extreme_texts = set(by_len[:500] + by_len[-500:])
    first_chunk_of = {}
    for r in ci:
        first_chunk_of.setdefault(r["V0"], r["chunk_id"])
    sample = sorted(set(sample) | {first_chunk_of[t] for t in extreme_texts})
    cmap = {r["chunk_id"]: r for r in ci}
    rebuilt = []
    id_bad = 0
    for c in sample:
        n = n5chunks[c]; body = texts[n["text_id"]]
        sec, art = tidy(n.get("section_title_raw")), tidy(n.get("article_title_raw"))
        for v, parts in (("V0", []), ("V1", [sec, art]), ("V2", [dtitle[n["doc_uid"]], sec, art])):
            s = make_input(body, parts)
            iid = n["text_id"] if s == body else hashlib.sha256(s.encode()).hexdigest()[:16]
            if cmap[c][v] != iid:
                id_bad += 1
            rebuilt.append((v, iid, s))
    uniq = sorted(set(rebuilt))
    tok_bad = {}
    for k in keys:
        t = Tokenizer.from_file(os.path.join(a.tok, k, "tokenizer.json")); t.no_truncation(); t.no_padding()
        got = [len(e.ids) for e in t.encode_batch([s for _, _, s in uniq], add_special_tokens=True)]
        tok_bad[k] = sum(1 for (v, iid, _), g in zip(uniq, got) if by.get((v, iid), {}).get("tokens", {}).get(k) != g)
    res["V3"] = {"sample_chunks": len(sample), "inputs_rechecked": len(uniq), "input_id_mismatch": id_bad, "token_mismatch": tok_bad,
                 "ok": id_bad == 0 and not any(tok_bad.values())}

    # V4
    d34 = sum(1 for r in inp if r["tokens"]["M3"] != r["tokens"]["M4"])
    d12 = {v: sum(1 for r in inp if r["variant"] == v and r["tokens"]["M1"] != r["tokens"]["M2"]) for v in ("V0", "V1", "V2")}
    res["V4"] = {"M3_vs_M4_diff": d34, "M1_vs_M2_diff": d12, "ok": d34 == 0}

    # V5
    if a.repro:
        m1 = open(os.path.join(a.out, "OUTPUT_MANIFEST.sha256")).read(); m2 = open(os.path.join(a.repro, "OUTPUT_MANIFEST.sha256")).read()
        res["V5"] = {"files": len(m1.splitlines()), "identical": m1 == m2, "ok": m1 == m2,
                     "differing": sorted(set(m1.splitlines()) ^ set(m2.splitlines()))[:10]}
    else:
        res["V5"] = {"ok": None, "note": "no repro given"}

    # V6
    op = json.load(open(os.path.join(a.out, "reports/inputs_opened.json")))
    tokdir = os.path.realpath(a.tok)
    allowed = {os.path.realpath(os.path.join(N5, p)) for p in files.values()}
    extra_n5 = [p for p in op["files"] if p.startswith(os.path.realpath(N5)) and p not in allowed]
    research = [p for p in op["files"] if "/research/" in p and p not in allowed]
    others = [p for p in op["files"] if p not in allowed and not p.startswith(tokdir) and not p.endswith((".py", ".json", ".so"))]
    res["V6"] = {"n5_files_opened": sorted(p for p in op["files"] if p in allowed), "unexpected_n5": extra_n5, "unexpected_research": research,
                 "other_non_code": others, "socket_events": op["socket_events"],
                 "ok": len([p for p in op["files"] if p in allowed]) == 4 and not extra_n5 and not research and not others and not op["socket_events"]}

    # V7
    rep = json.load(open(os.path.join(a.out, "reports/h4_report.json")))
    mx = {m["key"]: m["max_tokens"] for m in rep["models"]}
    diffs = []
    for k in keys:
        vals = sorted(r["tokens"][k] for r in inp if r["variant"] == "V0")
        n = len(vals)
        mine = {"p50": vals[max(0, -(-n * 50 // 100) - 1)], "p95": vals[max(0, -(-n * 95 // 100) - 1)], "max": vals[-1],
                "over": sum(1 for x in vals if x > mx[k])}
        theirs = rep["variants"]["V0"]["per_model"][k]
        th = {"p50": theirs["distinct"]["p50"], "p95": theirs["distinct"]["p95"], "max": theirs["distinct"]["max"],
              "over": theirs["exceed_model_max"]["distinct"]["over"]}
        if mine != th:
            diffs.append({k: {"recomputed": mine, "report": th}})
    for v in ("V0", "V1", "V2"):
        if rep["variants"][v]["distinct_inputs"] != sum(1 for r in inp if r["variant"] == v):
            diffs.append({v: "distinct_inputs"})
    res["V7"] = {"diffs": diffs, "ok": not diffs}

    res["all_ok"] = all(x.get("ok") is not False for x in res.values() if isinstance(x, dict))
    print(json.dumps(res, ensure_ascii=False, indent=1))
    return 0 if res["all_ok"] else 1


if __name__ == "__main__":
    sys.exit(main())

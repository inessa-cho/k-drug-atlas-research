#!/usr/bin/env python3
"""N-5: document extraction and chunking for K-Drug Atlas (n5-v1.1). Stdlib only.

  python3 -I build_n5.py --n1 <N-1 run dir> --n3 <N-3 run dir> --out <dir> --job-id <id> [--workers 4] [--max-parts N]

Inputs (read-only): N-1 norm-v1.1 permit_detail (EE/UD/NB/PN document fields) and easy_drug (7 *Qesitm answers);
N-3 canonical tables dur_rule, dur_item_flag (warning texts and remarks) and recall_row (recall reasons, H1).
Outputs: <out>/n5_extract.sqlite + extract/{doc,doc_link,doc_unit,unit_text}.jsonl.gz,
         <out>/n5_chunks.sqlite + chunks/{chunk_set,chunk_text,chunk}.jsonl.gz, reports/*.json, OUTPUT_MANIFEST.sha256

Policy (docs/data-audit/2026-11-28/N-5_PLAN.md, approved 2026-11-28 with H1–H3; Ray benchmark → local multiprocessing):
  • extraction keeps every paragraph and table with its full path and provenance; texts are the N-1 values, unchanged
  • chunking reads only the extracted units (doc_unit); struct-article-v1, cap 1,000 characters (H3)
  • chunk bodies are stored once by content (chunk_text, H2) and linked to every position (chunk)
  • no attached files are downloaded; the ATC reference CSV is never opened; no embeddings, indexes or tokenizers
"""
from __future__ import annotations

import argparse
import glob
import gzip
import hashlib
import json
import os
import re
import resource
import sqlite3
import sys
import time
from collections import Counter, defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.expanduser("~/.local/lib/kda"))
import n5_core as c  # noqa: E402

try:
    import kda_state  # noqa: E402
except ImportError:
    kda_state = None

N3_TABLES = {"dur_rule", "dur_item_flag", "recall_row"}
TEXT_SOURCES = [("dur_rule", "prohbt_content", "dur_rule_content", "rule_id"), ("dur_rule", "remark", "dur_rule_remark", "rule_id"),
                ("dur_item_flag", "prohbt_content", "dur_flag_content", "rec_uid"), ("dur_item_flag", "remark", "dur_flag_remark", "rec_uid"),
                ("recall_row", "reason", "recall_reason", "rec_uid")]
WS = re.compile(r"\S+")

SCHEMA = {
    "doc": ["doc_uid", "dataset", "field", "doc_type", "rec_uid", "item_seq", "title", "n_units", "n_chars", "text_check", "doc_text_hash"],
    "doc_link": ["doc_uid", "source_table", "source_field", "source_key"],
    "doc_unit": ["doc_uid", "unit_no", "kind", "section_no", "section_title_raw", "article_no", "article_title_raw", "heading_norm",
                 "para_no", "text_hash", "raw_text_hash", "html", "cells", "n_chars"],
    "unit_text": ["text_hash", "text", "n_chars"],
    "chunk_set": ["chunk_set_id", "chunker", "version", "params", "code_git_sha", "n_chunks", "n_texts"],
    "chunk_text": ["text_id", "text", "n_chars", "n_ws_tokens"],
    "chunk": ["chunk_id", "chunk_set_id", "doc_uid", "doc_type", "item_seq", "ord", "first_unit", "last_unit", "char_start", "char_end",
              "row_start", "row_end", "row_char_start", "header_repeated", "kind", "hard_cut", "text_id", "section_title_raw",
              "article_title_raw", "heading_norm", "n_chars"],
}
PK = {"doc": ["doc_uid"], "doc_link": ["doc_uid", "source_table", "source_field", "source_key"], "doc_unit": ["doc_uid", "unit_no"],
      "unit_text": ["text_hash"], "chunk_set": ["chunk_set_id"], "chunk_text": ["text_id"], "chunk": ["chunk_id"]}
DBS = {"n5_extract.sqlite": ("extract", ["doc", "doc_link", "doc_unit", "unit_text"]),
       "n5_chunks.sqlite": ("chunks", ["chunk_set", "chunk_text", "chunk"])}


class Acc:
    """Accumulates compact rows; long strings are kept once (by hash)."""

    def __init__(self, chunker):
        self.chunker = chunker
        self.docs, self.units, self.chunks, self.links = [], [], [], []
        self.utext: dict[str, str] = {}
        self.ctext: dict[str, str] = {}
        self.ws_positions = 0

    def _t(self, s):
        h = c.text_hash(s)
        self.utext.setdefault(h, s)
        return h

    def add(self, docs, units, chunks, doc_type_of=None, item_of=None):
        self.docs += docs
        for u in units:                                 # tuple in SCHEMA["doc_unit"] order (4M rows: no dicts)
            th = self._t(u[9])
            self.units.append(u[:9] + (th, None if u[10] is None else self._t(u[10]), u[11], u[12], len(u[9])))
        meta = {x["doc_uid"]: (x["doc_type"], x["item_seq"]) for x in docs}
        for ch in chunks:
            tx = ch.pop("text")
            tid = c.text_hash(tx)
            self.ctext.setdefault(tid, tx)
            ch["text_id"], ch["n_chars"] = tid, len(tx)
            ch["doc_type"], ch["item_seq"] = meta[ch["doc_uid"]]
            self.ws_positions += len(WS.findall(tx))
            self.chunks.append(ch)


def permit_parts(n1, max_parts, opened):
    ps = sorted(glob.glob(os.path.join(n1, "shard-*", "permit_detail", "part-*.jsonl.gz")))
    ps = ps[:max_parts] if max_parts else ps
    for p in ps:
        if c.FORBIDDEN.search(p):
            raise SystemExit(f"refusing restricted path {p}")
        opened.append(os.path.relpath(p, n1))
    return ps


def _work(p):
    return c.process_permit_part(p)


def easy(n1, acc, max_parts, opened):
    ps = sorted(glob.glob(os.path.join(n1, "shard-*", "easy_drug", "part-*.jsonl.gz")))
    for p in ps[:max_parts] if max_parts else ps:
        opened.append(os.path.relpath(p, n1))
        for r in c.read_part(p):
            d, u = c.extract_easy_record(r)
            chunks = []
            for x in d:
                chunks += acc.chunker.split([y for y in u if y[0] == x["doc_uid"]])
            acc.add(d, u, chunks)


def short_texts(n3, acc, read):
    """Distinct DUR warnings/remarks and recall reasons: one document per distinct text, many-to-many links."""
    root = os.path.join(n3, "shard-0001", "tables")
    seen = {}
    for t, col, dtype, keycol in TEXT_SOURCES:
        read.add(t)
        with gzip.open(os.path.join(root, f"{t}.jsonl.gz"), "rt", encoding="utf-8") as fh:
            for line in fh:
                r = json.loads(line)
                v = r.get(col)
                if not isinstance(v, str) or not v.strip():
                    continue
                uid = c.hx(16, "text", dtype, c.text_hash(v))
                acc.links.append({"doc_uid": uid, "source_table": f"n3.{t}", "source_field": col, "source_key": str(r[keycol])})
                if uid not in seen:
                    seen[uid] = (dtype, v)
    for uid in sorted(seen):
        dtype, v = seen[uid]
        u = [(uid, 1, "para", None, None, None, None, None, 1, v, None, False, None)]
        d = [{"doc_uid": uid, "dataset": "n3", "field": dtype, "doc_type": dtype, "rec_uid": None, "item_seq": None, "title": None,
              "n_units": 1, "n_chars": len(v), "text_check": None, "doc_text_hash": hashlib.sha256(c.canon([v]).encode()).hexdigest()[:16]}]
        acc.add(d, u, acc.chunker.split(u))


def write(acc: Acc, out, code_sha, meta):
    T = {"doc": acc.docs, "doc_link": acc.links, "doc_unit": acc.units,
         "unit_text": [{"text_hash": h, "text": s, "n_chars": len(s)} for h, s in acc.utext.items()],
         "chunk_text": [{"text_id": h, "text": s, "n_chars": len(s), "n_ws_tokens": len(WS.findall(s))} for h, s in acc.ctext.items()],
         "chunk": acc.chunks}
    ch = acc.chunker
    T["chunk_set"] = [{"chunk_set_id": ch.set_id, "chunker": ch.name, "version": ch.version, "params": ch.params,
                       "code_git_sha": code_sha, "n_chunks": len(acc.chunks), "n_texts": len(acc.ctext)}]
    def sk(t):
        if t == "doc_unit":
            return lambda r: (r[0], r[1])
        return lambda r: tuple("" if r.get(k) is None else (f"{r[k]:012d}" if isinstance(r[k], int) else str(r[k])) for k in PK[t])
    for t in T:
        T[t].sort(key=sk(t))
    get = lambda t, r, x, i: r[i] if t == "doc_unit" else r.get(x)  # noqa: E731
    digests, counts = {}, {}
    for dbname, (sub, tables) in DBS.items():
        os.makedirs(os.path.join(out, sub), exist_ok=True)
        dbp = os.path.join(out, dbname)
        if os.path.exists(dbp):
            os.remove(dbp)
        db = sqlite3.connect(dbp)
        db.execute("PRAGMA journal_mode=OFF"); db.execute("PRAGMA synchronous=OFF")
        for t in tables:
            cols = SCHEMA[t]
            db.execute(f"CREATE TABLE {t} ({', '.join(x + ' TEXT' for x in cols)}, PRIMARY KEY({', '.join(PK[t])}))")
            h = hashlib.sha256(); dup = 0; last = None
            with gzip.GzipFile(os.path.join(out, sub, f"{t}.jsonl.gz"), "wb", mtime=0) as gz:
                for r in T[t]:
                    k = sk(t)(r)
                    dup += k == last; last = k
                    line = (c.canon({x: get(t, r, x, i) for i, x in enumerate(cols)}) + "\n").encode(); gz.write(line); h.update(line)
            if dup:
                raise SystemExit(f"duplicate primary key in {t}: {dup}")
            db.executemany(f"INSERT INTO {t} VALUES ({', '.join('?' for _ in cols)})",
                           ([None if (v := get(t, r, x, i)) is None else (c.canon(v) if isinstance(v, (list, dict, bool)) else str(v))
                             for i, x in enumerate(cols)] for r in T[t]))
            digests[t], counts[t] = h.hexdigest(), len(T[t])
        for t, col in (("doc", "item_seq"), ("doc", "rec_uid"), ("doc_link", "source_key"), ("doc_unit", "text_hash"),
                       ("chunk", "doc_uid"), ("chunk", "text_id"), ("chunk", "item_seq")):
            if t in tables:
                db.execute(f"CREATE INDEX idx_{t}_{col} ON {t}({col})")
        db.execute("CREATE TABLE build_meta (key TEXT PRIMARY KEY, value TEXT)")
        db.executemany("INSERT INTO build_meta VALUES (?,?)", sorted((k, v if isinstance(v, str) else c.canon(v)) for k, v in meta.items()))
        db.commit()
        integ = db.execute("PRAGMA integrity_check").fetchone()[0]
        db.execute("VACUUM"); db.close()
        digests[f"{dbname}:integrity"] = integ
    return T, counts, digests


def summary(T, acc):
    ch, docs = T["chunk"], T["doc"]
    lens = sorted(x["n_chars"] for x in ch)
    q = lambda xs, p: xs[min(len(xs) - 1, int(len(xs) * p))] if xs else None  # noqa: E731
    covered = defaultdict(set)
    for x in ch:
        for u in range(x["first_unit"], x["last_unit"] + 1):
            covered[x["doc_uid"]].add(u)
    blank_uncovered = sum(1 for u in T["doc_unit"] if u[1] not in covered[u[0]])
    return {
        "docs_by_type": dict(sorted(Counter(d["doc_type"] for d in docs).items())),
        "units": len(T["doc_unit"]), "units_by_kind": dict(Counter(u[2] for u in T["doc_unit"])),
        "units_html": sum(1 for u in T["doc_unit"] if u[11]), "unit_texts_distinct": len(T["unit_text"]),
        "units_not_in_any_chunk": blank_uncovered,
        "docs_text_check_false": sum(1 for d in docs if d["text_check"] is False),
        "doc_links": len(T["doc_link"]), "doc_links_by_source": dict(Counter(f"{l['source_table']}.{l['source_field']}" for l in T["doc_link"])),
        "chunks": len(ch), "chunks_by_doc_type": dict(sorted(Counter(x["doc_type"] for x in ch).items())),
        "chunks_by_kind": dict(Counter(x["kind"] for x in ch)), "hard_cut": sum(x["hard_cut"] for x in ch),
        "chunks_over_cap": sum(1 for x in ch if x["n_chars"] > acc.chunker.cap),
        "chunk_chars": {"p50": q(lens, .5), "p90": q(lens, .9), "p99": q(lens, .99), "max": lens[-1] if lens else None, "sum": sum(lens)},
        "chunk_texts_distinct": len(T["chunk_text"]),
        "chunk_text_chars_distinct": sum(x["n_chars"] for x in T["chunk_text"]),
        "ws_tokens_all_positions": acc.ws_positions, "ws_tokens_distinct_texts": sum(x["n_ws_tokens"] for x in T["chunk_text"]),
        "chunk_set_id": acc.chunker.set_id, "chunker": acc.chunker.name, "params": acc.chunker.params,
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    for k in ("n1", "n3", "out", "job-id"):
        ap.add_argument(f"--{k}", required=True)
    ap.add_argument("--workers", type=int, default=4); ap.add_argument("--max-parts", type=int); ap.add_argument("--code-sha", default="unknown")
    a = ap.parse_args(argv)
    t0 = time.time()
    n1, n3, out = (os.path.expanduser(x) for x in (a.n1, a.n3, a.out))
    for p in (n1, n3):
        if c.FORBIDDEN.search(p):
            raise SystemExit("refusing restricted path")
    job = kda_state.Job(a.job_id, kind="n5-chunk", run_id=a.job_id, heartbeat_s=60) if kda_state else None
    opened, read3 = [], set()
    ps = permit_parts(n1, a.max_parts, opened)
    if job:
        job.start(total=len(ps) + 3, unit="steps", summary=f"N-5 extraction + chunking {c.N5_VERSION}")
    try:
        acc = Acc(c.StructArticle(cap=1000))
        step = 0
        if a.workers > 1:
            import multiprocessing as mp  # noqa: PLC0415
            with mp.get_context("fork").Pool(a.workers) as pool:
                for res in pool.imap(_work, ps):        # ordered: same result as a single process
                    acc.add(res["docs"], res["units"], res["chunks"]); step += 1
                    if job:
                        job.progress(done=step, stage="extract:permit_detail")
        else:
            for p in ps:
                res = _work(p); acc.add(res["docs"], res["units"], res["chunks"]); step += 1
                if job:
                    job.progress(done=step, stage="extract:permit_detail")
        easy(n1, acc, a.max_parts, opened); step += 1
        if job:
            job.progress(done=step, stage="extract:easy_drug")
        short_texts(n3, acc, read3); step += 1
        if job:
            job.progress(done=step, stage="extract:dur_recall_texts")
        meta = {"n5_version": c.N5_VERSION, "code_git_sha": a.code_sha, "partial": bool(a.max_parts),
                "input_n1_run": os.path.basename(os.path.normpath(n1)), "input_n3_run": os.path.basename(os.path.normpath(n3)),
                "chunk_set_id": acc.chunker.set_id}
        T, counts, digests = write(acc, out, a.code_sha, meta); step += 1
        if job:
            job.progress(done=step, stage="export")
        sm = summary(T, acc)
        R = os.path.join(out, "reports"); os.makedirs(R, exist_ok=True)
        rep = {"schema": "kda-n5-report/v1", "job_id": a.job_id, "workers": a.workers, **meta, "row_counts": counts, "digests": digests, "summary": sm}
        for name, obj in (("n5_report", rep), ("n5_summary", sm),
                          ("inputs_opened", {"n1_files": sorted(set(opened)), "n1_n": len(set(opened)), "n3_tables": sorted(read3),
                                             "forbidden_paths_opened": [p for p in opened if c.FORBIDDEN.search(p)]})):
            with open(os.path.join(R, f"{name}.json"), "w", encoding="utf-8") as fh:
                json.dump(obj, fh, ensure_ascii=False, indent=1, sort_keys=True)
        ru, rc = resource.getrusage(resource.RUSAGE_SELF), resource.getrusage(resource.RUSAGE_CHILDREN)
        with open(os.path.join(R, "resources.json"), "w") as fh:
            json.dump({"job_id": a.job_id, "elapsed_s": round(time.time() - t0, 1), "peak_rss_mb": ru.ru_maxrss // 1024,
                       "children_peak_rss_mb": rc.ru_maxrss // 1024, "cpu_user_s": round(ru.ru_utime + rc.ru_utime, 1),
                       "cpu_sys_s": round(ru.ru_stime + rc.ru_stime, 1), "workers": a.workers}, fh, indent=1, sort_keys=True)
        lines = []
        for root, _, files in os.walk(out):
            for f in files:
                rel = os.path.relpath(os.path.join(root, f), out)
                if rel in ("OUTPUT_MANIFEST.sha256", "reports/resources.json", "reports/n5_report.json"):
                    continue
                hh = hashlib.sha256()
                with open(os.path.join(root, f), "rb") as fh:
                    for b in iter(lambda: fh.read(1 << 20), b""):
                        hh.update(b)
                lines.append(f"{hh.hexdigest()}  {rel}")
        with open(os.path.join(out, "OUTPUT_MANIFEST.sha256"), "w") as fh:
            fh.write("\n".join(sorted(lines, key=lambda l: l[66:])) + "\n")
        ok = (all(v == "ok" for k, v in digests.items() if k.endswith(":integrity")) and sm["chunks_over_cap"] == 0)
        msg = f"N-5 done: {sum(sm['docs_by_type'].values())} docs, {sm['units']} units, {sm['chunks']} chunks ({sm['chunk_texts_distinct']} distinct), {round(time.time() - t0)}s"
        if job:
            (job.finish(result={"chunks": sm["chunks"], "ok": bool(ok)}, summary=msg) if ok else job.fail(exc_type="CheckFailed", code="n5_checks"))
        print(msg + ("" if ok else " (checks FAILED)"))
        return 0 if ok else 2
    except Exception as e:  # noqa: BLE001
        if job:
            job.fail(exc_type=type(e).__name__, code="exception")
        raise


if __name__ == "__main__":
    sys.exit(main())

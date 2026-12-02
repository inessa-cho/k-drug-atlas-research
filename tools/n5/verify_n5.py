#!/usr/bin/env python3
"""Independent verification of an N-5 output (read-only). Stdlib only; does not import n5_core.

  python3 -I verify_n5.py --out <n5 dir> --n1 <N-1 run dir> --n3-db <n3.sqlite> [--repro <dir>] [--sample-every 997]
                          [--raw-root ~/research/k-drug-atlas] [--max-parts N]

V2 document and unit counts equal the N-1 structure   V3 text preserved: units = N-1 paragraphs (text and raw) and\ntitle-only headings (raw exact, letters kept),
chunks = their units (joiner "\\n", split pieces, table rows)   V4 every non-blank unit in exactly one chunk span, no chunk
over the cap   V5 ids: text_id/text_hash recomputed, chunk ids unique   V6 provenance sample chunk → unit → doc → N-1
record → raw file, and short-text docs → N-3 rows   V7 reproducibility   V8 inputs
(V1 = `rsm verify` of the input runs is recorded separately by the run procedure.)
"""
from __future__ import annotations

import argparse
import glob
import gzip
import hashlib
import html
import json
import os
import re
import sqlite3
import sys
import unicodedata
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict

FORBIDDEN = re.compile(r"hira[-_]atc|atc[-_]mapping|reference-hira-atc", re.I)
DOCS = ("EE", "UD", "NB", "PN")
EASY = ("efcyQesitm", "useMethodQesitm", "atpnWarnQesitm", "atpnQesitm", "intrcQesitm", "seQesitm", "depositMethodQesitm")
CAP, JOIN = 1000, "\n"


def canon(o):
    return json.dumps(o, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def th(s):
    return hashlib.sha256(s.encode()).hexdigest()[:16]


def doc_uid(*p):
    return hashlib.sha256(canon(list(p)).encode()).hexdigest()[:16]


def jl(path):
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                yield json.loads(line)


def raw_records(path):
    if path.endswith(".xml"):
        root = ET.fromstring(open(path, "rb").read())
        return [{e.tag: (e.text if e.text is not None else "") for e in it} for it in root.findall("./body/items/item")]
    with open(path, encoding="utf-8") as fh:
        d = json.load(fh)
    return [it["item"] if isinstance(it, dict) and list(it) == ["item"] else it for it in d["body"]["items"] or []]


def paragraphs(v):
    """N-1 document value -> [(text, raw_text, cells, title)] in document order (own walk). A title that has nothing under
    it (article without paragraphs, section without articles and paragraphs) is expected as one heading unit: text None,
    title = the raw title (its text is checked for exact raw + letter preservation, not re-derived here)."""
    out = []
    for s in v.get("sections") or []:
        arts, loose = s.get("articles") or [], s.get("paragraphs") or []
        if not arts and not loose and (s.get("title") or "").strip():
            out.append((None, None, None, s["title"])); continue
        for a in arts:
            ps = a.get("paragraphs") or []
            if not ps and (a.get("title") or "").strip():
                out.append((None, None, None, a["title"]))
            for p in ps:
                out.append((p.get("text") or "", p.get("raw_text"), p.get("tables") or None, None))
        for p in loose:
            out.append((p.get("text") or "", p.get("raw_text"), p.get("tables") or None, None))
    if v.get("loose_text"):
        out.append((v["loose_text"], None, None, None))
    return out


TAGS = re.compile(r"<\s*/?\s*(?:p|br|table|thead|tbody|tfoot|tr|td|th|caption|colgroup|col|sub|sup|img|span|div|u|b|i|em|strong|"
                  r"font|hr|ul|ol|li|a|center|small|big|strike|s|pre|blockquote|h[1-6])\b[^>]*>", re.I)


def letters(s):
    return Counter(re.findall(r"[^\W_]", unicodedata.normalize("NFC", s)))


def title_letters_ok(raw, text):
    """Every letter/digit of the raw title (markup removed) is in the unit text, and nothing else was added
    (the only additions allowed are the N-1 markers '_', '^', '[image]')."""
    want = letters(TAGS.sub(" ", html.unescape(raw)))
    got = letters(text.replace("[image]", ""))
    return want == got


def table_rows(cells):
    return [" | ".join("" if x is None else str(x).replace("\n", " ") for x in row) for tb in cells for row in tb]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True); ap.add_argument("--n1", required=True); ap.add_argument("--n3-db", required=True)
    ap.add_argument("--repro"); ap.add_argument("--sample-every", type=int, default=997)
    ap.add_argument("--raw-root", default="~/research/k-drug-atlas"); ap.add_argument("--max-parts", type=int)
    a = ap.parse_args()
    out, n1 = os.path.expanduser(a.out), os.path.expanduser(a.n1)
    X, C = os.path.join(out, "extract"), os.path.join(out, "chunks")
    res = {}

    utext = {r["text_hash"]: r["text"] for r in jl(os.path.join(X, "unit_text.jsonl.gz"))}
    bad_hash = sum(1 for h, s in utext.items() if th(s) != h)
    docs = {d["doc_uid"]: d for d in jl(os.path.join(X, "doc.jsonl.gz"))}
    units = defaultdict(list)
    for u in jl(os.path.join(X, "doc_unit.jsonl.gz")):
        units[u["doc_uid"]].append((u["unit_no"], u["kind"], u["text_hash"], u["raw_text_hash"], u["cells"]))
    ctext = {r["text_id"]: r["text"] for r in jl(os.path.join(C, "chunk_text.jsonl.gz"))}
    bad_tid = sum(1 for h, s in ctext.items() if th(s) != h)
    chunks = defaultdict(list); n_chunks = 0; ids = set(); dup_ids = 0; over_cap = 0; hard = 0; nchar_bad = 0
    for ch in jl(os.path.join(C, "chunk.jsonl.gz")):
        n_chunks += 1
        dup_ids += ch["chunk_id"] in ids; ids.add(ch["chunk_id"])
        t = ctext[ch["text_id"]]
        over_cap += len(t) > CAP; hard += ch["hard_cut"]; nchar_bad += ch["n_chars"] != len(t)
        chunks[ch["doc_uid"]].append(ch)

    # ---------------------------------------------------------------- walk N-1 independently
    want_docs, want_units, seen_docs = Counter(), 0, set()
    n_heading = heading_bad = 0
    text_bad, raw_bad, path_bad = [], 0, 0
    trace, k = {}, 0
    sources = []
    for ds in ("permit_detail", "easy_drug"):
        ps = sorted(glob.glob(os.path.join(n1, "shard-*", ds, "part-*.jsonl.gz")))
        sources += [(ds, p) for p in (ps[: a.max_parts] if a.max_parts else ps)]
    for ds, p in sources:
        for i, line in enumerate(gzip.open(p, "rt", encoding="utf-8")):
            if not line.strip():
                continue
            r = json.loads(line)
            if ds == "permit_detail":
                items = []
                for d in DOCS:
                    v = (r["fields"].get(f"{d}_DOC_DATA") or {}).get("value")
                    if v:
                        items.append((d, f"{d}_DOC_DATA", paragraphs(v)))
            else:
                items = [(f"easy:{f}", f, [(r["fields"][f]["value"], None, None, None)]) for f in EASY if (r["fields"].get(f) or {}).get("value")]
            for dtype, field, paras in items:
                uid = doc_uid(r["rec_uid"], field)
                want_docs[dtype] += 1; want_units += len(paras); seen_docs.add(uid)
                us = units.get(uid, [])
                got = [utext.get(u[2]) for u in us]
                heads = [(u, x) for u, x in zip(us, paras) if x[3] is not None]
                n_heading += len(heads)
                hbad = sum(1 for u, x in heads if u[1] != "heading" or (utext.get(u[3]) if u[3] else utext.get(u[2])) != x[3]
                           or not title_letters_ok(x[3], utext.get(u[2]) or ""))
                heading_bad += hbad
                if (len(us) != len(paras) or hbad or any(g != x[0] for g, x in zip(got, paras) if x[3] is None)
                        or sum(u[1] == "heading" for u in us) != len(heads) or [u[0] for u in us] != list(range(1, len(us) + 1))):
                    if len(text_bad) < 10:
                        text_bad.append(uid)
                    else:
                        text_bad.append(None)
                for u, x in zip(us, paras):
                    if x[3] is not None:
                        continue
                    raw = utext.get(u[3]) if u[3] else utext.get(u[2])
                    raw_bad += (x[1] if x[1] is not None else x[0]) != raw
                    path_bad += (u[4] or None) != x[2]
                dd = docs.get(uid)
                if dd is None or dd["rec_uid"] != r["rec_uid"] or dd["doc_type"] != dtype:
                    path_bad += 1
                k += 1
                if k % a.sample_every == 0:
                    trace[uid] = (ds, p, i)
    n1_docs = {u for u, d in docs.items() if d["dataset"] in ("permit_detail", "easy_drug")}
    got_docs = Counter(d["doc_type"] for u, d in docs.items() if u in n1_docs)
    res["V2_counts"] = {"ok": got_docs == want_docs and sum(len(units[u]) for u in n1_docs) == want_units and n1_docs == seen_docs,
                        "docs_expected": dict(sorted(want_docs.items())), "docs_got": dict(sorted(got_docs.items())),
                        "units_expected": want_units, "units_got": sum(len(units[u]) for u in n1_docs),
                        "docs_missing": len(seen_docs - n1_docs), "docs_extra": len(n1_docs - seen_docs)}

    # ---------------------------------------------------------------- V3/V4 chunks vs units
    cbad, cover_bad, uncovered_nonblank, uncovered_blank = [], 0, 0, 0
    for uid, us in units.items():
        txt = {u[0]: utext[u[2]] for u in us}
        cells = {u[0]: u[4] for u in us}
        cov = Counter()
        splits, tables = defaultdict(list), defaultdict(list)
        for ch in chunks.get(uid, []):
            t = ctext[ch["text_id"]]
            if ch["kind"] == "text":
                want = JOIN.join(txt[n] for n in range(ch["first_unit"], ch["last_unit"] + 1))
                if t != want:
                    cbad.append(ch["chunk_id"])
                for n in range(ch["first_unit"], ch["last_unit"] + 1):
                    cov[n] += 1
            elif ch["kind"] == "split":
                splits[ch["first_unit"]].append((ch["char_start"], ch["char_end"], t))
            elif ch["kind"] == "table":
                tables[ch["first_unit"]].append(ch)
        for n, ps in splits.items():
            ps.sort()
            if "".join(x[2] for x in ps) != txt[n] or ps[0][0] != 0 or any(ps[j][1] != ps[j + 1][0] for j in range(len(ps) - 1)):
                cbad.append(f"{uid}:{n}:split")
            cov[n] += 1
        for n, cs in tables.items():
            rows = table_rows(cells[n])
            seen_rows = []
            for ch in sorted(cs, key=lambda x: (x["row_start"], x.get("row_char_start") or 0)):
                t = ctext[ch["text_id"]].split(JOIN) if not ch.get("row_char_start") and not ch["hard_cut"] else None
                if t is not None:
                    body = t[1:] if ch.get("header_repeated") else t
                    if body != rows[ch["row_start"]:ch["row_end"]]:
                        cbad.append(f"{uid}:{n}:table")
                    seen_rows += list(range(ch["row_start"], ch["row_end"]))
                elif ch.get("row_char_start") in (0, None):
                    seen_rows.append(ch["row_start"])
            if sorted(set(seen_rows)) != list(range(len(rows))) or len(seen_rows) != len(set(seen_rows)):
                cbad.append(f"{uid}:{n}:table_rows")
            cov[n] += 1
        for n, s in txt.items():
            if cov[n] > 1:
                cover_bad += 1
            elif cov[n] == 0:
                if s.strip():
                    uncovered_nonblank += 1
                else:
                    uncovered_blank += 1
    res["V3_text_preserved"] = {"ok": not text_bad and raw_bad == 0 and path_bad == 0 and not cbad and heading_bad == 0,
                                "docs_text_mismatch": len(text_bad), "examples": [x for x in text_bad if x][:5],
                                "heading_units_expected": n_heading, "heading_units_bad": heading_bad,
                                "raw_text_mismatch": raw_bad, "cells_or_doc_meta_mismatch": path_bad,
                                "chunk_text_mismatch": len(cbad), "chunk_examples": cbad[:5]}
    res["V4_boundaries"] = {"ok": cover_bad == 0 and uncovered_nonblank == 0 and over_cap == 0,
                            "units_in_several_chunks": cover_bad, "nonblank_units_uncovered": uncovered_nonblank,
                            "blank_units_uncovered": uncovered_blank, "chunks_over_cap": over_cap, "hard_cut": hard, "chunks": n_chunks}
    res["V5_ids"] = {"ok": bad_hash == 0 and bad_tid == 0 and dup_ids == 0 and nchar_bad == 0 and set(ctext) == {c["text_id"] for cs in chunks.values() for c in cs},
                     "unit_text_hash_mismatch": bad_hash, "text_id_mismatch": bad_tid, "duplicate_chunk_ids": dup_ids,
                     "n_chars_mismatch": nchar_bad, "chunk_texts": len(ctext)}

    # ---------------------------------------------------------------- V6 provenance
    raw_root = os.path.expanduser(a.raw_root)
    ok = n = empty_traced = 0; fails = []; cache = {}
    for uid, (ds, p, i) in sorted(trace.items()):
        for j, line in enumerate(gzip.open(p, "rt", encoding="utf-8")):
            if j == i:
                r = json.loads(line); break
        pv = r["_prov"]; rp = os.path.join(raw_root, pv["run_id"], pv["shard"], pv["raw_path"])
        if rp not in cache:
            with open(rp, "rb") as fh:
                sha = hashlib.sha256(fh.read()).hexdigest()
            cache.clear(); cache[rp] = (sha, raw_records(rp))
        sha, recs = cache[rp]
        km = pv.get("raw_keys", {})
        recon = {km.get(f, f): v["raw"] for f, v in r["fields"].items()}
        good = sha == pv["raw_sha256"] and canon(recs[pv["index"]]) == canon(recon) and docs[uid]["rec_uid"] == r["rec_uid"] and (bool(chunks.get(uid)) or not any(utext[u[2]].strip() for u in units.get(uid, [])))
        n += 1; ok += good; empty_traced += not units.get(uid)
        if not good and len(fails) < 5:
            fails.append(uid)
    n3 = sqlite3.connect(f"file:{os.path.expanduser(a.n3_db)}?mode=ro&immutable=1", uri=True)
    links = list(jl(os.path.join(X, "doc_link.jsonl.gz")))
    lk_ok = lk_n = 0
    keycol = {"n3.dur_rule": "rule_id", "n3.dur_item_flag": "rec_uid", "n3.recall_row": "rec_uid"}
    for l in links[:: max(1, a.sample_every // 10)]:
        t = l["source_table"]
        row = n3.execute(f"SELECT {l['source_field']} FROM {t[3:]} WHERE {keycol[t]} = ?", [l["source_key"]]).fetchone()
        lk_n += 1; lk_ok += bool(row) and row[0] == utext[units[l["doc_uid"]][0][2]]
    want_links = sum(n3.execute(f"SELECT COUNT(*) FROM {t} WHERE {c} IS NOT NULL AND TRIM({c}) <> ''").fetchone()[0]
                     for t, c in (("dur_rule", "prohbt_content"), ("dur_rule", "remark"), ("dur_item_flag", "prohbt_content"),
                                  ("dur_item_flag", "remark"), ("recall_row", "reason")))
    n3.close()
    res["V6_provenance"] = {"ok": n > 0 and ok == n and lk_ok == lk_n and len(links) == want_links,
                            "n1_docs_traced_to_raw": [ok, n], "traced_docs_without_text": empty_traced, "short_text_links_checked": [lk_ok, lk_n],
                            "doc_links": len(links), "doc_links_expected": want_links, "failures": fails}

    # ---------------------------------------------------------------- V7 reproducibility
    if a.repro:
        def man(d):
            with open(os.path.join(d, "OUTPUT_MANIFEST.sha256")) as fh:
                return dict(reversed(x.split("  ", 1)) for x in fh.read().splitlines() if x)
        m1, m2 = man(out), man(os.path.expanduser(a.repro))
        diff = sorted(p for p in set(m1) | set(m2) if m1.get(p) != m2.get(p))
        res["V7_reproducibility"] = {"ok": not diff, "files_compared": len(set(m1) | set(m2)), "differing": diff[:20]}

    # ---------------------------------------------------------------- V8 inputs + sqlite
    with open(os.path.join(out, "reports", "inputs_opened.json")) as fh:
        op = json.load(fh)
    integ = {}
    for dbn in ("n5_extract.sqlite", "n5_chunks.sqlite"):
        db = sqlite3.connect(f"file:{os.path.join(out, dbn)}?mode=ro", uri=True)
        integ[dbn] = db.execute("PRAGMA integrity_check").fetchone()[0]
        db.close()
    res["V8_inputs"] = {"ok": not op["forbidden_paths_opened"] and all(("/permit_detail/" in f or "/easy_drug/" in f) for f in op["n1_files"])
                        and set(op["n3_tables"]) <= {"dur_rule", "dur_item_flag", "recall_row"} and all(v == "ok" for v in integ.values()),
                        "n1_files": op["n1_n"], "n3_tables": op["n3_tables"], "forbidden_paths_opened": op["forbidden_paths_opened"],
                        "sqlite_integrity": integ}
    res["all_ok"] = all(v["ok"] for k2, v in res.items() if k2.startswith("V"))
    print(json.dumps(res, ensure_ascii=False, indent=1))
    return 0 if res["all_ok"] else 1


if __name__ == "__main__":
    sys.exit(main())

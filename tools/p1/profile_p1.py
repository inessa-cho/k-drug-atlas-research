#!/usr/bin/env python3
"""P1 full profiling of K-Drug Atlas raw data (read-only). Runs on Marek, single process, stdlib only.

  python3 -I profile_p1.py --job-id <id> --out <work_dir>

* Reads only files listed in ~/kdrug-download/metadata/*_manifest.json (allow-list; tests excluded).
* Verifies each file's SHA-256 against its manifest before parsing (integrity gate).
* Writes results to <work_dir>/ (never into ~/kdrug-download). Job state/events/log via kda_state
  (~/.local/state/kda) so `kda jobs/progress/logs` on Parrot can follow it.
"""
from __future__ import annotations

import argparse, collections as C, glob, hashlib, html, json, math, os, re, resource, sys, time
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.expanduser("~/.local/lib/kda"))
import kda_state  # noqa: E402

SRC = os.path.expanduser("~/kdrug-download")
RE = {"int": re.compile(r"^-?\d+$"), "float": re.compile(r"^-?\d+\.\d+$"), "ymd8": re.compile(r"^(19|20)\d{2}(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])$"),
      "ymd_dash": re.compile(r"^\d{4}-\d{2}-\d{2}$"), "ymd_dash_time": re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$"),
      "ymdhms14": re.compile(r"^(19|20)\d{12}$"), "en_date": re.compile(r"^\d{4}[A-Z][a-z]+\d{1,2}(st|nd|rd|th)$"),
      "en_date_range": re.compile(r"^\d{4}-[A-Z][a-z]+-\d{1,2}(st|nd|rd|th)~"), "url": re.compile(r"^https?://", re.I),
      "markup": re.compile(r"<[A-Za-z/][^>]*>"), "bracket_code": re.compile(r"\[[A-Z]?\d+\]")}
NULLISH = {"null", "NULL", "None", "-", "N/A", "n/a", "없음"}
MCODE = re.compile(r"\[(M\d{6})\]")
DCODE = re.compile(r"\[(D\d{6})\]")
CHUNK_CHARS = 1000            # planning assumption for Stage 7 (article-bounded chunks)


def rss_mb() -> int:
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024


def sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


class FS:
    __slots__ = ("n", "null", "empty", "ws", "nullish", "trim", "cls", "lens", "vals", "nl", "comma", "bytes", "types", "cap")

    def __init__(s, cap=300_000):
        s.n = s.null = s.empty = s.ws = s.trim = s.nl = s.comma = s.bytes = 0
        s.nullish = C.Counter(); s.cls = C.Counter(); s.lens = []; s.vals = C.Counter(); s.types = C.Counter(); s.cap = cap

    def add(s, v):
        s.n += 1; s.types[type(v).__name__] += 1
        if v is None:
            s.null += 1; return
        if not isinstance(v, str):
            v = json.dumps(v, ensure_ascii=False)
        s.bytes += len(v.encode())
        if v == "":
            s.empty += 1; return
        t = v.strip()
        if not t:
            s.ws += 1; return
        if t in NULLISH:
            s.nullish[t] += 1
        if v != t:
            s.trim += 1
        s.lens.append(len(v))
        if len(s.vals) < s.cap or t[:200] in s.vals:
            s.vals[t[:200] if len(t) <= 200 else hashlib.md5(t.encode()).hexdigest()] += 1
        for k, r in RE.items():
            if (r.search(v) if k in ("markup", "bracket_code") else r.match(t)):
                s.cls[k] += 1
        if "\n" in v:
            s.nl += 1
        if "," in v:
            s.comma += 1

    def out(s):
        L = sorted(s.lens); q = lambda p: L[min(len(L) - 1, int(p * len(L)))] if L else None  # noqa: E731
        nn = s.n - s.null - s.empty - s.ws
        d = {"present": s.n, "json_null": s.null, "empty_str": s.empty, "ws_only": s.ws, "nullish_str": dict(s.nullish),
             "missing_rate": round((s.null + s.empty + s.ws + sum(s.nullish.values())) / s.n, 4) if s.n else None,
             "needs_trim": s.trim, "py_types": dict(s.types), "patterns": dict(s.cls), "has_newline": s.nl, "has_comma": s.comma,
             "len": {"min": L[0] if L else None, "p50": q(.5), "p90": q(.9), "p99": q(.99), "max": L[-1] if L else None},
             "distinct": len(s.vals), "distinct_capped": len(s.vals) >= s.cap, "unique_all_nonnull": nn > 0 and len(s.vals) == nn, "bytes": s.bytes}
        if len(s.vals) <= 25:
            d["values"] = dict(s.vals.most_common(25))
        else:
            d["top5"] = [(k[:60], c) for k, c in s.vals.most_common(5)]
        return d


def records(path: str):
    if path.endswith(".xml"):
        root = ET.fromstring(open(path, "rb").read())
        for it in root.findall("./body/items/item"):
            yield {e.tag: (e.text if e.text is not None else "") for e in it}
    else:
        d = json.load(open(path, encoding="utf-8"))
        for it in d["body"]["items"] or []:
            yield it["item"] if isinstance(it, dict) and list(it) == ["item"] else it
        del d


def doc_stats(xml_text: str) -> dict:
    """Parse an embedded <DOC> document. Returns structure + text + chunk estimate."""
    root = ET.fromstring(xml_text)
    arts, paras, tables, chars, chunks, html_tags = 0, 0, 0, 0, 0, C.Counter()
    for art in root.iter("ARTICLE"):
        arts += 1
        a_chars = len(art.get("title") or "")
        for p in art.iter("PARAGRAPH"):
            paras += 1
            raw = "".join(p.itertext())
            if "<" in raw or "&lt;" in raw:
                un = html.unescape(raw)
                for t in re.findall(r"<\s*([a-zA-Z]+)", un):
                    html_tags[t.lower()] += 1
                if re.search(r"<\s*table", un, re.I):
                    tables += 1
                raw = re.sub(r"<[^>]+>", " ", un)
            a_chars += len(raw.strip())
        chars += a_chars
        chunks += max(1, math.ceil(a_chars / CHUNK_CHARS)) if a_chars else 0
    if arts == 0:
        t = "".join(root.itertext()).strip(); chars = len(t); chunks = math.ceil(chars / CHUNK_CHARS) if chars else 0
    return {"articles": arts, "paragraphs": paras, "tables": tables, "chars": chars, "chunks": chunks, "html_tags": html_tags}


def dist(xs):
    xs = sorted(xs)
    if not xs:
        return None
    q = lambda p: xs[min(len(xs) - 1, int(p * len(xs)))]  # noqa: E731
    return {"n": len(xs), "sum": sum(xs), "mean": round(sum(xs) / len(xs), 1), "p50": q(.5), "p90": q(.9), "p99": q(.99), "max": xs[-1]}


COMBOS = {
    "ingredient_detail": [["ITEM_SEQ", "TAMT_SEQ", "MTRAL_SN"], ["ITEM_SEQ", "MTRAL_CODE"]],
    "easy_drug": [["itemSeq"], ["itemSeq", "updateDe"], ["itemSeq", "itemName"]],
    "dur_product": [["ITEM_SEQ"], ["ITEM_SEQ", "TYPE_CODE"]],
    "dur_age": [["ITEM_SEQ", "INGR_CODE"], ["ITEM_SEQ", "INGR_CODE", "PROHBT_CONTENT", "REMARK"]],
    "dur_dose": [["ITEM_SEQ", "INGR_CODE"], ["ITEM_SEQ", "INGR_CODE", "MIX_INGR", "PROHBT_CONTENT", "REMARK"]],
    "dur_duration": [["ITEM_SEQ", "INGR_CODE"], ["ITEM_SEQ", "INGR_CODE", "MIX_INGR", "REMARK"]],
    "dur_pregnancy": [["ITEM_SEQ", "INGR_CODE"], ["ITEM_SEQ", "INGR_CODE", "MIX_INGR", "PROHBT_CONTENT", "REMARK"]],
    "dur_elderly": [["ITEM_SEQ"], ["ITEM_SEQ", "INGR_CODE"]],
    "dur_duplication": [["DUR_SEQ", "ITEM_SEQ"], ["DUR_SEQ", "ITEM_SEQ", "INGR_CODE"]],
    "dur_extended_release": [["ITEM_SEQ"]],
    "dur_combination": [["ITEM_SEQ", "MIXTURE_ITEM_SEQ"], ["DUR_SEQ", "ITEM_SEQ", "MIXTURE_ITEM_SEQ"],
                        ["DUR_SEQ", "INGR_CODE", "MIXTURE_INGR_CODE", "ITEM_SEQ", "MIXTURE_ITEM_SEQ"]],
    "pill_identification": [["ITEM_SEQ"], ["ITEM_SEQ", "ITEM_IMAGE"]],
    "recall_drug_list": [["ITEM_SEQ", "RECALL_COMMAND_DATE"], ["ITEM_SEQ", "RECALL_COMMAND_DATE", "RTRVL_RESN", "STD_CD"]],
    "recall_drug_detail": [["ITEM_SEQ", "RECALL_COMMAND_DATE"], ["ITEM_SEQ", "RECALL_COMMAND_DATE", "MNFCTUR_NO", "RTRVL_RESN"]],
    "recall_etc_list": [["ITEM_SEQ", "RTRVL_CMMND_DT"], ["ITEM_SEQ", "RTRVL_CMMND_DT", "RTRVL_RESN"]],
    "recall_etc_detail": [["ITEM_SEQ", "RTRVL_CMMND_DT"], ["ITEM_SEQ", "RTRVL_CMMND_DT", "MNFCTUR_NO", "RM"]],
    "hira_drug_price": [["mdsCd"]], "hira_herbal_drug_price": [["mdsCd"]],
    "hira_ingredient_classification": [["gnlNmCd"], ["gnlNmCd", "gnlNm"], ["gnlNmCd", "gnlNm", "iqtyTxt", "unit"]],
    "hira_ingredient_classification_alpha": [["gnlNmCd"], ["gnlNmCd", "gnlNm"], ["gnlNmCd", "gnlNm", "iqtyTxt", "unit"]],
}
DOC_FIELDS = ("EE_DOC_DATA", "UD_DOC_DATA", "NB_DOC_DATA", "PN_DOC_DATA")
EASY_TEXT = ("efcyQesitm", "useMethodQesitm", "atpnWarnQesitm", "atpnQesitm", "intrcQesitm", "seQesitm", "depositMethodQesitm")


def jsonable(o):
    """Recursively make keys JSON-safe (tuples → 'a|b') and sets → sorted lists."""
    if isinstance(o, dict):
        return {("|".join(map(str, k)) if isinstance(k, tuple) else k if isinstance(k, (str, int, float, bool)) or k is None else str(k)): jsonable(v)
                for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [jsonable(x) for x in o]
    if isinstance(o, set):
        return sorted(jsonable(x) for x in o)
    return o


def norm(v):
    return None if v is None else str(v).strip()


def split_multi(v):
    return [x.strip() for x in re.split(r"[,;]", v) if x.strip()] if v else []


def main() -> int:
    ap = argparse.ArgumentParser(); ap.add_argument("--job-id", required=True); ap.add_argument("--out", required=True)
    ap.add_argument("--only", nargs="*", help="smoke test: restrict to these datasets")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    manifests = sorted(glob.glob(os.path.join(SRC, "metadata", "*_manifest.json")))
    plan = [json.load(open(p)) for p in manifests]
    if a.only:
        plan = [m for m in plan if m["dataset"] in a.only]
    total_files = sum(len(m["files"]) for m in plan)
    job = kda_state.Job(a.job_id, kind="p1-profile", run_id=a.job_id, heartbeat_s=60)
    log = open(job.log_path or os.devnull, "a", encoding="utf-8")
    say = lambda *x: (log.write(time.strftime("%H:%M:%S ") + " ".join(map(str, x)) + "\n"), log.flush())  # noqa: E731
    job.start(total=total_files, unit="files", summary=f"P1 profile {len(plan)} datasets / {total_files} files")
    say("start", len(plan), "datasets", total_files, "files")
    T0 = time.time(); done_files = 0
    res = {"schema": "kda-p1-profile/v1", "job_id": a.job_id, "host": os.uname().nodename, "python": sys.version.split()[0],
           "chunk_chars_assumption": CHUNK_CHARS, "datasets": {}, "links": {}, "docs": {}, "dur_combination": {}, "resources": {}}
    K = C.defaultdict(lambda: C.defaultdict(set))
    ATTR = C.defaultdict(dict)
    combo_rows = []  # (dur_seq, ingr, mix_ingr, item, mix_item)
    try:
        for m in plan:
            ds = m["dataset"]; t = time.time(); fs = C.defaultdict(FS); n = 0
            schemas = C.Counter(); keyws = set(); hashes = {}; dups = []
            combos = {tuple(c): C.Counter() for c in COMBOS.get(ds, [])}
            docs = {f: C.defaultdict(list) for f in DOC_FIELDS} if ds == "permit_detail" else None
            doc_fail = C.Counter(); doc_fail_ex = []; doc_html = C.Counter()
            easy = C.defaultdict(list) if ds == "easy_drug" else None
            max_page_mb = 0.0; bad_sha = 0
            job.progress(done_files, stage=ds)
            for fi, f in enumerate(m["files"]):
                p = os.path.join(SRC, f["path"])
                if sha256(p) != f["sha256"]:
                    bad_sha += 1; say("SHA MISMATCH", f["path"]); continue
                max_page_mb = max(max_page_mb, f["bytes"] / 1e6)
                for idx, r in enumerate(records(p)):
                    n += 1; schemas[tuple(sorted(r))] += 1
                    for k in r:
                        if k != k.strip():
                            keyws.add(repr(k))
                    h = hashlib.md5(json.dumps(r, sort_keys=True, ensure_ascii=False).encode()).digest()
                    if h in hashes:
                        if len(dups) < 200:
                            dups.append({"first": hashes[h], "dup": [f["path"].split("/")[-1], idx]})
                        else:
                            dups.append(None)
                    else:
                        hashes[h] = [f["path"].split("/")[-1], idx]
                    for k, v in r.items():
                        if docs is not None and k in DOC_FIELDS:
                            fs[k].add(None if v is None else ("<doc>" if v else v))   # keep missingness, not 800KB strings
                            fs[k].bytes += len(v.encode()) if v else 0
                        else:
                            fs[k].add(v)
                    for c in combos:
                        combos[c][tuple(norm(r.get(x)) for x in c)] += 1
                    g = lambda *names: next((norm(r.get(x)) for x in names if r.get(x) not in (None, "")), None)  # noqa: E731
                    iseq = g("ITEM_SEQ", "itemSeq")
                    if iseq:
                        K[ds]["ITEM_SEQ"].add(iseq)
                        ATTR[ds].setdefault(iseq, (g("ITEM_NAME", "itemName", "PRDUCT"), g("ENTP_NAME", "entpName", "ENTRPS"),
                                                   g("ITEM_PERMIT_DATE"), g("BIZRNO", "bizrno"), g("CANCEL_NAME")))
                    for kk in ("MIXTURE_ITEM_SEQ", "INGR_CODE", "MIXTURE_INGR_CODE", "MTRAL_CODE", "ATC_CODE", "gnlNmCd", "mdsCd",
                               "meftDivNo", "BIZRNO", "bizrno", "CLASS_CODE", "CLASS_NO", "DUR_SEQ"):
                        v = norm(r.get(kk))
                        if v:
                            K[ds]["BIZRNO" if kk == "bizrno" else kk.upper()].add(v)
                    for kk in ("EDI_CODE", "BAR_CODE", "STD_CD"):
                        if r.get(kk):
                            parts = split_multi(r[kk]); K[ds][kk].update(parts)
                            if kk == "EDI_CODE" and iseq:
                                K[ds]["EDI_PAIR"].update((iseq, x) for x in parts)
                    for kk in ("MAIN_INGR", "MAIN_ITEM_INGR", "MIXTURE_MAIN_INGR", "MIX_INGR"):
                        if isinstance(r.get(kk), str):
                            K[ds]["MCODE_MAIN"].update(MCODE.findall(r[kk])); K[ds]["DCODE_TEXT"].update(DCODE.findall(r[kk]))
                    if ds.startswith("dur_") and r.get("INGR_CODE") and r.get("MAIN_INGR") and (r.get("MIX") or r.get("MIX_TYPE")) == "단일":
                        for mc in set(MCODE.findall(r["MAIN_INGR"])):
                            K["_bridge"]["D_M"].add((r["INGR_CODE"].strip(), mc))
                    if ds == "dur_combination":
                        combo_rows.append((norm(r.get("DUR_SEQ")), norm(r.get("INGR_CODE")), norm(r.get("MIXTURE_INGR_CODE")),
                                           iseq, norm(r.get("MIXTURE_ITEM_SEQ")), norm(r.get("MIXTURE_DUR_SEQ")),
                                           hashlib.md5((r.get("PROHBT_CONTENT") or "").strip().encode()).hexdigest()[:12],
                                           (r.get("REMARK") or "").strip()[:80], norm(r.get("NOTIFICATION_DATE")),
                                           norm(r.get("MIX")), norm(r.get("MIXTURE_MIX"))))
                    if docs is not None:
                        for kk in DOC_FIELDS:
                            v = r.get(kk)
                            if not v or not v.strip():
                                continue
                            try:
                                st = doc_stats(v)
                            except ET.ParseError as e:
                                doc_fail[kk] += 1
                                if len(doc_fail_ex) < 20:
                                    doc_fail_ex.append({"field": kk, "ITEM_SEQ": iseq, "error": str(e)[:80], "len": len(v)})
                                continue
                            D = docs[kk]
                            for x in ("articles", "paragraphs", "tables", "chars", "chunks"):
                                D[x].append(st[x])
                            doc_html.update(st["html_tags"])
                    if easy is not None:
                        for kk in EASY_TEXT:
                            v = r.get(kk)
                            if v and v.strip():
                                easy[kk].append(len(v.strip()))
                done_files += 1
                if fi % 10 == 0:
                    job.progress(done_files, stage=ds, rss_mb=rss_mb())
            el = round(time.time() - t, 1)
            dres = {"files": len(m["files"]), "records_parsed": n, "manifest_records": m["downloaded_records"], "sha_mismatch": bad_sha,
                    "max_page_mb": round(max_page_mb, 1), "schema_variants": len(schemas), "keys_with_whitespace": sorted(keyws),
                    "exact_duplicate_records": len(dups), "duplicate_rate": round(len(dups) / n, 5) if n else None,
                    "duplicate_examples": [d for d in dups if d][:20],
                    "fields": {k: v.out() for k, v in fs.items()},
                    "pk_single_candidates": [k for k, v in fs.items() if v.out()["unique_all_nonnull"] and v.null + v.empty == 0],
                    "combo_uniqueness": {"+".join(c): {"distinct": len(cnt), "rows": n, "dup_keys": sum(1 for x in cnt.values() if x > 1),
                                                       "max_mult": max(cnt.values()) if cnt else 0} for c, cnt in combos.items()},
                    "elapsed_s": el, "peak_rss_mb_so_far": rss_mb()}
            if len(schemas) > 1:
                allk = set().union(*schemas); dres["fields_not_always_present"] = {k: fs[k].n for k in allk if fs[k].n < n}
            res["datasets"][ds] = dres
            res["resources"][ds] = {"elapsed_s": el, "peak_rss_mb_so_far": rss_mb(), "records": n, "bytes": m["total_bytes"],
                                    "mb_per_s": round(m["total_bytes"] / 1e6 / el, 1) if el else None}
            if docs is not None:
                res["docs"]["permit_detail"] = {f: {"present": len(D["chars"]), "parse_fail": doc_fail[f],
                                                    **{x: dist(D[x]) for x in ("articles", "paragraphs", "tables", "chars", "chunks")}}
                                                for f, D in docs.items()}
                res["docs"]["permit_detail_parse_fail_examples"] = doc_fail_ex
                res["docs"]["permit_detail_html_tags_in_paragraphs"] = dict(doc_html.most_common(30))
            if easy is not None:
                res["docs"]["easy_drug"] = {k: dict(dist(v) or {}, chunks=sum(max(1, math.ceil(x / CHUNK_CHARS)) for x in v)) for k, v in easy.items()}
            say(ds, "records", n, "elapsed", el, "rss", rss_mb()); del hashes, fs, combos
        # ---- dur_combination relational structure
        rows = combo_rows
        pairs = C.Counter((r[3], r[4]) for r in rows)
        unordered = C.Counter(tuple(sorted((r[3], r[4]))) for r in rows)
        rule_rows = C.Counter(r[0] for r in rows)
        rule_ingr = C.defaultdict(set)
        for r in rows:
            rule_ingr[r[0]].add((r[1], r[2]))
        ingr_pairs = {(r[1], r[2]) for r in rows}
        pset = set(pairs)
        res["dur_combination"] = {
            "rows": len(rows), "distinct_rules_DUR_SEQ": len(rule_rows), "distinct_ingr_pairs": len(ingr_pairs),
            "distinct_ordered_item_pairs": len(pairs), "distinct_unordered_item_pairs": len(unordered),
            "duplicate_ordered_pairs": sum(1 for v in pairs.values() if v > 1),
            "ordered_pairs_with_reverse_present": sum(1 for (x, y) in pset if (y, x) in pset),
            "self_pairs": sum(1 for (x, y) in pset if x == y),
            "ingr_pairs_with_reverse_present": sum(1 for (x, y) in ingr_pairs if (y, x) in ingr_pairs),
            "rows_per_rule": dist(list(rule_rows.values())),
            "ingr_pairs_per_rule": dist([len(v) for v in rule_ingr.values()]),
            "left_items": len({r[3] for r in rows}), "right_items": len({r[4] for r in rows}),
            "normalized_estimate_bytes": len(pairs) * 32 + len(rule_rows) * 400,
        }
        # ---- rule-level vs product-pair-level symmetry (records are NOT deduplicated; this is analysis only)
        rule = {}                                   # DUR_SEQ -> (ingr, mix_ingr, content_hash set, remark set, notif set)
        rule_pairs = C.defaultdict(set)             # DUR_SEQ -> {(item, mix_item)}
        for r in rows:
            R = rule.setdefault(r[0], {"ingr": set(), "content": set(), "remark": set(), "notif": set(), "mix": set()})
            R["ingr"].add((r[1], r[2])); R["content"].add(r[6]); R["remark"].add(r[7]); R["notif"].add(r[8]); R["mix"].add((r[9], r[10]))
            rule_pairs[r[0]].add((r[3], r[4]))
        by_ingr = C.defaultdict(set)
        for seq, R in rule.items():
            for ip in R["ingr"]:
                by_ingr[ip].add(seq)
        mirror = {"rules": len(rule), "with_reverse_ingr_rule": 0, "reverse_is_same_DUR_SEQ": 0, "reverse_same_content": 0,
                  "reverse_same_notification_date": 0, "reverse_exact_mirror_product_pairs": 0, "reverse_partial_mirror": 0,
                  "rules_without_reverse": [], "multi_content_within_rule": sum(1 for R in rule.values() if len(R["content"]) > 1)}
        for seq, R in rule.items():
            a_, b_ = sorted(R["ingr"])[0]          # observed: exactly one ingredient pair per rule
            if len(R["ingr"]) > 1:
                mirror.setdefault("rules_with_multiple_ingr_pairs", []).append(seq)
            rev = by_ingr.get((b_, a_), set())
            if not rev:
                mirror["rules_without_reverse"].append(seq); continue
            mirror["with_reverse_ingr_rule"] += 1
            if seq in rev:
                mirror["reverse_is_same_DUR_SEQ"] += 1
            rp = set().union(*(rule_pairs[x] for x in rev))
            mine = {(y, x) for x, y in rule_pairs[seq]}
            if mine == rp:
                mirror["reverse_exact_mirror_product_pairs"] += 1
            elif mine & rp:
                mirror["reverse_partial_mirror"] += 1
            if any(rule[x]["content"] == R["content"] for x in rev):
                mirror["reverse_same_content"] += 1
            if any(rule[x]["notif"] == R["notif"] for x in rev):
                mirror["reverse_same_notification_date"] += 1
        mirror["rules_without_reverse"] = mirror["rules_without_reverse"][:20]
        res["dur_combination"]["rule_level"] = mirror
        res["dur_combination"]["MIXTURE_DUR_SEQ_equals_DUR_SEQ"] = sum(1 for r in rows if r[5] == r[0])
        # unordered product pair -> rule set (direction-collapsed)
        up_rules = C.defaultdict(set); up_content = C.defaultdict(set)
        for r in rows:
            k = tuple(sorted((r[3], r[4])))
            ip = tuple(sorted((r[1], r[2])))
            up_rules[k].add(ip); up_content[k].add(r[6])
        res["dur_combination"]["unordered_pair_level"] = {
            "pairs": len(up_rules),
            "pairs_with_1_ingr_rule": sum(1 for v in up_rules.values() if len(v) == 1),
            "pairs_with_multiple_ingr_rules": sum(1 for v in up_rules.values() if len(v) > 1),
            "max_ingr_rules_per_pair": max((len(v) for v in up_rules.values()), default=0),
            "pairs_with_multiple_distinct_contents": sum(1 for v in up_content.values() if len(v) > 1),
            "max_distinct_contents_per_pair": max((len(v) for v in up_content.values()), default=0),
            "rows_per_unordered_pair": dist(list(C.Counter(tuple(sorted((r[3], r[4]))) for r in rows).values())),
        }
        # complex (복합) products: multiple ingredients can each trigger a rule for the same product pair
        res["dur_combination"]["mix_flags"] = {f"{a_}|{b_}": c for (a_, b_), c in C.Counter((r[9], r[10]) for r in rows).items()}
        del rows, combo_rows, pairs, unordered, pset, rule, rule_pairs, up_rules, up_content
        job.progress(done_files, stage="links")
        # ---- links
        def cov(src, ref):
            s, r = set(src), set(ref)
            return {"n_src": len(s), "n_ref": len(r), "matched": len(s & r), "rate": round(len(s & r) / len(s), 4) if s else None,
                    "unmatched_examples": sorted(s - r)[:5]}
        PL = K["permit_list"]["ITEM_SEQ"]; PD = K["permit_detail"]["ITEM_SEQ"]
        MASTER = set().union(*(K[d]["ITEM_SEQ"] for d in K if not d.startswith("_")))
        L = res["links"]
        L["item_master_union_size"] = len(MASTER)
        L["ITEM_SEQ_vs_permit_list"] = {d: cov(K[d]["ITEM_SEQ"], PL) for d in K if K[d]["ITEM_SEQ"] and d != "permit_list"}
        L["permit_list_vs_permit_detail"] = {"list_in_detail": cov(PL, PD), "detail_in_list": cov(PD, PL)}
        L["MIXTURE_ITEM_SEQ_vs_permit_list"] = cov(K["dur_combination"]["MIXTURE_ITEM_SEQ"], PL)
        hp = K["hira_drug_price"]["MDSCD"]
        for d in ("permit_list", "permit_detail", "dur_product", "pill_identification"):
            L[f"{d}.EDI_CODE_vs_hira_mdsCd"] = cov(K[d]["EDI_CODE"], hp)
        L["hira_mdsCd_vs_permit_EDI(list∪detail)"] = cov(hp, K["permit_list"]["EDI_CODE"] | K["permit_detail"]["EDI_CODE"])
        L["permit_list_vs_detail_EDI_sets_equal"] = K["permit_list"]["EDI_CODE"] == K["permit_detail"]["EDI_CODE"]
        num = K["hira_ingredient_classification"]["GNLNMCD"]; alpha = K["hira_ingredient_classification_alpha"]["GNLNMCD"]
        price_g = K["hira_drug_price"]["GNLNMCD"]
        L["hira_price.gnlNmCd_vs_classification_numeric_only"] = cov(price_g, num)
        L["hira_price.gnlNmCd_vs_classification_numeric+alpha"] = cov(price_g, num | alpha)
        L["classification_numeric∩alpha_codes"] = len(num & alpha)
        L["alpha_codes_shape"] = dict(C.Counter(re.sub(r"\d", "9", re.sub(r"[A-Z]", "A", c)) for c in alpha).most_common(5))
        L["price_meftDivNo_vs_classification_numeric+alpha"] = cov(K["hira_drug_price"]["MEFTDIVNO"],
                                                                   K["hira_ingredient_classification"]["MEFTDIVNO"] | K["hira_ingredient_classification_alpha"]["MEFTDIVNO"])
        M = K["ingredient_detail"]["MTRAL_CODE"]
        L["MCODE_main_vs_MTRAL_CODE"] = {d: cov(K[d]["MCODE_MAIN"], M) for d in K if K[d]["MCODE_MAIN"]}
        L["DUR_D_to_M_bridge"] = {"pairs": len(K["_bridge"]["D_M"]), "D_codes": len({x for x, _ in K["_bridge"]["D_M"]}),
                                  "M_codes": len({y for _, y in K["_bridge"]["D_M"]}),
                                  "D_per_M_max": max(C.Counter(y for _, y in K["_bridge"]["D_M"]).values() or [0]),
                                  "M_per_D_max": max(C.Counter(x for x, _ in K["_bridge"]["D_M"]).values() or [0])}
        dcodes = set().union(*(K[d]["INGR_CODE"] for d in K if d.startswith("dur_")))
        L["DUR_INGR_CODE_vs_MTRAL_CODE_overlap"] = len(dcodes & M)
        L["permit_detail.ATC_CODE"] = {"distinct": len(K["permit_detail"]["ATC_CODE"]),
                                       "by_length": dict(C.Counter(len(x) for x in K["permit_detail"]["ATC_CODE"]))}
        cc5 = {c for d in K for c in K[d]["CLASS_CODE"] if len(c) == 5}
        L["MFDS_CLASS_CODE[1:4]_vs_hira_meftDivNo"] = cov({c[1:4] for c in cc5}, K["hira_drug_price"]["MEFTDIVNO"] | K["hira_ingredient_classification"]["MEFTDIVNO"] | K["hira_ingredient_classification_alpha"]["MEFTDIVNO"])
        L["BIZRNO_vs_permit_list"] = {d: cov(K[d]["BIZRNO"], K["permit_list"]["BIZRNO"]) for d in K if K[d]["BIZRNO"] and d != "permit_list"}
        STD = set().union(*(K[d]["BAR_CODE"] | K[d]["STD_CD"] for d in ("permit_detail", "dur_product", "pill_identification")))
        L["recall_STD_CD_vs_product_barcodes"] = {d: cov(K[d]["STD_CD"], STD) for d in ("recall_drug_list", "recall_drug_detail")}
        ep = K["permit_detail"]["EDI_PAIR"] | K["permit_list"]["EDI_PAIR"]
        i2e = C.Counter(x for x, _ in ep); e2i = C.Counter(y for _, y in ep)
        L["ITEM_SEQ_to_EDI_cardinality"] = {"items_with_edi": len(i2e), "edi_per_item": dict(C.Counter(min(v, 10) for v in i2e.values())),
                                            "edi_shared_by_multiple_items": sum(1 for v in e2i.values() if v > 1)}
        base = ATTR["permit_list"]; cons = {}
        for d, rows_ in ATTR.items():
            if d == "permit_list":
                continue
            c = C.Counter()
            for k, (nm, en, pd, bz, cn) in rows_.items():
                if k not in base:
                    continue
                bn, be, bp, bb, bc = base[k]; c["compared"] += 1
                if nm and bn:
                    c["name_equal" if nm == bn else "name_diff"] += 1
                    if nm != bn and re.sub(r"\s", "", nm) == re.sub(r"\s", "", bn):
                        c["name_equal_after_ws"] += 1
                if pd and bp:
                    c["permit_date_equal" if pd == bp else "permit_date_diff"] += 1
                if bz and bb:
                    c["bizrno_equal" if bz == bb else "bizrno_diff"] += 1
                if cn and bc:
                    c["cancel_equal" if cn == bc else "cancel_diff"] += 1
            cons[d] = dict(c)
        L["attribute_consistency_vs_permit_list"] = cons
        # ---- normalization requirements (aggregate pattern table)
        normreq = {}
        for d, dr in res["datasets"].items():
            for k, f in dr["fields"].items():
                pats = {p: c for p, c in f["patterns"].items() if p in ("ymd8", "ymd_dash", "ymd_dash_time", "ymdhms14", "en_date", "en_date_range")}
                if pats or f["needs_trim"] or f["nullish_str"] or k != k.strip():
                    normreq[f"{d}.{k}"] = {"date_formats": pats, "needs_trim": f["needs_trim"], "nullish": f["nullish_str"],
                                           "missing_rate": f["missing_rate"], "key_has_ws": k != k.strip()}
        res["normalization_requirements"] = normreq
        tot = {"records": sum(d["records_parsed"] for d in res["datasets"].values()),
               "files": sum(d["files"] for d in res["datasets"].values()),
               "sha_mismatch": sum(d["sha_mismatch"] for d in res["datasets"].values())}
        pd_docs = res["docs"].get("permit_detail", {})
        tot["chunk_estimate"] = {"permit_detail": {f: (v.get("chunks") or {}).get("sum") for f, v in pd_docs.items() if isinstance(v, dict)},
                                 "easy_drug": {k: v.get("chunks") for k, v in res["docs"].get("easy_drug", {}).items()}}
        tot["text_chars"] = {"permit_detail": {f: (v.get("chars") or {}).get("sum") for f, v in pd_docs.items() if isinstance(v, dict)}}
        res["totals"] = tot
        res["elapsed_s"] = round(time.time() - T0, 1); res["peak_rss_mb"] = rss_mb()
        ru = resource.getrusage(resource.RUSAGE_SELF)
        res["cpu"] = {"user_s": round(ru.ru_utime, 1), "sys_s": round(ru.ru_stime, 1),
                      "utilization_of_one_core": round((ru.ru_utime + ru.ru_stime) / res["elapsed_s"], 3) if res["elapsed_s"] else None,
                      "node_cores": os.cpu_count(), "voluntary_ctx_switches": ru.ru_nvcsw, "involuntary_ctx_switches": ru.ru_nivcsw,
                      "major_page_faults": ru.ru_majflt}
        with open(os.path.join(a.out, "p1_profile.json"), "w", encoding="utf-8") as fo:
            json.dump(jsonable(res), fo, ensure_ascii=False, default=str)
        say("done elapsed", res["elapsed_s"], "peak rss", res["peak_rss_mb"])
        job.finish(result={"records": tot["records"], "files": tot["files"], "sha_mismatch": tot["sha_mismatch"],
                           "elapsed_s": res["elapsed_s"], "peak_rss_mb": res["peak_rss_mb"], "cpu_user_s": res["cpu"]["user_s"]},
                   summary=f"P1 profile done: {tot['records']} records, {res['elapsed_s']}s, peak {res['peak_rss_mb']}MB")
        return 0
    except BaseException as e:
        say("FAILED", type(e).__name__)
        job.fail(type(e).__name__, code="interrupted" if isinstance(e, KeyboardInterrupt) else "exception")
        raise


if __name__ == "__main__":
    sys.exit(main())

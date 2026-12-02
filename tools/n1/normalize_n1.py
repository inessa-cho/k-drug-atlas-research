#!/usr/bin/env python3
r"""N-1 field-level normalization of K-Drug Atlas raw data (schema kda-norm/v1). Stdlib only.

  python3 -I normalize_n1.py --snapshot <logical_snapshot.json> --out <dir> --job-id <id> [--only ds ...] [--max-files N]

Input  : files listed in ~/kdrug-download/metadata/<dataset>_manifest.json for every component of the
         logical snapshot (raw-snapshot-02 + alpha supplement). Each file's SHA-256 is checked against the
         manifest before use; a mismatch aborts (integrity gate).
Output : <out>/<dataset>/part-<NNNNN>.jsonl.gz   one part per raw file, records in source order
         <out>/reports/*.json(l)                  report, failures, conflicts, HIRA code report, DUR rule symmetry
         <out>/OUTPUT_MANIFEST.sha256              sha256 of every output file
Rules  : 1 raw record -> exactly 1 normalized record. Nothing is dropped, merged or deduplicated.
         Every field keeps its exact raw value next to the normalized value; reconstruction of the raw record
         from the output is verified for every record (lossless check).
Determinism: manifest order, sort_keys JSON, gzip mtime=0, no clocks/randomness in outputs.

norm-v1.1 (2026-11-27) changes vs norm-v1.0 — nothing else differs (verified record by record, diff_norm.py):
  C1 REEXAM_DATE: a comma-separated list whose every element is a complete, valid "start~end" range becomes
     value=[{start,end}, …] (source order, duplicates kept, nothing chosen), format "range_list:…", items, n_items,
     distinct_items. Any element that does not parse cleanly (or start > end) keeps the whole field parse_error.
     Single ranges are produced exactly as in v1.0.
  C2 ENTP_NO / ENTRPS_PRMISN_NO: format rule \d{1,4} (real values have 1–4 digits); value unchanged.
  C3 mdsCd / chgBfMdsCd / chgAfMdsCd: named variants \d{8}[A-Z] (hira_product9_suffix) and [AB]\d{7} (hira_herbal8)
     are recognised as formats (status ok); value unchanged. Other values stay format_unexpected.
     (first attempt used A\d{7} only and missed 56 B-prefixed herbal codes; stopped before sealing, rerun as -03)
  C4 ATC_CODE that fails the ATC rule only because of a letter O in a digit position gets
     suspected_typo="letter_O_for_digit_0"; value NOT corrected, status stays format_unexpected (RO5F).
  C5 normalizer_version norm-v1.1.
"""
from __future__ import annotations

import argparse, collections as C, gzip, hashlib, html, json, os, re, resource, sys, time, unicodedata
import xml.etree.ElementTree as ET
from datetime import date
from html.parser import HTMLParser

sys.path.insert(0, os.path.expanduser("~/.local/lib/kda"))
import kda_state  # noqa: E402

NORMALIZER_VERSION = "norm-v1.1"
SRC = os.path.expanduser("~/kdrug-download")

# ------------------------------------------------------------------ field policy registry
DATE_FIELDS = {"ITEM_PERMIT_DATE", "MIXTURE_ITEM_PERMIT_DATE", "CHANGE_DATE", "MIXTURE_CHANGE_DATE", "NOTIFICATION_DATE",
               "CANCEL_DATE", "DATA_PROTECT_START_DATE", "DATA_PROTECT_END_DATE", "openDe", "updateDe", "IMG_REGIST_TS",
               "RECALL_COMMAND_DATE", "RTRVL_CMMND_DT", "MNFCTUR_DT", "OPEN_END_DATE", "adtStaDd", "sellEptDd"}
DATE_RANGE_FIELDS = {"REEXAM_DATE"}
CODE_FORMATS = {  # field -> (regex, label). Value is never converted; mismatch => status format_unexpected
    "ITEM_SEQ": (r"\d{9}", "item_seq9"), "itemSeq": (r"\d{9}", "item_seq9"), "MIXTURE_ITEM_SEQ": (r"\d{9}", "item_seq9"),
    "PRDLST_STDR_CODE": (r"\d{9}", "item_seq9"), "BIZRNO": (r"\d{10}", "bizrno10"), "bizrno": (r"\d{10}", "bizrno10"),
    "INGR_CODE": (r"D\d{6}", "dur_ingr"), "MIXTURE_INGR_CODE": (r"D\d{6}", "dur_ingr"), "MTRAL_CODE": (r"M\d{6}", "mfds_material"),
    "ATC_CODE": (r"[A-Z](\d{2}([A-Z]([A-Z](\d{2})?)?)?)?", "atc"), "CLASS_CODE": (r"\d{5}", "mfds_class5"),
    "MIXTURE_CLASS_CODE": (r"\d{5}", "mfds_class5"), "FORM_CODE": (r"\d{6}", "form6"), "MIXTURE_FORM_CODE": (r"\d{6}", "form6"),
    "ETC_OTC_CODE": (r"\d{2}|전문의약품|일반의약품", "etc_otc"), "DUR_SEQ": (r"\d+", "int"), "MIXTURE_DUR_SEQ": (r"\d+", "int"),
    "mdsCd": (r"[0-9A-Z]\d{8}", "hira_product9"), "chgBfMdsCd": (r"[0-9A-Z]\d{8}", "hira_product9"),
    "chgAfMdsCd": (r"[0-9A-Z]\d{8}", "hira_product9"), "meftDivNo": (r"\d{3}", "hira_class3"),
    "ENTP_SEQ": (r"\d{8,10}", "entp_seq"), "ENTP_NO": (r"\d{1,4}", "entp_no"), "ENTRPS_PRMISN_NO": (r"\d{1,4}", "entp_no"),
    "PRDUCT_PRMISN_NO": (r"\d+", "int"), "MTRAL_SN": (r"\d+", "int"), "TAMT_SEQ": (r"\d+", "int"),
    "MARK_CODE_FRONT": (r"r\d{4}", "mark"), "MARK_CODE_BACK": (r"r\d{4}", "mark"),
}
CODE_VARIANTS = {  # v1.1 C3: additional named formats seen in HIRA data (value never changed)
    f: [(r"\d{8}[A-Z]", "hira_product9_suffix"), (r"[AB]\d{7}", "hira_herbal8")] for f in ("mdsCd", "chgBfMdsCd", "chgAfMdsCd")
}
GNL_CLASSES = [("current_9", r"\d{6}[A-Z]{3}"), ("current_9_alpha5", r"\d{4}[A-Z]\d[A-Z]{3}"),
               ("letter_first_9", r"[A-Z]\d{5}[A-Z]{3}"), ("legacy_8", r"[A-Z]\d{7}"), ("numeric_7", r"\d{7}")]
MULTI = {  # field -> kind
    "EDI_CODE": "comma", "BAR_CODE": "comma", "STD_CD": "comma", "MNFCTUR_NO": "comma", "TYPE_CODE": "comma",
    "MAIN_INGR": "coded_list", "MIXTURE_MAIN_INGR": "coded_list", "MAIN_ITEM_INGR": "coded_list", "INGR_NAME": "coded_list",
    "MIX_INGR": "coded_list",
}
BRACKET_LABEL = {"PRDUCT_TYPE", "CLASS_NO"}       # "[03310]혈액대용제" -> {code,label}; pill CLASS_NO is plain 5 digits
NUMERIC = {"QNT", "LENG_LONG", "LENG_SHORT", "THICK", "mxCprc", "nomNm", "perCuprc", "lprcEssAddcCuprc"}
DASH_IS_VALUE = {"LINE_FRONT", "LINE_BACK"}       # "-" means "no score line", not missing
NULLISH = {"-", "N/A", "n/a", "NULL", "null", "None"}
NAME_KEY_FIELDS = {"ITEM_NAME", "itemName", "PRDUCT", "MIXTURE_ITEM_NAME", "ENTP_NAME", "entpName", "ENTRPS",
                   "MIXTURE_ENTP_NAME", "itmNm", "mnfEntpNm", "gnlNm", "INGR_KOR_NAME", "MTRAL_NM"}
DOC_FIELDS = {"EE_DOC_DATA", "UD_DOC_DATA", "NB_DOC_DATA", "PN_DOC_DATA"}
NATURAL_KEYS = {
    "permit_list": ["ITEM_SEQ"], "permit_detail": ["ITEM_SEQ"], "ingredient_detail": ["ITEM_SEQ", "TAMT_SEQ", "MTRAL_SN"],
    "easy_drug": ["itemSeq"], "dur_product": ["ITEM_SEQ"], "dur_elderly": ["ITEM_SEQ"], "dur_extended_release": ["ITEM_SEQ"],
    "dur_age": ["ITEM_SEQ", "INGR_CODE", "MIX_INGR", "PROHBT_CONTENT", "REMARK"],
    "dur_dose": ["ITEM_SEQ", "INGR_CODE", "MIX_INGR", "PROHBT_CONTENT", "REMARK"],
    "dur_duration": ["ITEM_SEQ", "INGR_CODE", "MIX_INGR", "PROHBT_CONTENT", "REMARK"],
    "dur_pregnancy": ["ITEM_SEQ", "INGR_CODE", "MIX_INGR", "PROHBT_CONTENT", "REMARK"],
    "dur_duplication": ["DUR_SEQ", "ITEM_SEQ", "INGR_CODE"], "dur_combination": ["DUR_SEQ", "ITEM_SEQ", "MIXTURE_ITEM_SEQ"],
    "pill_identification": ["ITEM_SEQ", "ITEM_IMAGE"],
    "recall_drug_list": ["ITEM_SEQ", "RECALL_COMMAND_DATE", "RTRVL_RESN", "STD_CD"],
    "recall_drug_detail": ["ITEM_SEQ", "RECALL_COMMAND_DATE", "MNFCTUR_NO", "RTRVL_RESN"],
    "recall_etc_list": ["ITEM_SEQ", "RTRVL_CMMND_DT", "RTRVL_RESN"], "recall_etc_detail": ["ITEM_SEQ", "RTRVL_CMMND_DT", "MNFCTUR_NO", "RM"],
    "hira_drug_price": ["mdsCd"], "hira_herbal_drug_price": ["mdsCd"],
    "hira_ingredient_classification": ["gnlNmCd", "gnlNm", "iqtyTxt", "unit"],
    "hira_ingredient_classification_alpha": ["gnlNmCd", "gnlNm", "iqtyTxt", "unit"],
}
LOGICAL = {"hira_ingredient_classification_alpha": "hira_ingredient_classification"}
MONTHS = {m: i for i, m in enumerate(["January", "February", "March", "April", "May", "June", "July", "August",
                                      "September", "October", "November", "December"], 1)}
RE_EN = re.compile(r"^(\d{4})-?([A-Z][a-z]+)-?(\d{1,2})(?:st|nd|rd|th)$")
RE_CODED = re.compile(r"\[([A-Z]?\d+)\]")


# ------------------------------------------------------------------ helpers
def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def canon(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def clean_text(s: str) -> str:
    s = unicodedata.normalize("NFC", s).replace("\r\n", "\n").replace("\r", "\n")
    return s.strip()


def name_key(s: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", s))


def mk_date(y, m, d):
    try:
        return date(int(y), int(m), int(d)).isoformat(), None
    except ValueError:
        return None, "invalid_calendar_date"


def parse_date(t: str):
    """Returns (iso | None, fmt, error)."""
    if re.fullmatch(r"\d{8}", t):
        iso, err = mk_date(t[:4], t[4:6], t[6:]); return iso, "YYYYMMDD", err
    if re.fullmatch(r"\d{14}", t):
        iso, err = mk_date(t[:4], t[4:6], t[6:8])
        return iso, "YYYYMMDDhhmmss", err
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", t):
        iso, err = mk_date(t[:4], t[5:7], t[8:10]); return iso, "YYYY-MM-DD", err
    if re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", t):
        iso, err = mk_date(t[:4], t[5:7], t[8:10]); return iso, "YYYY-MM-DD hh:mm:ss", err
    m = RE_EN.match(t)
    if m and m.group(2) in MONTHS:
        iso, err = mk_date(m.group(1), MONTHS[m.group(2)], m.group(3)); return iso, "YYYYMonthDth", err
    return None, "unknown", "unrecognized_date_format"


def gnl_class(code: str) -> str:
    for name, rx in GNL_CLASSES:
        if re.fullmatch(rx, code):
            return name
    return "other"


HTML_TAGS = ("p|br|table|thead|tbody|tfoot|tr|td|th|caption|colgroup|col|sub|sup|img|span|div|u|b|i|em|strong|font|hr|"
             "ul|ol|li|a|center|small|big|strike|s|pre|blockquote|h[1-6]")
RE_REAL_TAG = re.compile(r"<\s*/?\s*(?:" + HTML_TAGS + r")(?=[\s>/])", re.I)
RE_LT_NOT_TAG = re.compile(r"<(?!\s*/?\s*(?:" + HTML_TAGS + r")(?=[\s>/]))", re.I)


def escape_literal_lt(src: str) -> str:
    """'<' that does not start a known HTML tag is literal text (e.g. '140mg/dl<FPG <250mg/dl')."""
    return RE_LT_NOT_TAG.sub("&lt;", src)


class ParaHTML(HTMLParser):
    """Paragraph HTML -> plain text (tables flattened as 'a | b' rows) + table cells + inline markers."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.tables, self._tab, self._row, self._cell = [], [], None, None, None
        self.tags = C.Counter()

    def handle_starttag(self, tag, attrs):
        self.tags[tag] += 1
        if tag == "table":
            self._tab = []
        elif tag == "tr" and self._tab is not None:
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell = []
        elif tag == "br":
            self._emit("\n")
        elif tag == "img":
            self._emit("[image]")
        elif tag in ("sub", "sup"):
            self._emit("_" if tag == "sub" else "^")

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._cell is not None and self._row is not None:
            self._row.append(re.sub(r"\s+", " ", "".join(self._cell)).strip()); self._cell = None
        elif tag == "tr" and self._row is not None and self._tab is not None:
            self._tab.append(self._row); self._row = None
        elif tag == "table" and self._tab is not None:
            self.tables.append(self._tab)
            self.out.append("\n" + "\n".join(" | ".join(r) for r in self._tab) + "\n"); self._tab = None
        elif tag in ("p", "div", "li"):
            self._emit("\n")

    def _emit(self, s):
        (self._cell if self._cell is not None else self.out if self._tab is None else []).append(s)

    def handle_data(self, data):
        self._emit(data)


def para_to_struct(p: ET.Element) -> dict:
    raw = "".join(p.itertext())
    d = {"attrs": dict(sorted(p.attrib.items())), "raw_text": raw}
    if "<" in raw or "&" in raw:
        src = html.unescape(raw)
        if RE_REAL_TAG.search(src):
            h = ParaHTML(); h.feed(escape_literal_lt(src)); h.close()
            d["html"] = True; d["text"] = clean_text(re.sub(r"[ \t]+\n", "\n", "".join(h.out)))
            if h.tables:
                d["tables"] = h.tables
            d["html_tags"] = dict(sorted(h.tags.items()))
            return d
        d["text"] = clean_text(src)
        return d
    d["text"] = clean_text(raw)
    return d


def doc_to_struct(xml_text: str) -> dict:
    root = ET.fromstring(xml_text)
    doc = {"title": root.get("title"), "type": root.get("type"), "sections": []}
    for sec in root.findall("SECTION"):
        s = {"title": sec.get("title"), "articles": []}
        for art in sec.findall("ARTICLE"):
            a = {"title": art.get("title"), "paragraphs": [para_to_struct(p) for p in art.findall("PARAGRAPH")]}
            s["articles"].append(a)
        loose = [para_to_struct(p) for p in sec.findall("PARAGRAPH")]
        if loose:
            s["paragraphs"] = loose
        doc["sections"].append(s)
    loose = []                                   # text that sits directly in DOC/SECTION/ARTICLE (outside PARAGRAPH)
    for e in root.iter():
        if e.tag in ("DOC", "SECTION", "ARTICLE"):
            for t_ in [e.text] + [c.tail for c in e]:
                if t_ and t_.strip():
                    loose.append({"in": e.tag, "text": clean_text(t_)})
    if loose:
        doc["loose_text"] = loose
    known = {"DOC", "SECTION", "ARTICLE", "PARAGRAPH"}
    other = sorted({e.tag for e in root.iter() if e.tag not in known})
    if other:
        doc["other_tags"] = other
    return doc


def letters(s: str) -> int:
    return len(re.findall(r"[^\W_]", s))      # letters/digits incl. Hangul; underscores excluded


def doc_text_check(xml_text: str, doc: dict) -> bool:
    """Information check: all word characters of every PARAGRAPH survive (tags/markup excluded)."""
    root = ET.fromstring(xml_text)
    orig = 0
    for p in root.iter("PARAGRAPH"):
        raw = "".join(p.itertext())
        src = unicodedata.normalize("NFC", html.unescape(raw) if "&" in raw else raw)
        orig += letters(re.sub(r"<\s*/?\s*(?:" + HTML_TAGS + r")\b[^>]*>", " ", src, flags=re.I)) if RE_REAL_TAG.search(src) else letters(src)
    got = 0
    for s in doc["sections"]:
        for a in s["articles"]:
            for p in a["paragraphs"]:
                got += letters(p["text"].replace("[image]", ""))
        for p in s.get("paragraphs", []):
            got += letters(p["text"].replace("[image]", ""))
    return got == orig


# ------------------------------------------------------------------ field normalization
def norm_field(name: str, raw, stats: C.Counter, failures: list, ctx: dict) -> dict:
    """Return {'raw','value','status',…}. Never raises for data problems."""
    if raw is None:
        return {"raw": None, "value": None, "status": "empty", "empty_kind": "json_null"}
    if not isinstance(raw, str):
        raw_s = json.dumps(raw, ensure_ascii=False)
        return {"raw": raw, "value": raw_s, "status": "ok", "note": "non_string_raw"}
    if raw == "":
        return {"raw": raw, "value": None, "status": "empty", "empty_kind": "empty_string"}
    t = raw.strip()
    if not t:
        return {"raw": raw, "value": None, "status": "empty", "empty_kind": "whitespace"}
    if t in NULLISH and not (t == "-" and name in DASH_IS_VALUE):
        return {"raw": raw, "value": None, "status": "nullish", "empty_kind": t}
    f = {"raw": raw, "status": "ok"}
    if name in DOC_FIELDS:
        try:
            doc = doc_to_struct(raw)
            f["value"] = doc
            f["text_check"] = doc_text_check(raw, doc)
            if not f["text_check"]:
                stats["doc_text_mismatch"] += 1
        except ET.ParseError as e:
            f.update(value=None, status="parse_error", error=f"xml:{str(e)[:60]}")
        return f
    if name in DATE_FIELDS:
        iso, fmt, err = parse_date(t)
        f.update(value=iso, format=fmt)
        if err:
            f.update(status="parse_error", error=err)
        return f
    if name in DATE_RANGE_FIELDS:
        if "," in t:                                   # v1.1 C1: list of ranges
            elems = [x.strip() for x in t.split(",")]
            ranges, fmts, errs = [], set(), []
            for el in elems:
                ends = [x.strip() for x in el.split("~")]
                if len(ends) != 2 or not all(ends):
                    errs.append("range_list_element_not_start_end"); continue
                (s0, f0, e0), (s1, f1, e1) = parse_date(ends[0]), parse_date(ends[1])
                if e0 or e1:
                    errs += [e for e in (e0, e1) if e]; continue
                if s0 > s1:
                    errs.append("range_list_start_after_end"); continue
                ranges.append({"start": s0, "end": s1}); fmts.add(f"{f0}/{f1}")
            if errs:
                f.update(value=None, format="range_list:unparsed", status="parse_error", error=";".join(sorted(set(errs))))
            else:
                f.update(value=ranges, items=ranges, n_items=len(ranges),
                         distinct_items=len({(r["start"], r["end"]) for r in ranges}),
                         format="range_list:" + "|".join(sorted(fmts)))
            return f
        parts = [x.strip() for x in t.split("~")]
        res = [parse_date(x) for x in parts]
        f.update(value={"start": res[0][0], "end": res[1][0] if len(res) > 1 else None}, format="range:" + "/".join(r[1] for r in res))
        if any(r[2] for r in res):
            f.update(status="parse_error", error=";".join(r[2] for r in res if r[2]))
        return f
    if name == "gnlNmCd":
        f.update(value=t, code_class=gnl_class(t))
        return f
    if name in CODE_FORMATS:
        rx, label = CODE_FORMATS[name]
        f.update(value=t, code_format=label)
        if not re.fullmatch(rx, t):
            variant = next((lb for vrx, lb in CODE_VARIANTS.get(name, []) if re.fullmatch(vrx, t)), None)
            if variant:
                f["code_format"] = variant                      # v1.1 C3
            else:
                f["status"] = "format_unexpected"
                if name == "ATC_CODE":                          # v1.1 C4: flag only, never correct
                    cand = "".join("0" if (ch == "O" and i in (1, 2, 5, 6)) else ch for i, ch in enumerate(t))
                    if cand != t and re.fullmatch(rx, cand):
                        f["suspected_typo"] = "letter_O_for_digit_0"
        return f
    if name in MULTI:
        kind = MULTI[name]
        if kind == "comma":
            items = [x.strip() for x in t.split(",")]
            f.update(value=t, items=[x for x in items if x], empty_items=sum(1 for x in items if not x))
        else:
            sep = "|" if "|" in t and name in ("INGR_NAME", "MAIN_ITEM_INGR") else "/"
            items = []
            for part in [x for x in t.split(sep)]:
                p = part.strip()
                if not p:
                    continue
                m = RE_CODED.match(p)
                items.append({"code": m.group(1), "label": p[m.end():].strip()} if m else {"code": None, "label": p})
            f.update(value=clean_text(t), items=items)
        return f
    if name in BRACKET_LABEL:
        m = re.fullmatch(r"\[(\d+)\](.*)", t, re.S)
        if m:
            f.update(value={"code": m.group(1), "label": m.group(2).strip()})
        else:
            f.update(value=t, code_format="plain")
        return f
    if name in NUMERIC:
        if re.fullmatch(r"-?\d+", t):
            f.update(value=str(int(t)), numeric="int")          # canonical integer string (no float conversion)
        elif re.fullmatch(r"-?\d*\.\d+", t):
            f.update(value=t, numeric="decimal")                # decimal kept verbatim as string
        else:
            f.update(value=clean_text(t), status="not_numeric")
        return f
    v = clean_text(t)
    f["value"] = v
    if name in NAME_KEY_FIELDS:
        f["name_key"] = name_key(v)
    return f


# ------------------------------------------------------------------ record readers
def read_records(path: str):
    if path.endswith(".xml"):
        root = ET.fromstring(open(path, "rb").read())
        for it in root.findall("./body/items/item"):
            yield {e.tag: (e.text if e.text is not None else "") for e in it}, list(e.tag for e in it)
    else:
        d = json.load(open(path, encoding="utf-8"))
        for it in d["body"]["items"] or []:
            r = it["item"] if isinstance(it, dict) and list(it) == ["item"] else it
            yield r, None
        del d


def gz_writer(path: str):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    raw = open(path, "wb")
    return raw, gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0, compresslevel=6)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--snapshot", required=True); ap.add_argument("--out", required=True); ap.add_argument("--job-id", required=True)
    ap.add_argument("--only", nargs="*"); ap.add_argument("--max-files", type=int)
    a = ap.parse_args()
    snap = json.load(open(a.snapshot))
    comps = [c for c in snap["components"] if not a.only or c["dataset"] in a.only]
    plan = []
    for c in comps:
        mp = os.path.join(SRC, "metadata", f"{c['dataset']}_manifest.json")
        if sha256_bytes(open(mp, "rb").read()) != c["manifest_sha256"]:
            raise SystemExit(f"manifest digest mismatch vs logical snapshot: {c['dataset']}")
        m = json.load(open(mp))
        files = m["files"][: a.max_files] if a.max_files else m["files"]
        plan.append((c, m, files))
    total = sum(len(f) for _, _, f in plan)
    job = kda_state.Job(a.job_id, kind="n1-normalize", run_id=a.job_id, heartbeat_s=60)
    log = open(job.log_path or os.devnull, "a", encoding="utf-8")
    say = lambda *x: (log.write(time.strftime("%H:%M:%S ") + " ".join(map(str, x)) + "\n"), log.flush())  # noqa: E731
    job.start(total=total, unit="files", summary=f"N-1 normalize {len(plan)} datasets / {total} files")
    say("start", NORMALIZER_VERSION, "datasets", len(plan), "files", total)
    T0 = time.time(); done = 0
    rep = {"schema": "kda-n1-report/v1", "normalizer_version": NORMALIZER_VERSION, "snapshot_id": snap["snapshot_id"],
           "job_id": a.job_id, "partial": bool(a.only or a.max_files), "datasets": {}}
    os.makedirs(os.path.join(a.out, "reports"), exist_ok=True)
    fail_f = open(os.path.join(a.out, "reports", "failures.jsonl"), "w", encoding="utf-8")
    conf_f = open(os.path.join(a.out, "reports", "conflicts.jsonl"), "w", encoding="utf-8")
    gnl_price = C.defaultdict(list); gnl_cls = set(); combo = []
    try:
        for c, m, files in plan:
            ds = c["dataset"]; t = time.time(); st = C.Counter(); fstat = C.defaultdict(C.Counter)
            nk_fields = NATURAL_KEYS[ds]; nk_map = {}
            union_fields = set(); n_in = n_out = lossless_ok = 0; failures = 0
            for pi, f in enumerate(files):
                p = os.path.join(SRC, f["path"]); b = open(p, "rb").read()
                if sha256_bytes(b) != f["sha256"]:
                    raise SystemExit(f"raw SHA-256 mismatch: {f['path']}")
                del b
                outp = os.path.join(a.out, ds, f"part-{pi:05d}.jsonl.gz")
                rawfh, gz = gz_writer(outp)
                for idx, (r, xml_order) in enumerate(read_records(p)):
                    n_in += 1
                    uid = hashlib.sha256(f"{ds}|{f['path']}|{f['sha256']}|{idx}".encode()).hexdigest()[:16]
                    raw_keys = list(r.keys())
                    fields, keymap, failed_fields = {}, {}, []
                    for k in raw_keys:
                        kt = k.strip()
                        if kt in fields:
                            st["field_name_collision_after_trim"] += 1; kt = k   # keep both, never overwrite
                        if kt != k:
                            keymap[kt] = k
                        nf = norm_field(kt, r[k], st, [], {})
                        fields[kt] = nf; fstat[kt][nf["status"]] += 1
                        if nf["status"] == "parse_error":
                            failed_fields.append({"field": kt, "error": nf.get("error")})
                    union_fields.update(fields)
                    content_hash = hashlib.sha256(canon(r).encode()).hexdigest()[:16]
                    # lossless reconstruction check
                    recon = {keymap.get(k, k): v["raw"] for k, v in fields.items()}
                    if canon(recon) == canon(r) and list(recon) == raw_keys:
                        lossless_ok += 1
                    else:
                        st["lossless_fail"] += 1
                    nkv = tuple((fields.get(k) or {}).get("value") if not isinstance((fields.get(k) or {}).get("value"), (dict, list))
                                else canon(fields[k]["value"]) for k in nk_fields)
                    rawk = tuple((fields.get(k) or {}).get("raw") for k in nk_fields)
                    e = nk_map.get(nkv)
                    if e is None:
                        nk_map[nkv] = [uid, content_hash, {rawk}, 1, None]
                    else:
                        e[3] += 1; e[2].add(rawk)
                        if e[4] is None:
                            e[4] = []
                        e[4].append((uid, content_hash))
                    rec = {"schema": "kda-norm/v1", "rec_uid": uid, "dataset": ds, "logical_dataset": LOGICAL.get(ds, ds),
                           "content_hash": content_hash,
                           "natural_key": {k: (fields.get(k) or {}).get("value") for k in nk_fields},
                           "fields": fields,
                           "_prov": {"snapshot_id": snap["snapshot_id"], "run_id": c["run_id"], "shard": c["shard"],
                                     "raw_path": f["path"], "raw_sha256": f["sha256"], "index": idx,
                                     "page": f.get("page"), "partition": f.get("prefix"), "collected_at": m.get("completed_at"),
                                     "source_id": c["source_id"], "normalizer_version": NORMALIZER_VERSION}}
                    if keymap:
                        rec["_prov"]["raw_keys"] = keymap
                    if xml_order is not None:
                        rec["_prov"]["xml_elements_present"] = len(xml_order)
                    if failed_fields:
                        failures += 1
                        fail_f.write(canon({"dataset": ds, "rec_uid": uid, "raw_path": f["path"], "index": idx, "fields": failed_fields}) + "\n")
                    gz.write((canon(rec) + "\n").encode()); n_out += 1
                    if ds == "hira_drug_price" and fields.get("gnlNmCd", {}).get("value"):
                        gnl_price[fields["gnlNmCd"]["value"]].append(uid)
                    if ds.startswith("hira_ingredient_classification") and fields.get("gnlNmCd", {}).get("value"):
                        gnl_cls.add(fields["gnlNmCd"]["value"])
                    if ds == "dur_combination":
                        g = lambda k: (fields.get(k) or {}).get("value")  # noqa: E731
                        combo.append((g("DUR_SEQ"), g("INGR_CODE"), g("MIXTURE_INGR_CODE"), g("ITEM_SEQ"), g("MIXTURE_ITEM_SEQ"),
                                      hashlib.md5((g("PROHBT_CONTENT") or "").encode()).hexdigest()[:12], g("NOTIFICATION_DATE")))
                gz.close(); rawfh.close()
                done += 1
                if pi % 10 == 0 or pi == len(files) - 1:
                    job.progress(done, stage=ds, rss_mb=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024)
            # key analysis: separate source duplicates from normalization conflicts
            kc = C.Counter()
            for nkv, (uid0, h0, rawks, cnt, extra) in nk_map.items():
                if cnt == 1:
                    continue
                hashes = {h0} | {h for _, h in extra}
                kind = ("source_duplicate" if len(hashes) == 1 else "key_conflict")
                induced = len(rawks) > 1
                kc[kind] += 1
                if induced:
                    kc["normalization_induced"] += 1
                conf_f.write(canon({"dataset": ds, "natural_key": dict(zip(nk_fields, nkv)), "kind": kind,
                                    "normalization_induced": induced, "records": cnt, "distinct_contents": len(hashes),
                                    "rec_uids": [uid0] + [u for u, _ in extra][:50]}) + "\n")
            el = round(time.time() - t, 1)
            rep["datasets"][ds] = {
                "logical_dataset": LOGICAL.get(ds, ds), "files": len(files), "manifest_records": m["downloaded_records"],
                "input_records": n_in, "output_records": n_out, "lossless_reconstruction_ok": lossless_ok,
                "records_with_failures": failures, "natural_key": nk_fields, "distinct_natural_keys": len(nk_map),
                "key_groups": dict(kc), "field_status": {k: dict(v) for k, v in sorted(fstat.items())},
                "fields": sorted(union_fields), "counters": dict(st), "elapsed_s": el,
                "peak_rss_mb_so_far": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024}
            say(ds, "in", n_in, "out", n_out, "lossless", lossless_ok, "fail", failures, "groups", dict(kc), "s", el)
            del nk_map
        # ---- HIRA gnlNmCd link classification (price -> classification). No conversion of any code.
        hc = C.defaultdict(lambda: {"codes": 0, "rows": 0, "examples": []})
        for code, uids in gnl_price.items():
            cls = gnl_class(code); key = f"{'linked' if code in gnl_cls else 'unlinked'}:{cls}"
            hc[key]["codes"] += 1; hc[key]["rows"] += len(uids)
            if len(hc[key]["examples"]) < 5:
                hc[key]["examples"].append(code)
        tot_codes = len(gnl_price); linked = sum(1 for k in gnl_price if k in gnl_cls)
        json.dump({"price_gnlNmCd_codes": tot_codes, "linked_codes": linked,
                   "link_rate": round(linked / tot_codes, 4) if tot_codes else None, "by_status_class": dict(sorted(hc.items())),
                   "classification_codes_by_class": dict(C.Counter(gnl_class(x) for x in gnl_cls)),
                   "policy": "codes are never padded/truncated/converted; unlinked rows are kept and only classified"},
                  open(os.path.join(a.out, "reports", "hira_gnl_link_report.json"), "w"), ensure_ascii=False, indent=1, sort_keys=True)
        # ---- DUR rule symmetry annotation (analysis only; raw rows untouched)
        if combo:
            rule = {}; rp = C.defaultdict(set)
            for s, i1, i2, a1, a2, ch, nd in combo:
                R = rule.setdefault(s, {"ingr": set(), "content": set(), "notif": set()})
                R["ingr"].add((i1, i2)); R["content"].add(ch); R["notif"].add(nd); rp[s].add((a1, a2))
            by_ingr = C.defaultdict(set)
            for s, R in rule.items():
                for ip in R["ingr"]:
                    by_ingr[ip].add(s)
            rules = []
            for s in sorted(rule, key=lambda x: int(x) if x and x.isdigit() else 0):
                R = rule[s]; i1, i2 = sorted(R["ingr"])[0]
                rev = sorted(by_ingr.get((i2, i1), set()), key=lambda x: int(x) if x.isdigit() else 0)
                mine = {(y, x) for x, y in rp[s]}; rvp = set().union(*(rp[x] for x in rev)) if rev else set()
                status = "no_reverse" if not rev else "exact" if mine == rvp else "partial" if mine & rvp else "disjoint"
                rules.append({"rule_id": s, "ingr_code": i1, "mixture_ingr_code": i2, "reverse_rule_ids": rev,
                              "mirror_status": status, "product_pairs": len(rp[s]),
                              "reverse_same_content": any(rule[x]["content"] == R["content"] for x in rev),
                              "same_ingr_pair_rule_ids": sorted(by_ingr[(i1, i2)] - {s}, key=lambda x: int(x) if x.isdigit() else 0)})
            json.dump({"rules": rules, "summary": dict(C.Counter(r["mirror_status"] for r in rules)),
                       "note": "Annotation of DUR_SEQ rules. Raw 789,716 rows are preserved unchanged in dur_combination parts; "
                               "undirected views are derived representations (N-3) and do not replace raw rows."},
                      open(os.path.join(a.out, "reports", "dur_rule_symmetry.json"), "w"), ensure_ascii=False, indent=1, sort_keys=True)
            del combo
        fail_f.close(); conf_f.close()
        ru = resource.getrusage(resource.RUSAGE_SELF)
        rep["totals"] = {k: sum(d[k] for d in rep["datasets"].values()) for k in
                         ("files", "manifest_records", "input_records", "output_records", "lossless_reconstruction_ok", "records_with_failures")}
        rep["resources"] = {"elapsed_s": round(time.time() - T0, 1), "cpu_user_s": round(ru.ru_utime, 1), "cpu_sys_s": round(ru.ru_stime, 1),
                            "peak_rss_mb": ru.ru_maxrss // 1024, "node_cores": os.cpu_count()}
        import copy
        res_copy = copy.deepcopy(rep); res_copy.pop("resources")      # deterministic report excludes timings
        for d in res_copy["datasets"].values():
            d.pop("elapsed_s", None); d.pop("peak_rss_mb_so_far", None)
        json.dump(res_copy, open(os.path.join(a.out, "reports", "n1_report.json"), "w"), ensure_ascii=False, indent=1, sort_keys=True)
        json.dump(rep["resources"] | {"per_dataset": {k: {"elapsed_s": v["elapsed_s"], "peak_rss_mb_so_far": v["peak_rss_mb_so_far"]}
                                                       for k, v in rep["datasets"].items()}},
                  open(os.path.join(a.out, "reports", "resources.json"), "w"), indent=1, sort_keys=True)
        # output manifest (excluding the non-deterministic resources file and itself)
        lines = []
        for root_, _, fs in os.walk(a.out):
            for fn in fs:
                rel = os.path.relpath(os.path.join(root_, fn), a.out)
                if rel in ("OUTPUT_MANIFEST.sha256", "reports/resources.json"):
                    continue
                lines.append(f"{sha256_bytes(open(os.path.join(root_, fn), 'rb').read())}  {rel}")
        open(os.path.join(a.out, "OUTPUT_MANIFEST.sha256"), "w").write("\n".join(sorted(lines, key=lambda l: l[66:])) + "\n")
        say("done", rep["totals"], rep["resources"])
        job.finish(result={**rep["totals"], **rep["resources"]},
                   summary=f"N-1 done: {rep['totals']['output_records']} records, {rep['resources']['elapsed_s']}s")
        return 0
    except BaseException as e:
        say("FAILED", type(e).__name__)
        job.fail(type(e).__name__, code="interrupted" if isinstance(e, KeyboardInterrupt) else "exception")
        raise


if __name__ == "__main__":
    sys.exit(main())

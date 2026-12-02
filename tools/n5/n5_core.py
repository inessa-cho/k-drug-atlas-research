"""N-5 core: document extraction and chunking functions (stdlib only, no I/O beyond reading one N-1 part).

Shared by build_n5.py (single process / multiprocessing) and bench_n5.py (Ray benchmark). Pure and deterministic:
the same N-1 part gives the same result, wherever it runs.
"""
from __future__ import annotations

import gzip
import hashlib
import html
import io
import json
import re
import unicodedata
from html.parser import HTMLParser

N5_VERSION = "n5-v1.1"
DOCS = ("EE", "UD", "NB", "PN")
EASY_FIELDS = ("efcyQesitm", "useMethodQesitm", "atpnWarnQesitm", "atpnQesitm", "intrcQesitm", "seQesitm", "depositMethodQesitm")
FORBIDDEN = re.compile(r"hira[-_]atc|atc[-_]mapping|reference-hira-atc", re.I)

# unit tuple layout (compact; turned into dict rows only at export)
U_FIELDS = ("doc_uid", "unit_no", "kind", "section_no", "section_title_raw", "article_no", "article_title_raw", "heading_norm",
            "para_no", "text", "raw_text", "html", "cells")


def canon(o) -> str:
    return json.dumps(o, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def hx(n: int, *parts) -> str:
    return hashlib.sha256(canon(list(parts)).encode()).hexdigest()[:n]


def text_hash(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()[:16]


TAG = re.compile(r"<[^>]+>")
NUM = re.compile(r"^\s*(?:\d+(?:\.\d+)*\s*[\.\)]|\(\d+\)|[가-하]\s*[\.\)]|[①-⑳]|[IVXⅠ-Ⅻ]+\s*\.)\s*")


def heading_norm(title: str | None) -> str | None:
    """Rule-based comparison key for headings (not an official classification; the raw title is kept)."""
    if not title:
        return None
    t = unicodedata.normalize("NFKC", html.unescape(TAG.sub("", title)))
    t = NUM.sub("", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t or None


# ---------------------------------------------------------------------- title text (same rule as N-1 paragraphs)
# Copied from tools/n1/normalize_n1.py (para_to_struct / ParaHTML) so that a heading unit's text is derived from the raw
# title exactly the way N-1 derived paragraph text from raw_text. The raw title is kept in raw_text.
HTML_TAGS = ("p|br|table|thead|tbody|tfoot|tr|td|th|caption|colgroup|col|sub|sup|img|span|div|u|b|i|em|strong|font|hr|"
             "ul|ol|li|a|center|small|big|strike|s|pre|blockquote|h[1-6]")
RE_REAL_TAG = re.compile(r"<\s*/?\s*(?:" + HTML_TAGS + r")(?=[\s>/])", re.I)
RE_LT_NOT_TAG = re.compile(r"<(?!\s*/?\s*(?:" + HTML_TAGS + r")(?=[\s>/]))", re.I)


def _clean(s: str) -> str:
    return unicodedata.normalize("NFC", s).replace("\r\n", "\n").replace("\r", "\n").strip()


class _ParaHTML(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.tables, self._tab, self._row, self._cell = [], [], None, None, None

    def handle_starttag(self, tag, attrs):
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


def title_text(raw: str):
    """Raw title -> (text, html_flag), N-1 paragraph rule."""
    if "<" in raw or "&" in raw:
        src = html.unescape(raw)
        if RE_REAL_TAG.search(src):
            h = _ParaHTML(); h.feed(RE_LT_NOT_TAG.sub("&lt;", src)); h.close()
            return _clean(re.sub(r"[ \t]+\n", "\n", "".join(h.out))), True
        return _clean(src), False
    return _clean(raw), False


# ---------------------------------------------------------------------- extraction
def heading_unit(uid, no, si, sec_title, ai, art_title, raw):
    """A title that carries content on its own (no paragraphs under it) -> one 'heading' unit (n5-v1.1)."""
    tx, h = title_text(raw)
    return (uid, no, "heading", si, sec_title, ai, art_title, heading_norm(art_title if ai is not None else sec_title), None,
            tx, None if raw == tx else raw, h, None)


def extract_permit_record(r: dict):
    """N-1 permit_detail record -> (docs, units). docs: dict rows; units: U_FIELDS tuples."""
    docs, units = [], []
    item = (r["fields"].get("ITEM_SEQ") or {}).get("value")
    for d in DOCS:
        f = r["fields"].get(f"{d}_DOC_DATA") or {}
        v = f.get("value")
        if not v:
            continue
        uid = hx(16, r["rec_uid"], f"{d}_DOC_DATA")
        us = []
        for si, s in enumerate(v.get("sections") or [], 1):
            arts = list(s.get("articles") or [])
            if not arts and not s.get("paragraphs") and (s.get("title") or "").strip():
                us.append(heading_unit(uid, len(us) + 1, si, s.get("title"), None, None, s.get("title")))   # title-only section
                continue
            if s.get("paragraphs"):                    # paragraphs outside any article -> virtual article (article_no None)
                arts.append({"title": None, "paragraphs": s["paragraphs"], "_virtual": True})
            for ai, a in enumerate(arts, 1):
                if not a.get("paragraphs") and not a.get("_virtual") and (a.get("title") or "").strip():
                    us.append(heading_unit(uid, len(us) + 1, si, s.get("title"), ai, a.get("title"), a.get("title")))  # title-only article
                    continue
                for pi, p in enumerate(a.get("paragraphs") or [], 1):
                    tx = p.get("text") or ""
                    raw = p.get("raw_text")
                    tables = p.get("tables")
                    us.append((uid, len(us) + 1, "table" if tables else "para", si, s.get("title"),
                               None if a.get("_virtual") else ai, a.get("title"), heading_norm(a.get("title")), pi,
                               tx, None if raw == tx else raw, bool(p.get("html")), tables or None))
        if v.get("loose_text"):
            us.append((uid, len(us) + 1, "para", None, None, None, None, None, None, v["loose_text"], None, False, None))
        units.extend(us)
        docs.append({"doc_uid": uid, "dataset": "permit_detail", "field": f"{d}_DOC_DATA", "doc_type": d, "rec_uid": r["rec_uid"],
                     "item_seq": item, "title": v.get("title"), "n_units": len(us), "n_chars": sum(len(u[9]) for u in us),
                     "text_check": f.get("text_check"),
                     "doc_text_hash": hashlib.sha256(canon([u[9] for u in us]).encode()).hexdigest()[:16]})
    return docs, units


def extract_easy_record(r: dict):
    docs, units = [], []
    item = (r["fields"].get("itemSeq") or {}).get("value")
    for fld in EASY_FIELDS:
        v = (r["fields"].get(fld) or {}).get("value")
        if not v:
            continue
        uid = hx(16, r["rec_uid"], fld)
        units.append((uid, 1, "para", None, None, None, fld, fld, 1, v, None, False, None))
        docs.append({"doc_uid": uid, "dataset": "easy_drug", "field": fld, "doc_type": f"easy:{fld}", "rec_uid": r["rec_uid"],
                     "item_seq": item, "title": fld, "n_units": 1, "n_chars": len(v), "text_check": None,
                     "doc_text_hash": hashlib.sha256(canon([v]).encode()).hexdigest()[:16]})
    return docs, units


def read_part(src) -> list[dict]:
    """src = path of an N-1 part (.jsonl.gz) or its bytes."""
    if isinstance(src, (bytes, bytearray, memoryview)):
        fh = gzip.GzipFile(fileobj=io.BytesIO(bytes(src)))
    else:
        if FORBIDDEN.search(src):
            raise SystemExit(f"refusing restricted path {src}")
        fh = gzip.open(src, "rb")
    with fh:
        return [json.loads(line) for line in fh if line.strip()]


# ---------------------------------------------------------------------- chunking: struct-article-v1
SENT_END = re.compile(r"(?<=[다요음함됨임]\.)\s+|\n+")
LIST_MARK = re.compile(r"(?<=\s)(?=(?:\d{1,2}\)|\(\d{1,2}\)|[가-하]\.|[○●·•※]|-\s))")


def split_long(text: str, cap: int):
    """Split one long paragraph into consecutive [start, end) spans (exact cover, no overlap)."""
    cuts = sorted({m.end() for m in SENT_END.finditer(text)} | {m.start() for m in LIST_MARK.finditer(text)})
    spans, start = [], 0
    while len(text) - start > cap:
        best = None
        for c in cuts:
            if start < c <= start + cap:
                best = c
            elif c > start + cap:
                break
        hard = best is None
        end = start + cap if hard else best
        spans.append((start, end, hard)); start = end
    spans.append((start, len(text), False))
    return spans


def serialize_table(cells) -> list[str]:
    rows = []
    for tb in cells:
        for row in tb:
            rows.append(" | ".join("" if c is None else str(c).replace("\n", " ") for c in row))
    return rows


class StructArticle:
    name, version = "struct-article-v1", "1"

    def __init__(self, cap: int = 1000, joiner: str = "\n"):
        self.params = {"cap": cap, "joiner": joiner}
        self.cap, self.joiner = cap, joiner
        self.set_id = hx(12, self.name, self.version, self.params)

    def split(self, units):
        """units: U_FIELDS tuples of one document, in order -> list of chunk dicts (text inline)."""
        cap, J = self.cap, self.joiner
        out = []

        def emit(kind, first, last, text, ctx, cs=None, ce=None, hard=False, extra=None):
            c = {"chunk_set_id": self.set_id, "doc_uid": first[0], "first_unit": first[1], "last_unit": last[1],
                 "char_start": cs, "char_end": ce, "kind": kind, "hard_cut": int(hard), "text": text,
                 "section_title_raw": ctx[4], "article_title_raw": ctx[6], "heading_norm": ctx[7], "ord": len(out) + 1}
            if extra:
                c.update(extra)
            ex = extra or {}
            c["chunk_id"] = hx(16, self.set_id, c["doc_uid"], c["first_unit"], c["last_unit"], cs, ex.get("row_start"), ex.get("row_char_start"))
            out.append(c)

        groups = []
        for u in units:
            k = (u[3], u[5]) if u[5] is not None else (u[3], None, u[1] if u[3] is None else "virtual")
            if groups and groups[-1][0] == k:
                groups[-1][1].append(u)
            else:
                groups.append((k, [u]))
        for _, us in groups:
            pack = []

            def flush():
                if pack and any(p[9].strip() for p in pack):
                    emit("text", pack[0], pack[-1], J.join(p[9] for p in pack), pack[0])
                pack.clear()

            for u in us:
                rows = serialize_table(u[12]) if u[2] == "table" else []
                if rows:
                    flush()
                    head, i = rows[0] if rows else "", 0
                    while i < len(rows):
                        cur, j = ([head] if i > 0 else []), i
                        while j < len(rows) and len(J.join(cur + [rows[j]])) <= cap:
                            cur.append(rows[j]); j += 1
                        if j == i and len(rows[i]) <= cap:   # fits only without the repeated header row
                            emit("table", u, u, rows[i], u, extra={"row_start": i, "row_end": i + 1, "header_repeated": 0})
                            i += 1; continue
                        if j == i:                      # a single row longer than the cap: cut it
                            r = rows[i]
                            for s, e, _ in [(a, min(a + cap, len(r)), True) for a in range(0, len(r), cap)]:
                                emit("table", u, u, r[s:e], u, hard=True, extra={"row_start": i, "row_end": i + 1, "row_char_start": s})
                            i += 1; continue
                        emit("table", u, u, J.join(cur), u, extra={"row_start": i, "row_end": j, "header_repeated": int(i > 0)})
                        i = j
                    continue
                L = len(u[9])
                if L > cap:
                    flush()
                    for s, e, hard in split_long(u[9], cap):
                        emit("split", u, u, u[9][s:e], u, cs=s, ce=e, hard=hard)
                    continue
                if pack and len(J.join(p[9] for p in pack)) + len(J) + L > cap:
                    flush()
                pack.append(u)
            flush()
        return out


def process_permit_part(src, chunker: StructArticle | None = None):
    """Extraction + default chunking of one permit_detail part. Returns plain data (picklable, deterministic)."""
    chunker = chunker or StructArticle()
    docs, units, chunks = [], [], []
    for r in read_part(src):
        d, u = extract_permit_record(r)
        docs += d; units += u
        by = {}
        for x in u:
            by.setdefault(x[0], []).append(x)
        for doc in d:
            chunks += chunker.split(by.get(doc["doc_uid"], []))
    return {"docs": docs, "units": units, "chunks": chunks}


def result_digest(res: dict) -> str:
    h = hashlib.sha256()
    for k in ("docs", "units", "chunks"):
        for x in res[k]:
            h.update(canon(x).encode()); h.update(b"\n")
    return h.hexdigest()

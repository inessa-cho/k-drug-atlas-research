"""E3 evaluation-data helpers (stdlib): load N-5 chunks / H4 V1 inputs / N-4 products / N-3 DUR+recall, section
categories, product name forms. Read-only on the sources; nothing is downloaded.

Sources (rsm FINAL runs, or their verified Darek backup copies):
  N-5 k-drug-atlas-20261128-n5-chunks-02  shard-0002/chunks/{chunk,chunk_text}.jsonl.gz
  H4  k-drug-atlas-20261128-h4-tokens-01  shard-0001/tokens/{chunk_input,input}.jsonl.gz      (V1 input ids, tokens)
  N-4 k-drug-atlas-20261128-n4-kg-01      shard-0001/product_view.jsonl.gz
  N-3 k-drug-atlas-20261128-n3-dur-recall-01 shard-0001/tables/{dur_product_pair,recall_row}.jsonl.gz
"""
from __future__ import annotations

import gzip
import hashlib
import html
import json
import os
import re

E3_VERSION = "e3-v2"   # v1 = commit 105f365 / 66e2dca (draft-01); v2: dosage-form aware queries, form-aware grading, more hard negatives, unanswerable scopes
TAG = re.compile(r"<[^>]*>"); WSP = re.compile(r"\s+")

SRC = {
    "n5": ("k-drug-atlas-20261128-n5-chunks-02", ["shard-0002/chunks/chunk.jsonl.gz", "shard-0002/chunks/chunk_text.jsonl.gz"]),
    "h4": ("k-drug-atlas-20261128-h4-tokens-01", ["shard-0001/tokens/chunk_input.jsonl.gz", "shard-0001/tokens/input.jsonl.gz"]),
    "n4": ("k-drug-atlas-20261128-n4-kg-01", ["shard-0001/product_view.jsonl.gz"]),
    "n3": ("k-drug-atlas-20261128-n3-dur-recall-01", ["shard-0001/tables/dur_product_pair.jsonl.gz", "shard-0001/tables/recall_row.jsonl.gz"]),
}

# section categories (query intent -> which sections answer it)
EASY = {"efcyQesitm": "efficacy", "useMethodQesitm": "dosage", "atpnWarnQesitm": "contraindication", "atpnQesitm": "caution",
        "intrcQesitm": "interaction", "seQesitm": "adverse", "depositMethodQesitm": "storage"}
NB_RULES = [  # first match wins; applied to heading_norm, then article/section title
    ("interaction", r"상호작용|병용|동안 다음의 약"),
    ("pregnancy", r"임부|수유부|임신|가임"),
    ("pediatric", r"소아|신생아|영아|유아"),
    ("elderly", r"고령자|노인"),
    ("overdose", r"과량"),
    ("contraindication", r"투여하지 말 것|복용하지 말 것|사용하지 말 것|금기"),
    ("storage", r"보관|저장"),
    ("general", r"일반적"),
    ("warning", r"^경고"),
    ("lab", r"임상검사"),
    ("renal_hepatic", r"신장애|간장애|신기능|간기능"),
    ("adverse", r"이상반응|부작용|이상사례|이상 반응"),
    ("caution", r"신중히|상의할 것|즉각 중지|주의할 사항|주의사항$"),
]
NB_RE = [(c, re.compile(p)) for c, p in NB_RULES]


def clean_title(t):
    if not t:
        return ""
    return WSP.sub(" ", html.unescape(TAG.sub("", t))).strip()


def build_input(body: str, parts: list[str]) -> str:          # identical to tools/h4/build_h4.build_input (H4 V1 rule)
    kept: list[str] = []
    b = body.strip()
    for p in parts:
        if p and p != b and (not kept or kept[-1] != p):
            kept.append(p)
    return (" > ".join(kept) + "\n" + body) if kept else body


def hid(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()[:16]


def gz(path):
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                yield json.loads(line)


def sha256_file(p):
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for b in iter(lambda: fh.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def section_cat(doc_type: str, heading_norm, section_title, article_title) -> str:
    if doc_type == "EE":
        return "efficacy"
    if doc_type == "UD":
        return "dosage"
    if doc_type == "PN":
        return "pn"
    if doc_type.startswith("easy:"):
        return EASY.get(doc_type[5:], "easy_other")
    if doc_type.startswith("dur_rule"):
        return "dur_pair"
    if doc_type.startswith("dur_flag"):
        return "dur_flag"
    if doc_type == "recall_reason":
        return "recall"
    for t in (heading_norm, clean_title(article_title), clean_title(section_title)):
        if t:
            for c, rx in NB_RE:
                if rx.search(t):
                    return c
    return "nb_other"


EXPORT = re.compile(r"\(\s*수출명\s*[:：][^)]*\)")


def short_name(item_name: str) -> str:
    """Product name as people write it: drop '(수출명:...)'; keep strength/form (they distinguish products)."""
    s = EXPORT.sub("", item_name or "").strip()
    return WSP.sub(" ", s)


def base_name(item_name: str) -> str:
    """Brand stem for 'similar name' hard negatives: short name without a trailing (ingredient) parenthesis and
    without strength/form tokens."""
    s = short_name(item_name)
    s = re.sub(r"\([^)]*\)$", "", s).strip()
    s = re.sub(r"[\d.,]+\s*(밀리그램|밀리그람|mg|그램|g|마이크로그램|㎍|mcg|밀리리터|mL|ml|%|IU|단위)?", "", s, flags=re.I)
    s = re.sub(r"(정|캡슐|연질캡슐|서방정|장용정|필름코팅정|시럽|현탁액|주사액|주|액|산|과립|크림|연고|겔|패치|점안액|좌제)$", "", s)
    return s.strip() or short_name(item_name)


# ---------------------------------------------------------------- dosage form / route
# HIRA general-name code (gnl_nm_cd, 9 chars): 4 ingredient + 2 strength + route letter (A oral, B injection, C external,
# D other) + 2 form letters. The product name refines external use (eye, nose, inhalation, patch, vaginal/rectal).
EXT_RULES = [  # external-use subtypes, on the short product name
    ("inhal", r"흡입|브리즈헬러|인헤일러|(?<!폼)에어로솔|엘립타|디스커스|레스피맷|터부헬러|Inhal"),
    ("eye", r"점안|안연고|안약|아이드롭|세안|Eye ?Drop|Ophth"),
    ("nasal", r"나잘|비강|점비|코스프레이|Nasal"),
    ("patch", r"패치|패취|플라스타|플라스터|카타플라스마|파프|Patch"),
    ("vaginal_rectal", r"(?<!페)질정|질연질|질좌제|좌제|좌약|관장|질세정|질용|Vaginal|Supp"),
]
ORAL_LIQ = r"시럽|현탁|드링크|내복액|엑스액|에멀젼|건조시럽|Syr|Susp"   # a bare "-액" is not taken as oral (often external)
ORAL_SOLID = r"(정|캡슐|캅셀|캡셀|환|원|과립|츄어블|필름|트로키|엑스|산)(\d|$|\(|\s|[A-Za-z/,])|Tab|Cap"
INJ = r"주사|프리필드|바이알|앰플|주\d|주$|주\(|주\s|Inj"
TOPICAL = r"크림|연고|겔|젤|로션|외용|스왑|세정|폼|스프레이|샴푸|네일|라카|가글|Cream|Oint|Gel|Lotion"
EXT_RE = [(f, re.compile(p, re.I)) for f, p in EXT_RULES]
RX = {k: re.compile(v, re.I) for k, v in (("liq", ORAL_LIQ), ("solid", ORAL_SOLID), ("inj", INJ), ("top", TOPICAL))}
ROUTE_OF_FORM = {"oral_solid": "oral", "oral_liquid": "oral", "injection": "injection", "topical": "external", "patch": "external",
                 "eye": "external", "nasal": "external", "inhal": "external", "vaginal_rectal": "external", "other": "other"}


def _ext(nm):
    for f, rx in EXT_RE:
        if rx.search(nm):
            return f
    return None


def form_of(name: str, hira_routes) -> str:
    """Dosage-form class. HIRA route letter first (A oral, B injection, C external); the name decides the subtype
    (and the whole class when no HIRA code exists). Mixed routes (e.g. kits) fall back to the name."""
    nm = short_name(name or ""); r = set(hira_routes or ())
    if r == {"A"}:
        return "oral_liquid" if RX["liq"].search(nm) and not RX["solid"].search(nm) else "oral_solid"
    if r == {"B"}:
        return "injection"
    if r == {"C"}:
        return _ext(nm) or "topical"
    e = _ext(nm)
    if e:
        return e
    if RX["inj"].search(nm):
        return "injection"
    if RX["solid"].search(nm):
        return "oral_solid"
    if RX["top"].search(nm):
        return "topical"
    if RX["liq"].search(nm):
        return "oral_liquid"
    return "other"


class Data:
    """Everything E3 needs, in memory."""

    def __init__(self, root: str, check_v1: bool = True):
        self.root = root
        p = lambda k, i: os.path.join(root, SRC[k][0], SRC[k][1][i])  # noqa: E731
        self.paths = {f"{k}:{f}": os.path.join(root, SRC[k][0], f) for k in SRC for f in SRC[k][1]}
        text = {r["text_id"]: r["text"] for r in gz(p("n5", 1))}
        v1_of = {r["chunk_id"]: r["V1"] for r in gz(p("h4", 0))}
        self.tokens = {r["input_id"]: r["tokens"] for r in gz(p("h4", 1)) if r["variant"] == "V1"}
        self.inputs: dict[str, dict] = {}
        self.chunks: dict[str, dict] = {}
        bad = 0
        for r in gz(p("n5", 0)):
            v = v1_of[r["chunk_id"]]
            cat = section_cat(r["doc_type"], r["heading_norm"], r["section_title_raw"], r["article_title_raw"])
            c = {"chunk_id": r["chunk_id"], "item_seq": r["item_seq"], "doc_type": r["doc_type"], "heading": r["heading_norm"],
                 "cat": cat, "text_id": r["text_id"], "v1": v}
            self.chunks[r["chunk_id"]] = c
            inp = self.inputs.get(v)
            if inp is None:
                body = text[r["text_id"]]
                s = build_input(body, [clean_title(r["section_title_raw"]), clean_title(r["article_title_raw"])])
                if check_v1 and (r["text_id"] if s == body else hid(s)) != v:
                    bad += 1
                inp = self.inputs[v] = {"text": s, "body_text_id": r["text_id"], "items": set(), "cats": set(), "doc_types": set(), "n_chunks": 0}
            inp["n_chunks"] += 1; inp["cats"].add(cat); inp["doc_types"].add(r["doc_type"])
            if len(inp.setdefault("chunk_ids", [])) < 20:
                inp["chunk_ids"].append(r["chunk_id"])
            if r["item_seq"]:
                inp["items"].add(r["item_seq"])
        self.v1_mismatch = bad
        self.text_inputs: dict[str, set] = {}          # body text -> V1 inputs (to link DUR / recall texts)
        for v, inp in self.inputs.items():
            if inp["doc_types"] & {"dur_rule_content", "dur_flag_content", "recall_reason"}:
                self.text_inputs.setdefault(text[inp["body_text_id"]].strip(), set()).add(v)
        # products
        self.products: dict[str, dict] = {}
        for r in gz(p("n4", 0)):
            idn = r["identity"]; ing = r.get("ingredients") or {}
            main = sorted({x["mtral_code"] for x in ing.get("main") or [] if x.get("mtral_code")})
            labels = []
            for x in ing.get("main") or []:
                for b in x.get("bases") or []:
                    if b.get("label_raw") and b["label_raw"] not in labels:
                        labels.append(b["label_raw"])
            routes = set()
            for c in ((r.get("claim_codes") or {}).get("codes") or []):
                g = c.get("gnl_nm_cd") or ""
                if len(g) == 9 and g[6] in "ABCD":
                    routes.add(g[6])
            self.products[r["item_seq"]] = {"item_seq": r["item_seq"], "name": idn.get("item_name"), "eng": idn.get("item_eng_name"),
                                            "entp": idn.get("entp_name"), "main": main, "main_labels": labels,
                                            "hira_routes": sorted(routes), "form": form_of(idn.get("item_name"), routes),
                                            "form_basis": "hira" if routes and len(routes) == 1 else "name",
                                            "permit": {k: (r.get("permit_status") or {}).get(k) for k in ("status", "cancel_date", "permit_date", "etc_otc")},
                                            "permit_status": (r.get("permit_status") or {}).get("status") if isinstance(r.get("permit_status"), dict) else r.get("permit_status")}
        # product -> category -> inputs
        self.pcat: dict[str, dict[str, set]] = {}
        for c in self.chunks.values():
            if c["item_seq"]:
                self.pcat.setdefault(c["item_seq"], {}).setdefault(c["cat"], set()).add(c["v1"])
        self.by_ingr: dict[tuple, set] = {}
        for s, pr in self.products.items():
            if pr["main"]:
                self.by_ingr.setdefault(tuple(pr["main"]), set()).add(s)
        self.dur_pairs = list(gz(p("n3", 0)))
        self.recalls = list(gz(p("n3", 1)))

    def source_hashes(self) -> dict:
        return {k: sha256_file(v) for k, v in self.paths.items()}

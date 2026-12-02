#!/usr/bin/env python3
"""Record-by-record comparison of two N-1 outputs (norm-v1.0 -> norm-v1.1). Stdlib only, read-only.

  diff_norm.py digest  --root <n1 output> --out <digest.jsonl.gz>     # run where each output lives
  diff_norm.py compare <old.digest.jsonl.gz> <new.digest.jsonl.gz> --out <report.json>

<root> may be an rsm run directory (shard-*/<dataset>/part-*.jsonl.gz) or a work directory
(<dataset>/part-*.jsonl.gz). A digest line per record holds its position, rec_uid, a hash of the whole record
with the v1.1 change set masked out (the changeable fields and _prov.normalizer_version), and the exact
changeable fields. `compare` then requires:
  • identical record sequence (same parts, same order, same rec_uids) and identical masked hashes, and
  • every difference inside the change set to match one of the declared changes C1–C4 (see normalize_n1.py);
  • the number of changes of each kind to equal the expected count from N-1 (63 / 30,017 / 246 / 1).
Anything else is reported as unexpected and the exit code is 1.
"""
from __future__ import annotations

import argparse
import glob
import gzip
import hashlib
import json
import os
import re
import sys
from collections import Counter

CHANGE_FIELDS = ("REEXAM_DATE", "ENTP_NO", "ENTRPS_PRMISN_NO", "mdsCd", "chgBfMdsCd", "chgAfMdsCd", "ATC_CODE")
EXPECTED = {"C1_reexam_range_list": 63, "C2_entp_no_status_ok": 30017, "C3_hira_code_variant": 246, "C4_atc_suspected_typo": 1}


def canon(o) -> str:
    return json.dumps(o, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def parts(root: str) -> list[tuple[str, str]]:
    found = glob.glob(os.path.join(root, "shard-*", "*", "part-*.jsonl.gz")) or glob.glob(os.path.join(root, "*", "part-*.jsonl.gz"))
    out = []
    for p in found:
        ds, name = p.split(os.sep)[-2:]
        out.append((f"{ds}/{name}", p))
    return sorted(out)


def digest(root: str, out_path: str, select: str | None = None) -> int:
    n = 0
    sel = re.compile(select) if select else None
    with gzip.open(out_path, "wt", encoding="utf-8", compresslevel=6) as out:
        for key, p in parts(root):
            if sel and not sel.search(key):
                continue
            with gzip.open(p, "rt", encoding="utf-8") as fh:
                for i, line in enumerate(fh):
                    r = json.loads(line)
                    changeable = {f: r["fields"].pop(f) for f in CHANGE_FIELDS if f in r["fields"]}
                    r["_prov"].pop("normalizer_version", None)
                    m = hashlib.sha256(canon(r).encode()).hexdigest()[:24]
                    out.write(canon({"p": key, "i": i, "u": r["rec_uid"], "m": m, "c": changeable}) + "\n")
                    n += 1
    print(json.dumps({"root": root, "records": n, "parts": len(parts(root))}))
    return 0


def classify(field: str, old: dict, new: dict) -> str | None:
    """Name of the declared change that explains old -> new, or None."""
    if old.get("raw") != new.get("raw"):
        return None
    if field == "REEXAM_DATE":
        if (old.get("status") == "parse_error" and "," in str(old.get("raw")) and str(new.get("format", "")).startswith("range_list:")):
            return "C1_reexam_range_list" if new.get("status") == "ok" else "C1_reexam_still_unparsed"
        return None
    if field in ("ENTP_NO", "ENTRPS_PRMISN_NO"):
        if new.get("value") != old.get("value") or old.get("code_format") != "entp_no4" or new.get("code_format") != "entp_no":
            return None
        rest_old = {k: v for k, v in old.items() if k not in ("code_format", "status")}
        rest_new = {k: v for k, v in new.items() if k not in ("code_format", "status")}
        if rest_old != rest_new:
            return None
        if old.get("status") == new.get("status"):
            return "C2_entp_no_label_only"
        if old.get("status") == "format_unexpected" and new.get("status") == "ok" and re.fullmatch(r"\d{1,3}", str(new.get("value"))):
            return "C2_entp_no_status_ok"
        return None
    if field in ("mdsCd", "chgBfMdsCd", "chgAfMdsCd"):
        if (new.get("value") == old.get("value") and old.get("status") == "format_unexpected" and new.get("status") == "ok"
                and new.get("code_format") in ("hira_product9_suffix", "hira_herbal8")):
            return "C3_hira_code_variant"
        return None
    if field == "ATC_CODE":
        if {k: v for k, v in new.items() if k != "suspected_typo"} == old and new.get("suspected_typo") == "letter_O_for_digit_0":
            return "C4_atc_suspected_typo"
        return None
    return None


def compare(a: str, b: str, out_path: str, check_counts: bool = True) -> int:
    kinds, unexpected, totals = Counter(), [], Counter()
    status_new = Counter()
    with gzip.open(a, "rt", encoding="utf-8") as fa, gzip.open(b, "rt", encoding="utf-8") as fb:
        for la, lb in zip(fa, fb, strict=False):
            x, y = json.loads(la), json.loads(lb)
            totals["records"] += 1
            if (x["p"], x["i"], x["u"]) != (y["p"], y["i"], y["u"]):
                unexpected.append({"kind": "sequence", "old": [x["p"], x["i"], x["u"]], "new": [y["p"], y["i"], y["u"]]})
                break
            if x["m"] != y["m"]:
                unexpected.append({"kind": "masked_record_changed", "rec_uid": x["u"], "part": x["p"]})
            for f in sorted(set(x["c"]) | set(y["c"])):
                o, n = x["c"].get(f), y["c"].get(f)
                if n is not None:
                    status_new[(f, n.get("status"))] += 1
                if o == n:
                    continue
                if o is None or n is None:
                    unexpected.append({"kind": "field_presence", "rec_uid": x["u"], "field": f}); continue
                k = classify(f, o, n)
                if k is None:
                    unexpected.append({"kind": "field_changed", "rec_uid": x["u"], "field": f, "old": o, "new": n})
                else:
                    kinds[k] += 1
        extra_a, extra_b = fa.readline(), fb.readline()
        if extra_a or extra_b:
            unexpected.append({"kind": "record_count_differs"})
    count_mismatch = {k: {"expected": v, "got": kinds.get(k, 0)} for k, v in EXPECTED.items() if check_counts and kinds.get(k, 0) != v}
    if kinds.get("C1_reexam_still_unparsed"):
        count_mismatch["C1_reexam_still_unparsed"] = {"expected": 0, "got": kinds["C1_reexam_still_unparsed"]}
    rep = {"schema": "kda-norm-diff/v1", "old": a, "new": b, "records": totals["records"], "changes": dict(sorted(kinds.items())),
           "expected": EXPECTED, "count_mismatch": count_mismatch, "unexpected_total": len(unexpected),
           "unexpected_examples": unexpected[:50],
           "new_status_in_change_fields": {f"{f}:{s}": c for (f, s), c in sorted(status_new.items())},
           "ok": not unexpected and not count_mismatch}
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(rep, fh, ensure_ascii=False, indent=1, sort_keys=True)
    print(json.dumps({k: rep[k] for k in ("records", "changes", "count_mismatch", "unexpected_total", "ok")}, ensure_ascii=False))
    return 0 if rep["ok"] else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    sp = ap.add_subparsers(dest="cmd", required=True)
    d = sp.add_parser("digest"); d.add_argument("--root", required=True); d.add_argument("--out", required=True)
    d.add_argument("--select", help="regex on <dataset>/<part> (smoke tests only)")
    c = sp.add_parser("compare"); c.add_argument("old"); c.add_argument("new"); c.add_argument("--out", required=True)
    c.add_argument("--no-expected-counts", action="store_true", help="smoke tests on a subset")
    a = ap.parse_args()
    return digest(a.root, a.out, a.select) if a.cmd == "digest" else compare(a.old, a.new, a.out, not a.no_expected_counts)


if __name__ == "__main__":
    sys.exit(main())

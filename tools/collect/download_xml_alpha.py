#!/usr/bin/env python3
"""HIRA 의약품성분약효정보 — letter-prefix supplement (A–Z) for K-Drug Atlas.

Reuses ~/kdrug-download/download_xml.py UNCHANGED (fetch / validate_xml / get_page /
atomic_write / save_json): same page validation (resultCode, pageNo, numOfRows,
row count, totalCount stability, every gnlNmCd startswith prefix), retries (5),
atomic writes and per-file SHA-256 in the manifest.

Differences from download_xml.main():
  * prefixes A–Z instead of 0–9 (G–Z expected 0; their empty responses are kept, as
    prefix_0 was in the original run)
  * output dir raw/hira_ingredient_classification_alpha/ (new); the numeric dataset
    raw/hira_ingredient_classification/ is never written
  * page 1 is fetched without an expected total; the live totalCount is recorded and
    compared with the 2026-11-26 probe, later pages must match the live total
  * the service key is read with getpass into this process only (never stored/printed)

Run on Marek:  cd ~/kdrug-download && .venv/bin/python -I download_xml_alpha.py
"""
import getpass, hashlib, json, math, os, sys, urllib.parse
from datetime import datetime, timezone
from pathlib import Path

HOME = Path(os.path.expanduser("~/kdrug-download"))
os.chdir(HOME)
DATASET = "hira_ingredient_classification_alpha"
PROBE = {"A": 3251, "B": 7765, "C": 7974, "D": 6644, "E": 6743, "F": 571}  # 2026-11-26 p0c probe
PREFIXES = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"

out_dir = HOME / "raw" / DATASET
meta_manifest = HOME / "metadata" / f"{DATASET}_manifest.json"
if meta_manifest.exists():
    sys.exit(f"refusing: {meta_manifest} already exists (completed run). Use a new dataset name.")

k = getpass.getpass("HIRA 성분약효정보 서비스키 (표시되지 않음): ").strip()
if "%" in k:
    k = urllib.parse.unquote(k)
os.environ["HIRA_API_KEY"] = k
os.environ.setdefault("HIRA_ENDPOINT", "https://apis.data.go.kr/B551182/msupCmpnMeftInfoService")
del k

sys.path.insert(0, str(HOME))          # -I drops cwd from sys.path; import the original module explicitly
import download_xml as dx              # noqa: E402  (module-level code only reads env + mkdir existing dir)

assert dx.API == "getMajorCmpnNmCdList" and dx.PAGE_SIZE == 1000
dx.RAW = Path("raw") / DATASET         # redirect writes away from the numeric dataset
dx.RAW.mkdir(parents=True, exist_ok=True)

started = dx.now()
files, partitions, total_records, total_bytes, diffs = [], [], 0, 0, {}
for prefix in PREFIXES:
    print(f"\nSTARTING PREFIX: {prefix}", flush=True)
    first = dx.get_page(prefix, 1, None)
    live_total = first[2]
    expected_probe = PROBE.get(prefix, 0)
    if live_total != expected_probe:
        diffs[prefix] = {"probe_2026_11_26": expected_probe, "live": live_total}
        print(f"NOTE prefix {prefix}: live totalCount {live_total} != probe {expected_probe}", flush=True)
    pages = max(1, math.ceil(live_total / dx.PAGE_SIZE))
    p_rec = p_bytes = 0
    for page in range(1, pages + 1):
        path, content, total, count, status = first if page == 1 else dx.get_page(prefix, page, live_total)
        files.append({"path": str(path), "prefix": prefix, "page": page, "records": count,
                      "bytes": len(content), "sha256": hashlib.sha256(content).hexdigest()})
        p_rec += count; p_bytes += len(content)
        print(f"[prefix_{prefix}] {page}/{pages} {status} | {p_rec}/{live_total}", flush=True)
    if p_rec != live_total:
        raise RuntimeError(f"Partition count mismatch: {prefix}")
    partitions.append({"prefix": prefix, "expected_records": live_total, "probe_records": expected_probe,
                       "downloaded_records": p_rec, "pages": pages, "total_bytes": p_bytes})
    total_records += p_rec; total_bytes += p_bytes

summary = {
    "dataset": DATASET, "supplements": "hira_ingredient_classification", "api": dx.API,
    "source_organization": "건강보험심사평가원", "source_service": "의약품성분약효정보조회서비스",
    "license": "KOGL Type 1", "attribution_required": True, "original_format": "XML",
    "collection_strategy": "alpha_prefix_partition (A–Z; numeric 0–9 already in hira_ingredient_classification)",
    "coverage_verified": False, "probe_reference": "docs/data-audit/2026-11-26/machine/p0c_api_probe_results.json",
    "probe_vs_live_differences": diffs, "started_at": started, "completed_at": dx.now(),
    "page_size": dx.PAGE_SIZE, "pages": len(files), "expected_records": total_records,
    "downloaded_records": total_records, "total_bytes": total_bytes, "partitions": partitions,
}
dx.save_json(meta_manifest, {**summary, "files": files})
dx.save_json(HOME / "metadata" / f"{DATASET}_summary.json", summary)
print("\nALPHA SUPPLEMENT COMPLETE")
print(json.dumps({k: v for k, v in summary.items() if k != "partitions"}, ensure_ascii=False, indent=1))

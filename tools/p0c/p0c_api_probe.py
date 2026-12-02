#!/usr/bin/env python3
"""P0-c small API probe (2026-11-26). Sequential, >=1.0 s between calls, ~75 calls total.

- Reads service keys interactively with getpass. Keys stay in memory only:
  never written to disk, never printed, never put in logged URLs.
- Writes only counts / small samples to the --out JSON file.
- No bulk download: numOfRows <= 100 and only page 1 (one beyond-1000 probe for recall).
Run:  ~/kdrug-download/.venv/bin/python -I p0c_api_probe.py --out <dir>/p0c_results.json
"""
import argparse, getpass, json, time, urllib.parse, xml.etree.ElementTree as ET
from datetime import datetime, timezone
import requests

DELAY = 1.0
HIRA_INGR = "https://apis.data.go.kr/B551182/msupCmpnMeftInfoService/getMajorCmpnNmCdList"
RECALL = "https://apis.data.go.kr/1471000/MdcinRtrvlSleStpgeInfoService05"
PERMIT = "https://apis.data.go.kr/1471000/DrugPrdtPrmsnInfoService08"
PILL = "https://apis.data.go.kr/1471000/MdcinGrnIdntfcInfoService03/getMdcinGrnIdntfcInfoList03"

def key(prompt):
    k = getpass.getpass(prompt).strip()
    return urllib.parse.unquote(k) if "%" in k else k  # accept Encoding or Decoding key

S = requests.Session()
LOG = []

def call(tag, url, key_, params, fmt="json"):
    p = {"serviceKey": key_, "pageNo": 1, "numOfRows": 10, **params}
    if fmt == "json": p["type"] = "json"
    rec = {"tag": tag, "endpoint": url.rsplit("/", 1)[-1], "params": {k: v for k, v in p.items() if k != "serviceKey"}}
    try:
        r = S.get(url, params=p, timeout=(10, 60)); rec["http"] = r.status_code
        if fmt == "json":
            try:
                d = r.json(); b = d.get("body", {}); rec["result_code"] = d.get("header", {}).get("resultCode")
                items = b.get("items") or []
                items = [i.get("item", i) if isinstance(i, dict) else i for i in items] if isinstance(items, list) else []
                rec["total_count"] = b.get("totalCount"); rec["returned"] = len(items); rec["_items"] = items
            except ValueError:
                rec["result_code"] = "NON_JSON"; rec["snippet"] = r.text[:200]
        else:
            root = ET.fromstring(r.content)
            rec["result_code"] = root.findtext(".//resultCode"); rec["total_count"] = root.findtext(".//totalCount")
            its = [{e.tag: e.text for e in it} for it in root.findall(".//items/item")]
            rec["returned"] = len(its); rec["_items"] = its
    except Exception as e:  # never include URL (contains key)
        rec["error"] = type(e).__name__
    LOG.append(rec); time.sleep(DELAY)
    print(f"{len(LOG):3d} {tag:38s} total={rec.get('total_count')} ret={rec.get('returned')} code={rec.get('result_code')}", flush=True)
    return rec

def slim(rec, fields, n=5):
    rec["sample"] = [{f: (str(i.get(f))[:60] if i.get(f) is not None else None) for f in fields} for i in rec.pop("_items", [])[:n]]

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--out", required=True); a = ap.parse_args()
    k_hira = key("HIRA 성분약효정보 서비스키 (입력 내용은 표시되지 않음): ")
    k_mfds = key("식약처 서비스키 (회수/허가/낱알, 같으면 Enter=HIRA와 동일): ") or k_hira
    started = datetime.now(timezone.utc).isoformat()

    # ---- A. HIRA ingredient classification: letter-prefixed gnlNmCd
    for c in ["100101AGN", "A0056306", "A0053404", "B0207801", "C0151701", "0182401", "502200ATB", "5300A4COS"]:
        slim(call(f"A.exact:{c}", HIRA_INGR, k_hira, {"gnlNmCd": c}, "xml"), ["gnlNmCd", "gnlNm", "meftDivNo", "iqtyTxt", "unit"])
    for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
        r = call(f"A.prefix:{c}", HIRA_INGR, k_hira, {"gnlNmCd": c}, "xml")
        its = r.get("_items", []); r["all_start_with_prefix"] = all((i.get("gnlNmCd") or "").startswith(c) for i in its) if its else None
        slim(r, ["gnlNmCd", "gnlNm", "meftDivNo"], 3)
    slim(call("A.prefix:lower_a", HIRA_INGR, k_hira, {"gnlNmCd": "a"}, "xml"), ["gnlNmCd"], 2)

    # ---- B. Recall: 1,000 cap vs disclosure window
    lst = RECALL + "/getMdcinRtrvlSleStpgelList05"
    slim(call("B.list.unfiltered", lst, k_mfds, {"numOfRows": 1}), ["ITEM_SEQ", "RECALL_COMMAND_DATE"])
    slim(call("B.list.page3_of_500", lst, k_mfds, {"numOfRows": 500, "pageNo": 3}), ["ITEM_SEQ", "RECALL_COMMAND_DATE"], 3)
    for name in ["발사르탄", "라니티딘", "메트포르민", "니자티딘"]:
        r = call(f"B.list.Prduct:{name}", lst, k_mfds, {"Prduct": name, "numOfRows": 100})
        ds = sorted(i.get("RECALL_COMMAND_DATE") or "" for i in r.get("_items", []))
        r["date_min"], r["date_max"] = (ds[0], ds[-1]) if ds else (None, None); slim(r, ["ITEM_SEQ", "PRDUCT", "RECALL_COMMAND_DATE"], 3)
    for bz in ["1108100102", "1188102477", "1348500111", "5058174985", "2088125623"]:
        r = call(f"B.list.bizrno:{bz}", lst, k_mfds, {"bizrno": bz, "numOfRows": 100})
        ds = sorted(i.get("RECALL_COMMAND_DATE") or "" for i in r.get("_items", []))
        r["date_min"], r["date_max"] = (ds[0], ds[-1]) if ds else (None, None); slim(r, ["ITEM_SEQ", "RECALL_COMMAND_DATE"], 3)
    slim(call("B.detail.unfiltered", RECALL + "/getMdcinRtrvlSleStpgeItem05", k_mfds, {"numOfRows": 1}), ["ITEM_SEQ", "RECALL_COMMAND_DATE", "OPEN_END_DATE"])
    slim(call("B.etc_list.unfiltered", RECALL + "/getMdcinRtrvlSleStpgelEtcList05", k_mfds, {"numOfRows": 1}), ["ITEM_SEQ", "RTRVL_CMMND_DT"])

    # ---- C. Permit scope: pill-only and ingredient-only ITEM_SEQ
    for s in ["200808877", "199000215", "200000912", "200800602", "201403375"]:  # pill-only
        slim(call(f"C.permit_detail.item_seq:{s}", PERMIT + "/getDrugPrdtPrmsnDtlInq08", k_mfds, {"item_seq": s}), ["ITEM_SEQ", "ITEM_NAME", "CANCEL_NAME", "CANCEL_DATE"])
        slim(call(f"C.permit_list.prdlst:{s}", PERMIT + "/getDrugPrdtPrmsnInq08", k_mfds, {"prdlst_Stdr_code": s}), ["ITEM_SEQ", "CANCEL_NAME"])
    for s in ["195700032", "200504548", "202400082"]:  # ingredient-only (생약/원료)
        slim(call(f"C.permit_detail.item_seq:{s}", PERMIT + "/getDrugPrdtPrmsnDtlInq08", k_mfds, {"item_seq": s}), ["ITEM_SEQ", "ITEM_NAME", "MAKE_MATERIAL_FLAG", "CANCEL_NAME"])
    slim(call("C.pill.item_seq:200808877", PILL, k_mfds, {"item_seq": "200808877"}), ["ITEM_SEQ", "ITEM_NAME", "CHANGE_DATE"])
    slim(call("C.permit_list.unfiltered_total", PERMIT + "/getDrugPrdtPrmsnInq08", k_mfds, {"numOfRows": 1}), ["ITEM_SEQ"])

    for r in LOG: r.pop("_items", None)
    out = {"probe": "p0c-20261126", "started_utc": started, "finished_utc": datetime.now(timezone.utc).isoformat(),
           "calls": len(LOG), "delay_s": DELAY, "results": LOG}
    with open(a.out, "w", encoding="utf-8") as f: json.dump(out, f, ensure_ascii=False, indent=1)
    print("saved", a.out, "calls", len(LOG))

if __name__ == "__main__":
    main()

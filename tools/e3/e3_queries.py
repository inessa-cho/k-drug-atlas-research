#!/usr/bin/env python3
"""E3 query drafts: silver (template, 450) and gold candidate targets (150, for Claude-written drafts reviewed by the user).

  python3 -I e3_queries.py --root <dir with the 4 source runs> --out <dir> [--seed 20261129]

Writes silver_queries.jsonl and gold_candidates.jsonl (+ gold_candidates.txt: evidence excerpts to write questions from).
Every answerable query carries targets {item_seqs, cats} (or {texts} for DUR / recall) from which e3_build.py derives
graded qrels. Unanswerable queries ask for information package inserts do not contain (price, purchase, stock, ...),
or name substances verified absent from every corpus text and product name.
"""
from __future__ import annotations

import argparse
import json
import os
import collections
import random
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import e3_lib as L  # noqa: E402

KO = {
    "efficacy": ["{n}은(는) 어떤 약인가요?", "{n} 효능 효과", "{n}은(는) 무엇을 치료하는 약인가요?"],
    "dosage": ["{n} 용법 용량", "{n} 하루에 몇 번 먹어야 하나요?", "{n} 복용 방법"],
    "adverse": ["{n} 부작용", "{n} 이상반응 알려주세요", "{n} 먹고 나타날 수 있는 부작용"],
    "contraindication": ["{n} 복용하면 안 되는 사람", "{n} 금기 사항"],
    "pregnancy": ["임신 중에 {n} 먹어도 되나요?", "수유 중 {n} 복용"],
    "pediatric": ["어린이가 {n} 먹어도 되나요?", "{n} 소아 투여"],
    "elderly": ["노인이 {n} 복용할 때 주의할 점", "{n} 고령자 투여"],
    "interaction": ["{n} 같이 먹으면 안 되는 약", "{n} 약물 상호작용"],
    "ingredient": ["{i} 부작용", "{i} 성분 약 복용 시 주의사항", "{i} 효능"],
    "dur_pair": ["{a}와(과) {b} 같이 복용해도 되나요?", "{a} {b} 병용"],
    "recall": ["{n} 회수 이유", "{n} 왜 회수됐나요?"],
    "plain_storage": ["{n} 보관은 어떻게 하나요?"], "plain_caution": ["{n} 먹기 전에 알아야 할 것"],
    "plain_dosage": ["{n} 어떻게 먹어요?"], "plain_adverse": ["{n} 먹고 이상한 증상이 생기면?"],
    "plain_efficacy": ["{n} 어디에 좋아요?"],
}
EN = {
    "efficacy": ["What is {e} used for?", "{e} indications"], "dosage": ["{e} dosage", "How should I take {e}?"],
    "adverse": ["{e} side effects", "adverse reactions of {e}"], "contraindication": ["Who should not take {e}?"],
    "pregnancy": ["Can I take {e} during pregnancy?"], "interaction": ["{e} drug interactions"], "recall": ["Why was {e} recalled?"],
}
ING_CAT = {"부작용": "adverse", "주의사항": "caution", "효능": "efficacy"}
UNANS_KO = ["{n} 가격은 얼마인가요?", "{n} 어느 약국에서 살 수 있나요?", "{n} 제조사 주가", "{n} 해외 직구 가능한가요?",
            "{n} 출시 연도와 광고 모델", "{n} 1통에 몇 원이에요?"]
UNANS_EN = ["How much does {e} cost?", "Where can I buy {e} online?"]
ABSENT_CANDIDATES = [("zuranolone", "주라놀론"), ("viloxazine", "빌록사진"), ("lecanemab", "레카네맙"), ("aducanumab", "아두카누맙"),
                     ("sotagliflozin", "소타글리플로진"), ("lumateperone", "루마테페론"), ("fezolinetant", "페졸리네탄트"),
                     ("daridorexant", "다리도렉산트"), ("trofinetide", "트로피네타이드"), ("omaveloxolone", "오마벨록솔론"),
                     ("vonoprazan", "보노프라잔"), ("esketamine", "에스케타민")]   # kept only if BOTH names are absent from the corpus
PLAIN_CAT = {"plain_storage": "storage", "plain_caution": "caution", "plain_dosage": "dosage", "plain_adverse": "adverse", "plain_efficacy": "efficacy"}

SILVER_PLAN = {"efficacy": 50, "dosage": 50, "adverse": 50, "contraindication": 20, "pregnancy": 15, "pediatric": 8, "elderly": 7,
               "interaction": 40, "ingredient": 40, "dur_pair": 40, "recall": 40, "plain": 45, "unanswerable": 45}
GOLD_PLAN = {"efficacy": 15, "dosage": 15, "adverse": 15, "contraindication": 8, "pregnancy": 6, "pediatric": 3, "elderly": 3,
             "interaction": 15, "ingredient": 12, "dur_pair": 12, "recall": 12, "plain": 19, "unanswerable": 15}
EN_SHARE = 0.26   # per type with English templates; overall ~20 % because some types are Korean-only


# ---------------------------------------------------------------- v2: dosage-form aware wording
VERB = {  # can / do (conditional) / how / freq / noun (…하다) / after
    "oral": ("먹어도 되나요", "먹으면", "어떻게 먹나요", "하루에 몇 번 먹나요", "복용", "먹고 나서"),
    "injection": ("맞아도 되나요", "맞으면", "어떻게 투여하나요", "얼마나 자주 투여하나요", "투여", "맞은 뒤"),
    "topical": ("발라도 되나요", "바르면", "어떻게 바르나요", "하루에 몇 번 바르나요", "사용", "바른 뒤"),
    "patch": ("붙여도 되나요", "붙이면", "어떻게 붙이나요", "하루에 몇 번 붙이나요", "사용", "붙인 뒤"),
    "eye": ("점안해도 되나요", "점안하면", "어떻게 점안하나요", "하루에 몇 번 점안하나요", "사용", "점안한 뒤"),
    "nasal": ("코에 뿌려도 되나요", "코에 뿌리면", "어떻게 뿌리나요", "하루에 몇 번 뿌리나요", "사용", "뿌린 뒤"),
    "inhal": ("흡입해도 되나요", "흡입하면", "어떻게 흡입하나요", "하루에 몇 번 흡입하나요", "사용", "흡입한 뒤"),
    "other": ("사용해도 되나요", "사용하면", "어떻게 사용하나요", "얼마나 자주 사용하나요", "사용", "사용한 뒤"),
}
VERB_EN = {"oral": ("take", "taking", "How should I take {e}?"), "injection": ("receive", "receiving", "How is {e} administered?"),
           "topical": ("apply", "applying", "How should I apply {e}?"), "patch": ("use", "using", "How should I apply {e}?"),
           "eye": ("use", "using", "How should I use {e} in the eye?"), "nasal": ("use", "using", "How should I use {e} nasal spray?"),
           "inhal": ("use", "using", "How should I inhale {e}?"), "other": ("use", "using", "How should I use {e}?")}


def vkey(form: str) -> str:
    return "oral" if form in ("oral_solid", "oral_liquid") else form if form in VERB else "other"


DIGIT_BATCHIM = {"0": True, "1": True, "2": False, "3": True, "4": False, "5": False, "6": True, "7": True, "8": True, "9": False}


def has_batchim(word: str):
    """Final consonant of the last spoken syllable (parenthesised text is spoken, closing marks are not)."""
    t = re.sub(r"[)\]\s.,'%/+\-]+$", "", word or "")
    if not t:
        return None
    c = t[-1]
    if "가" <= c <= "힣":
        return (ord(c) - 0xAC00) % 28 != 0
    if c.isdigit():
        return DIGIT_BATCHIM[c]
    if re.search(r"(mg|g|ml|mL|㎎|IU)$", t, re.I):
        return True
    return None


def josa(word, pair):            # pair = ("은", "는") etc.
    b = has_batchim(word)
    return pair[0] if b else pair[1] if b is False else f"{pair[0]}({pair[1]})"


KO2 = {
    "efficacy": ["{n}{eun} 어떤 약인가요?", "{n} 효능 효과", "{n}{eun} 어디에 쓰는 약인가요?"],
    "dosage": ["{n} 용법 용량", "{n}{eun} {freq}?", "{n}{eun} {how}?"],
    "adverse": ["{n} 부작용", "{n} 이상반응 알려주세요", "{n} {after} 나타날 수 있는 부작용"],
    "contraindication": ["{n}{eul} {noun}하면 안 되는 사람은?", "{n} 금기 사항"],
    "pregnancy": ["임신 중에 {n}{eul} {can}?", "수유 중에 {n}{eul} {can}?"],
    "pediatric": ["어린이에게 {n}{eul} {noun}해도 되나요?", "{n} 소아 투여"],
    "elderly": ["노인이 {n}{eul} {noun}할 때 주의할 점", "{n} 고령자 투여"],
    "interaction": ["{n}{gwa} 함께 {noun}하면 안 되는 약", "{n} 약물 상호작용"],
    "plain_storage": ["{n}{eun} 어떻게 보관하나요?"], "plain_caution": ["{n}{eul} {noun}하기 전에 알아야 할 것"],
    "plain_dosage": ["{n}{eun} {how}?"], "plain_adverse": ["{n} {after} 이상한 증상이 생기면?"],
    "plain_efficacy": ["{n}{eun} 어디에 좋아요?"],
}
EN2 = {"efficacy": ["What is {e} used for?", "{e} indications"], "dosage": ["{e} dosage", "{how}"],
       "adverse": ["{e} side effects", "adverse reactions of {e}"], "contraindication": ["Who should not {v} {e}?"],
       "pregnancy": ["Can I {v} {e} during pregnancy?"], "interaction": ["{e} drug interactions"]}


def render_v2(q: dict, D, seed: int) -> None:
    """Re-word a silver query for the target's dosage form (selection unchanged; v1 text kept in text_v1)."""
    r = random.Random(f"{seed}:{q['qid']}")
    q["text_v1"] = q["text"]
    t, tg = q["type"], q["targets"] or {}
    if t in ("recall",) or (t == "unanswerable" and q.get("template") == "absent_substance"):
        q["form"] = D.products[tg["item_seqs"][0]]["form"] if tg.get("item_seqs") else None
        return
    if t == "unanswerable":
        pr = D.products[q["about_item_seq"]]; q["form"] = pr["form"]; return
    if t == "ingredient":
        items = sorted(D.by_ingr.get(tuple(tg["ingredient_group"]), ()))
        forms = collections.Counter(vkey(D.products[s]["form"]) for s in items)
        fk = forms.most_common(1)[0][0] if forms else "other"
        q["form"] = fk
        cat = tg["cats"][0]; lab = q["ingredient"]
        tpl = {"adverse": "{i} 부작용", "efficacy": "{i} 효능", "caution": "{i} 성분 약 " + VERB[fk][4] + " 시 주의사항"}[cat]
        q["template_v2"] = tpl; q["text"] = tpl.format(i=lab); return
    if t == "dur_pair":
        a_, b_ = tg["item_seqs"]; fa, fb = vkey(D.products[a_]["form"]), vkey(D.products[b_]["form"])
        na, nb = L.short_name(D.products[a_]["name"]), L.short_name(D.products[b_]["name"])
        q["form"] = [fa, fb]
        tpl = r.choice(["{a}{gwa} {b}{eul} 같이 먹어도 되나요?" if fa == fb == "oral" else "{a}{gwa} {b}{eul} 함께 써도 되나요?", "{a} {b} 병용"])
        q["template_v2"] = tpl; q["text"] = tpl.format(a=na, b=nb, gwa=josa(na, ("과", "와")), eul=josa(nb, ("을", "를"))); return
    s0 = tg["item_seqs"][0]; pr = D.products[s0]; fk = vkey(pr["form"]); q["form"] = pr["form"]
    n = L.short_name(pr["name"]); can, do, how, freq, noun, after = VERB[fk]
    if q["lang"] == "en":
        v, _, how_en = VERB_EN[fk]
        tpl = r.choice(EN2.get(t, ["{e} information"]))
        q["template_v2"] = tpl; q["text"] = tpl.format(e=pr["eng"], v=v, how=how_en.format(e=pr["eng"])); return
    key = t if t != "plain" else "plain_" + {"storage": "storage", "caution": "caution", "dosage": "dosage", "adverse": "adverse",
                                              "efficacy": "efficacy"}[tg["cats"][0]]
    tpl = r.choice(KO2[key])
    q["template_v2"] = tpl
    q["text"] = tpl.format(n=n, eun=josa(n, ("은", "는")), eul=josa(n, ("을", "를")), gwa=josa(n, ("과", "와")), can=can, do=do, how=how,
                           freq=freq, noun=noun, after=after)


def ascii_name(e):
    return bool(e) and bool(re.fullmatch(r"[A-Za-z0-9 .,%()/+\-'&]+", e)) and len(e) <= 60


def pick_products(D, cat, rng, used, n, easy=False, need_eng=False):
    """Products that have inputs in `cat` (and an easy-language document when easy=True), one query per product."""
    pool = []
    for s, cats in D.pcat.items():
        if s in used or cat not in cats or s not in D.products:
            continue
        pr = D.products[s]
        nm = L.short_name(pr["name"] or "")
        if not nm or len(nm) > 40:
            continue
        if easy and not any(dt.startswith("easy:") for v in cats[cat] for dt in D.inputs[v]["doc_types"]):
            continue
        if need_eng and not ascii_name(pr["eng"]):
            continue
        pool.append(s)
    pool.sort()
    rng.shuffle(pool)
    out = pool[:n]
    used.update(out)
    return out


def main() -> int:
    ap = argparse.ArgumentParser(); ap.add_argument("--root", required=True); ap.add_argument("--out", required=True)
    ap.add_argument("--seed", type=int, default=20261129)
    ap.add_argument("--v2", action="store_true", help="dosage-form aware wording (selection identical to v1)")
    a = ap.parse_args()
    D = L.Data(a.root)
    rng = random.Random(a.seed)
    os.makedirs(a.out, exist_ok=True)
    used: set[str] = set()
    absent_used: set = set()
    blob = None

    def corpus_blob():
        nonlocal blob
        if blob is None:
            blob = "\n".join(i["text"] for i in D.inputs.values()).lower() + "\n" + \
                   "\n".join(f"{p['name']} {p['eng']}" for p in D.products.values()).lower()
        return blob

    def make(plan, source, start):
        Q, k = [], start
        n_en_target = {t: round(c * EN_SHARE) for t, c in plan.items()}
        for t, cnt in plan.items():
            if t in ("efficacy", "dosage", "adverse", "contraindication", "pregnancy", "pediatric", "elderly", "interaction"):
                n_en = n_en_target[t] if t in EN else 0
                for j, s in enumerate(pick_products(D, t, rng, used, n_en, need_eng=True) + pick_products(D, t, rng, used, cnt - n_en)):
                    pr = D.products[s]; en = j < n_en
                    tpl = rng.choice(EN[t] if en else KO[t])
                    Q.append({"type": t, "lang": "en" if en else "ko", "template": tpl, "text": tpl.format(n=L.short_name(pr["name"]), e=pr["eng"]),
                              "targets": {"item_seqs": [s], "cats": [t]}})
            elif t == "plain":
                keys = sorted(PLAIN_CAT)
                for j in range(cnt):
                    key = keys[j % len(keys)]; cat = PLAIN_CAT[key]
                    ss = pick_products(D, cat, rng, used, 1, easy=True)
                    if not ss:
                        continue
                    tpl = rng.choice(KO[key])
                    Q.append({"type": "plain", "lang": "ko", "template": tpl, "text": tpl.format(n=L.short_name(D.products[ss[0]]["name"])),
                              "targets": {"item_seqs": ss, "cats": [cat], "prefer_easy": True}})
            elif t == "ingredient":
                groups = sorted(g for g, items in D.by_ingr.items() if len(g) == 1 and len(items) >= 3)
                rng.shuffle(groups)
                for g in groups:
                    if sum(1 for q in Q if q["type"] == "ingredient") >= cnt:
                        break
                    items = sorted(D.by_ingr[g])
                    label = next((D.products[s]["main_labels"][0] for s in items if D.products[s]["main_labels"]), None)
                    if not label or len(label) > 20 or any(q.get("ingredient") == label for q in Q):
                        continue
                    tpl = rng.choice(KO["ingredient"]); cat = next(v for kk, v in ING_CAT.items() if kk in tpl)
                    if not any(cat in D.pcat.get(s, {}) for s in items):
                        continue
                    Q.append({"type": "ingredient", "lang": "ko", "template": tpl, "text": tpl.format(i=label), "ingredient": label,
                              "targets": {"ingredient_group": list(g), "cats": [cat]}})
            elif t == "dur_pair":
                pairs = [p for p in D.dur_pairs if p["item_a"] in D.products and p["item_b"] in D.products and p.get("prohbt_contents")
                         and any(c.strip() in D.text_inputs for c in p["prohbt_contents"])]
                pairs.sort(key=lambda p: (p["item_a"], p["item_b"])); rng.shuffle(pairs)
                for p in pairs:
                    if sum(1 for q in Q if q["type"] == "dur_pair") >= cnt:
                        break
                    if p["item_a"] in used or p["item_b"] in used:
                        continue
                    na, nb = L.short_name(D.products[p["item_a"]]["name"]), L.short_name(D.products[p["item_b"]]["name"])
                    if len(na) > 30 or len(nb) > 30:
                        continue
                    used.update([p["item_a"], p["item_b"]])
                    texts = sorted({v for c in p["prohbt_contents"] for v in D.text_inputs.get(c.strip(), ())})
                    tpl = rng.choice(KO["dur_pair"])
                    Q.append({"type": "dur_pair", "lang": "ko", "template": tpl, "text": tpl.format(a=na, b=nb),
                              "targets": {"item_seqs": [p["item_a"], p["item_b"]], "texts": texts, "cats": ["dur_pair"],
                                          "grade1_cats": ["interaction"], "dur_rule_ids": p["rule_ids"]}})
            elif t == "recall":
                rows = [r for r in D.recalls if r.get("item_seq") in D.products and r.get("reason") and r["reason"].strip() in D.text_inputs]
                rows.sort(key=lambda r: r["rec_uid"]); rng.shuffle(rows)
                n_en = n_en_target[t]
                for r in rows:
                    if sum(1 for q in Q if q["type"] == "recall") >= cnt:
                        break
                    if r["item_seq"] in used:
                        continue
                    pr = D.products[r["item_seq"]]; nm = L.short_name(pr["name"])
                    en = sum(1 for q in Q if q["type"] == "recall" and q["lang"] == "en") < n_en and ascii_name(pr["eng"])
                    if len(nm) > 40:
                        continue
                    used.add(r["item_seq"])
                    tpl = rng.choice(EN["recall"] if en else KO["recall"])
                    Q.append({"type": "recall", "lang": "en" if en else "ko", "template": tpl, "text": tpl.format(n=nm, e=pr["eng"]),
                              "targets": {"item_seqs": [r["item_seq"]], "texts": sorted(D.text_inputs[r["reason"].strip()]), "cats": ["recall"],
                                          "recall_rec_uid": r["rec_uid"]}})
            elif t == "unanswerable":
                n_abs = max(2, cnt // 5); absent = []
                for en_name, ko_name in ABSENT_CANDIDATES:
                    if en_name not in corpus_blob() and ko_name not in corpus_blob() and not any(x[0] == en_name for x in absent_used):
                        absent.append((en_name, ko_name))
                for j, (en_name, ko_name) in enumerate(absent[:n_abs]):
                    absent_used.add((en_name, ko_name)); en = j % 2 == 0
                    Q.append({"type": "unanswerable", "lang": "en" if en else "ko", "template": "absent_substance",
                              "text": f"{en_name} side effects" if en else f"{ko_name} 부작용", "absent_names": [en_name, ko_name],
                              "targets": None, "unanswerable_reason": "substance absent (English and Korean name) from every corpus text and product name"})
                for s in pick_products(D, "efficacy", rng, used, cnt - len(absent[:n_abs])):
                    pr = D.products[s]; en = ascii_name(pr["eng"]) and rng.random() < EN_SHARE
                    tpl = rng.choice(UNANS_EN if en else UNANS_KO)
                    Q.append({"type": "unanswerable", "lang": "en" if en else "ko", "template": tpl, "text": tpl.format(n=L.short_name(pr["name"]), e=pr["eng"]),
                              "targets": None, "about_item_seq": s, "unanswerable_reason": "package inserts do not contain this information"})
        for q in Q:
            k += 1; q["qid"] = f"{source[0].upper()}{k:04d}"; q["source"] = source
        return Q, k

    silver, _ = make(SILVER_PLAN, "silver", 0)
    if a.v2:
        for q in silver:
            render_v2(q, D, a.seed)
    with open(os.path.join(a.out, "silver_queries.jsonl"), "w") as fh:
        for q in silver:
            fh.write(json.dumps(q, ensure_ascii=False) + "\n")
    gold, _ = make(GOLD_PLAN, "gold", 0)         # targets only; Claude writes the question text from the evidence
    with open(os.path.join(a.out, "gold_candidates.jsonl"), "w") as fh, open(os.path.join(a.out, "gold_candidates.txt"), "w") as tx:
        for q in gold:
            fh.write(json.dumps(q, ensure_ascii=False) + "\n")
            tg = q["targets"]
            tx.write(f"\n### {q['qid']} type={q['type']} lang={q['lang']} template_text={q['text']}\n")
            if not tg:
                tx.write(f"  (unanswerable: {q.get('unanswerable_reason')}) about={q.get('about_item_seq')}\n"); continue
            for s in tg.get("item_seqs", [])[:2]:
                pr = D.products[s]; tx.write(f"  product {s}: {L.short_name(pr['name'])} | eng={pr['eng']} | entp={pr['entp']} | main={pr['main_labels']}\n")
            ev = list(tg.get("texts", []))
            if not ev:
                if "ingredient_group" in tg:
                    items = sorted(D.by_ingr[tuple(tg["ingredient_group"])])
                    ev = sorted({v for s in items for c in tg["cats"] for v in D.pcat.get(s, {}).get(c, ())})[:3]
                else:
                    ev = sorted({v for s in tg["item_seqs"] for c in tg["cats"] for v in D.pcat.get(s, {}).get(c, ())})
            for v in ev[:4]:
                tx.write(f"  [{v}] {D.inputs[v]['text'][:420]!r}\n")
    print(json.dumps({"silver": len(silver), "gold_candidates": len(gold),
                      "silver_by_type": {t: sum(1 for q in silver if q["type"] == t) for t in SILVER_PLAN},
                      "silver_en": sum(1 for q in silver if q["lang"] == "en"), "gold_en": sum(1 for q in gold if q["lang"] == "en"),
                      "gold_by_type": {t: sum(1 for q in gold if q["type"] == t) for t in GOLD_PLAN}}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

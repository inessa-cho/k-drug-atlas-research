# K-Drug Atlas — 정규화·데이터 통합 설계 수정안 v2 (2026-11-27)

- 상태: **설계안. 실행은 별도 승인 대상.** N-1 완료(norm-v1.0 → v1.1), N-2 승인(2026-11-27). §2 레코드 형식은 N-1 실제 구현에 맞춰 정정했다.
- 근거: `docs/data-audit/2026-11-27/P1_REPORT.md`(전체 프로파일), `SNAPSHOT_STRUCTURE.md`(논리 스냅샷 v2)
- v1(2026-11-26 `RAY_PREPROCESSING_PLAN.md` §5, `ENTITY_LINKING_PLAN.md`) 대비 변경점은 각 절에 **[v2]**로 표시한다.

## 1. 입력과 불변 원칙
- 입력은 논리 스냅샷 `k-drug-atlas-raw-20261127-v2`의 구성요소(run/shard/manifest digest)만 쓴다. **[v2]** 논리 데이터셋은 여러 run 파티션의 합집합이다(`hira_ingredient_classification` = numeric + alpha).
- 원본 레코드는 지우지도 병합하지도 않는다. 모든 정규화 레코드는 원본 1행과 1:1로 대응한다(`rec_uid`). 중복 제거, 방향 축약, 대표값 선택은 **별도 파생 뷰**에서만 한다.
- 결정론: 입력 정렬은 manifest 순서. `sort_keys`, gzip `mtime=0`. 코드 값은 문자열이며 선행 0을 보존한다.
- 실행 위치 **[v2 확정]**: Stage 3 정규화는 Marek에서 로컬 단일 프로세스로 한다(P1 실측 7분 / 1.55GB 기준으로 정규화는 약 10–15분, 2GB 이하로 예상). 산출물은 `rsm_safe_stage`로 seal하고 Parrot collect → Darek backup 한다.

## 2. 레코드 공통 형식 (`kda-norm/v1`)
```json
{"rec_uid": "sha256(dataset|raw_sha256|page|index)[:16]",
 "dataset": "dur_combination", "logical_dataset": "dur_combination",
 "natural_key": {"DUR_SEQ": "19", "ITEM_SEQ": "200000913", "MIXTURE_ITEM_SEQ": "200300639"},
 "fields": {"<원 필드명(trim)>": {"raw": "<원문>", "value": "<정규화값 또는 null>", "status": "ok|empty|nullish|parse_error|format_unexpected|not_numeric"},
            "EDI_CODE": {"raw": "645100922,645100932", "value": "645100922,645100932", "status": "ok",
                         "items": ["645100922", "645100932"], "empty_items": 0}},
 "dup_group": null,
 "_prov": {"snapshot_id": "k-drug-atlas-raw-20261127-v2", "run_id": "…", "shard": "…", "raw_path": "…",
           "raw_sha256": "…", "page": 1, "index": 37, "partition": null, "collected_at": "…",
           "source_id": "mfds-dur-item", "normalizer_version": "norm-v1", "code_version": "<git sha>"}}
```
- **[v2]** 원 필드명은 trim해서 쓴다(`"TYPE_NAME  "` → `TYPE_NAME`). 원래 키는 `_prov.raw_keys`에 남긴다.
- **[v2]** 완전 중복 행(dur_pregnancy 78, dur_dose 1, recall_drug_list 6, recall_etc_list 103, recall_etc_detail 7, hira alpha 8)도 **모두 보존**한다. 같은 내용 해시를 가진 행끼리 `dup_group`(내용 해시)으로 묶는다. P1에서 중복이 같은 페이지의 인접 행으로 나타나 API 원천 중복으로 판단했다.

## 3. 필드 정규화 규칙 (P1 실측 기반)
| 규칙 | 대상(P1) | 처리 |
|---|---|---|
| 결측 | JSON null, `""`, 공백만, `N/A` | `value=null`, `status=empty`. `"-"`는 필드별 사전으로 판단: LINE_FRONT/BACK의 `-`는 "구분선 없음" 의미값으로 보존, PROHBT_CONTENT·MNFCTUR_NO의 `-`는 nullish |
| trim·개행 | 164개 필드에서 요구됨 | `value`는 앞뒤 공백 제거 + 내부 `\r\n`→`\n`. 이름 비교키는 따로: NFKC, 개행·연속 공백 제거 |
| 날짜 | 6가지 형식 | `YYYYMMDD`, `1957April26th`, `YYYY-Month-Dth~…`(범위 → `{start,end}`), `YYYY-MM-DD`, `YYYY-MM-DD hh:mm:ss`, `YYYYMMDDhhmmss` → ISO `YYYY-MM-DD`. 실패 시 `parse_error`, 원문 보존 |
| 다값 | EDI_CODE, BAR_CODE, STD_CD(`,`), MAIN_INGR(`/`, `[Mxxxxxx]`), INGR_NAME(`\|`), MNFCTUR_NO(`, `), TYPE_CODE(`,`) | **`fields[<field>].items`** 배열(순서·중복 보존). 코드 목록은 `{code, label}` 항목. (2026-11-27 정정: 이전 판의 별도 `multi` 키는 구현되지 않았다. N-1 실제 형식이 기준) |
| 코드 접두 | PRDUCT_TYPE `[03310]혈액대용제`, CLASS_NO `[222]…` | `{code, label}` 분리 |
| 수치 | QNT, LENG_*, mxCprc, nomNm | 문자열 원값 + `Decimal` 문자열 정규화(부동소수 변환 금지) |
| HTML 내장 | permit_detail 문단 HTML(`<p> <td> <tr> <sub> <sup> <img>` + 비표준 `crcl qtc lloq …`) | 관대한 HTML 파서. sub/sup는 텍스트(`C_max` 표기 규칙)로, 표는 행 단위 텍스트로 변환. `<img>`는 `[image]` 자리표시자 |
| 의미가 다른 동명 필드 | dur_combination ITEM_PERMIT_DATE(66% 불일치) | `value`는 정규화하되 `semantic_flag="not_permit_date"`. 허가일 표준값은 permit_list/detail에서만 가져온다 |

## 4. 엔터티·관계 모델 **[v2 수정]**

### 4.1 품목 마스터
- `product(item_seq)` = 합집합 **78,438**. 속성 `present_in` 비트셋, `canonical_source`(permit_detail > permit_list > ingredient_detail > pill > recall > 기타), `product_category ∈ {finished_drug(permit_list에 있음), raw_or_herbal(ingredient_detail에만 있음, 성분 행 null), legacy_pill_only(pill에만 있음), quasi_drug_or_unknown(recall에만 있음)}`.
- 허가 상태 `permit_status`(CANCEL_NAME/DATE)와 급여 상태 `reimbursement_status`(HIRA payTpNm)는 **별도 속성**이다. 하나에서 다른 하나를 추론하지 않는다.

### 4.2 코드
| 엔터티 | 키 | 비고 |
|---|---|---|
| claim_code | EDI = mdsCd | ITEM_SEQ 1:N, 공유 0. 연결 99.99%. HIRA에만 있는 72,662개는 `in_permit=false` |
| hira_ingredient | (gnlNmCd, gnlNm, iqtyTxt, unit) | **[v2]** gnlNmCd 단독은 비고유(복합제 성분 행). 코드 수준 엔터티 `gnl_code(gnlNmCd)` + 성분 행 `gnl_component` 두 층으로 나눈다. numeric·alpha 교집합 0 → 충돌 없음 |
| material | MTRAL_CODE | M코드 |
| dur_ingredient | INGR_CODE(D) | D↔M 브리지 1,545쌍(단일제 근거). 다대다(D당 M 최대 42) |
| class | MFDS CLASS_CODE(5) ↔ HIRA meftDivNo(3) | `CLASS_CODE[1:4]` 매핑 98.1%, 미매칭은 `mapping_status=unmatched` |
| atc | permit_detail ATC_CODE | 수준(길이 1/3/4/5/7)을 속성으로. 외부 ATC CSV는 사용하지 않음 |

### 4.3 DUR 병용금기 **[v2 신규 확정]**
```
dur_combination_raw      789,716행  (방향 있음, 원본 1:1, 삭제·병합 없음)
dur_rule                 838행      (DUR_SEQ 1개 = 1행)
    rule_id, ingr_code, mixture_ingr_code, prohbt_content, remark, notification_date, type
    reverse_rule_ids[]      — 내용·고시일이 같은 역방향 규칙(P1: 모든 규칙에 존재, 항상 다른 DUR_SEQ)
    mirror_status           — exact(676) | partial(162)
dur_ingredient_edge      무방향 성분 엣지 (파생)
    key = (min(ingr), max(ingr), content_hash)  — 같은 성분쌍이라도 내용·조건이 다르면 엣지를 분리(146건)
    rule_ids[] (양방향 전부), content, remarks[], notification_dates[]
dur_product_pair_view    무방향 제품쌍 319,657 (파생, 질의 가속용)
    key = (min(item), max(item))
    evidence[] = [{rule_id, direction: "A→B"|"B→A", rec_uid}, …]  (원본 행 전체, 평균 2.5, 최대 16)
    distinct_rules (1 | 2: 4,347쌍), distinct_contents (1 | 2: 53,305쌍)
```
- 답변 생성 규칙: 제품쌍 질의는 `evidence`의 **모든 규칙과 내용을 나열**한다. 대표 규칙 하나로 줄이지 않는다. 내용이 2가지면 둘 다 근거와 함께 제시한다.
- KG 표현: `(Product)-[:HAS_DUR_INGREDIENT]->(DurIngredient)-[:CONTRAINDICATED_WITH {rule_ids, content, …}]-(DurIngredient)`. 무방향 엣지는 근거를 보존하는 범위에서 유효하다(성분 규칙 수준 완전 대칭 확인).
- 단일 품목 DUR(임부·연령·노인·용량·기간·분할·효능군중복)은 `dur_item_flag`에 둔다. 자연키에 조건 텍스트(PROHBT_CONTENT, REMARK, MIX_INGR)를 포함한다. 그래도 남는 완전 중복은 `dup_group`으로 표시한다.

### 4.4 회수
- 기준 테이블은 **detail**이다(list는 recall_etc 43% 중복으로 사건 단위가 아님).
- `recall_event` 키 = (ITEM_SEQ, RECALL_COMMAND_DATE | RTRVL_CMMND_DT, MNFCTUR_NO 집합, RTRVL_RESN). 여전히 남는 충돌(drug 1건, etc 50건)은 `dup_group`이다.
- 제품 연결: ITEM_SEQ(55%) + STD_CD↔바코드(66%). `product_domain` 추정. `coverage_note`(3년 공개기간, 미확정).

## 5. 문서 추출·청킹 (Stage 7) **[v2 수치 반영]**
- 대상: permit_detail EE/UD/NB/PN 142,902문서, 495.0M자. easy_drug 7필드, 4.55M자.
- 단위: DOC → SECTION → ARTICLE → PARAGRAPH 구조를 보존한다. ARTICLE 경계를 우선하고 1,000자 상한으로 자르면 **약 92.4만 청크**(NB가 74.6%)이고, easy_drug는 2.8만 청크다.
- 청크 ID = `sha256(rec_uid | doc_type | article_path | chunk_no)[:16]`. 표는 별도 청크 타입 `table`(123개 문단)로 둔다.
- 실행: 단일 코어 추정 약 2–4분 → 로컬로 충분하다. **Ray는 이후 임베딩·검색 실험·파라미터 탐색에서 사용**한다(사용자 방침).

## 6. 단계와 승인 단위
| 단계 | 내용 | 위치 | 예상 | 산출 run |
|---|---|---|---|---|
| N-1 | Stage 3 정규화(§2–3) 22 데이터셋 → JSONL.gz | Marek 로컬 | 10–15분, 출력 약 1GB | `…-normalize-01` |
| N-2 | 엔터티·코드 테이블(§4.1–4.2) + 연결 보고 | Parrot 로컬(sqlite) | 수 분 | `…-er-01` |
| N-3 | DUR 모델(§4.3), 회수 모델(§4.4) | Parrot 로컬 | 수 분 | `…-dur-01` |
| N-4 | 통합 품목 뷰 + KG 노드·엣지 | Parrot | 수 분 | `…-kg-01` |
| N-5 | 문서 추출·청킹(§5) | Marek 또는 Parrot | 수 분 | `…-chunks-01` |

- 각 단계의 작업 상태는 `kda_state`(job/event)로 기록한다 → `kda jobs/progress/logs`로 조회할 수 있고, 이후 PPR notifier도 같은 이벤트를 재사용한다.
- 모든 산출물은 `rsm_safe_stage`(seal 전 SHA-256 검증)로 저장한다.

## 7. 남은 조사(정규화 전 결정 불필요, 병행 가능)
1. 성분약효정보 alpha 코드(`A99999AAA`, 4,725종)의 실제 사용처. 약가와 직접 연결 0이므로 permit/pill의 성분 집합으로 간접 연결할 수 있는지 조사.
2. 약가 8자리 과거 gnlNmCd(1,474종)의 의미. 공식 문서가 없으므로 원값만 보존.
3. dur_combination `ITEM_PERMIT_DATE`의 실제 의미(성분 규칙 기준일 등).
4. easy_drug itemSeq 다중 행(13품목) — 문서 버전 차이 여부.

# K-Drug Atlas — ENTITY_LINKING_PLAN

원칙: **필드명이 같거나 비슷해도 같은 식별자로 가정하지 않는다.** 모든 연결은 실측 coverage, 카디널리티, 충돌 검사를 통과한 뒤에만 확정 링크(`link_status=verified`)로 승격한다. 아래 수치는 2026-11-26 프로파일 결과(permit_detail·dur_combination은 표본)다. 원자료는 `machine/schema_profile.json`의 `links`에 있다.

## 1. 엔터티 유형

| 엔터티 | 식별자 | 출처 | 비고 |
|---|---|---|---|
| Product (품목) | `ITEM_SEQ` (9자리, 허가연도 4자리 + 일련번호) | MFDS 전 데이터셋 | 허가 단위. 포장·규격보다 상위 |
| ClaimCode (급여 제품코드) | `EDI_CODE`(MFDS) ≈ `mdsCd`(HIRA) | permit_*, dur_product, pill, HIRA price | 품목 1 : 코드 N |
| Barcode (GTIN) | `BAR_CODE`, `STD_CD` (13자리, 880…) | permit_detail, dur_product, pill, recall | 포장 단위 |
| Material (MFDS 원료) | `MTRAL_CODE` / `[Mxxxxxx]` | ingredient_detail, permit_detail, DUR MAIN_INGR | 염·수화물 단위까지 구분 |
| DurIngredient | `INGR_CODE` / `[Dxxxxxx]` | DUR 9종 | DUR 규칙 단위 성분(염 통합 가능성) |
| HiraIngredient (주성분) | `gnlNmCd` (`NNNNNNAAA` 또는 비표준) | HIRA 3종, 참조 CSV | 성분 + 함량 + 제형 단위 |
| TherapeuticClass | MFDS `CLASS_CODE`(5) / `CLASS_NO`([3] 또는 5) / HIRA `meftDivNo`(3) / `PRDUCT_TYPE` | 다수 | 약효분류 |
| ATC | `ATC_CODE` | permit_detail, 참조 CSV(제한) | 1–5수준 혼재 |
| Company | `BIZRNO`(10), `ENTP_SEQ`, `ENTP_NO`, `ENTRPS_PRMISN_NO`, 업체명 | 다수 | 사업자 ↔ 업허가번호 다대다 가능 |
| DurRule | `DUR_SEQ` + TYPE | DUR | 규칙 ID. 제품쌍과 분리 |
| RecallEvent | 복합키(§4.6) | recall | 사건 단위 |

## 2. 실측 연결 결과

### 2.1 ITEM_SEQ

| 소스 → permit_list | 매칭 |
|---|---|
| dur_* 9종, easy_drug, dur_product, permit_detail(표본), MIXTURE_ITEM_SEQ(표본) | **100%** |
| ingredient_detail | 42,160 / 74,012 (**57.0%**) |
| pill_identification | 21,923 / 25,504 (86.0%). 미매칭 3,581개는 ingredient_detail에도 없음 |
| recall_drug_* | 484 / 880 (55.0%) |
| recall_etc_* | 0 / 134 (의약외품 등 별도 체계) |

역방향 (permit_list가 다른 데이터셋에 포함되는 비율): ingredient_detail 98.7%, dur_product 55.0%, pill 51.3%, easy_drug 11.1%.

→ permit_list는 마스터가 아니다. **품목 마스터 = ⋃(permit_list, permit_detail, ingredient_detail, pill, recall_drug, DUR, easy_drug)의 ITEM_SEQ**로 만들고, 레코드마다 `present_in` 비트셋과 `canonical_source`(우선순위 permit_detail > permit_list > ingredient_detail > pill > 기타)를 기록한다. permit_list에 없는 ITEM_SEQ 31,852개(ingredient_detail)와 3,581개(pill)의 성격(취소·생약·의약외품·신규 등)은 Stage 2에서 분류한다.

### 2.2 EDI_CODE ↔ mdsCd

| 방향 | 결과 |
|---|---|
| permit_list EDI → HIRA price mdsCd | 21,700 / 21,703 (**99.99%**) |
| dur_product EDI → mdsCd | 17,141 / 17,141 (100%) |
| permit_detail(표본) EDI → mdsCd | 1,162 / 1,162 (100%) |
| HIRA mdsCd → permit_list EDI | 21,700 / 94,362 (23.0%) |
| herbal mdsCd → permit EDI, → price mdsCd | 0%, 0% (별도 코드 공간) |
| 참조 CSV 제품코드 → HIRA mdsCd / permit EDI | 100% / 96.7% (연결 가능성 평가만. 병합하지 않음) |

- 카디널리티: ITEM_SEQ → EDI는 **1:N**이다(1개 19,583, 2개 610, … 최대 10개). EDI → ITEM_SEQ는 permit_list 안에서 **1:1**이다(공유 EDI 0건).
- 해석: EDI_CODE와 mdsCd는 같은 코드 공간(9자리 숫자)에서 강하게 일치한다. HIRA 쪽에만 있는 72,662개는 문자형 mdsCd(A/E/W/G/C/B…: 숫자형이 아닌 별도 체계로 추정), 삭제 품목, permit_list 밖 품목이 섞인 것으로 보인다. 별도 분류가 필요하다.
- 코드 계보: `chgBfMdsCd`/`chgAfMdsCd`로 코드 변경 그래프를 만든다. 시간 축 링크로 처리한다.

### 2.3 성분 코드 3체계

| 연결 | 결과 | 판정 |
|---|---|---|
| DUR `INGR_CODE`(D) ∩ `MTRAL_CODE`(M) | 0 / 954 | **서로 다른 체계** |
| DUR `MAIN_INGR`의 [M] → MTRAL_CODE | 71–100% (dur_elderly 71.3%, dur_pregnancy 96.3%) | 일부 M코드는 ingredient_detail에 없음 |
| permit_detail `MAIN_ITEM_INGR`+`INGR_NAME`의 [M] → MTRAL_CODE | 46.9% | `INGR_NAME`은 첨가제이므로 낮은 값이 예상됨. 주성분만 따로 재측정 필요 |
| HIRA price `gnlNmCd` → 성분분류 | 12,601 / 14,076 (89.5%) | 미매칭은 문자형 코드(§RAW C2) |
| 성분분류 `gnlNmCd` → price | 12,601 / 15,786 (79.8%) | 급여 제품이 없는 성분 포함 |
| 참조 CSV 주성분코드 → HIRA gnlNmCd | 4,491 / 4,491 (100%) | 평가만 |

- **D↔M 브리지**: 한 DUR 레코드 안에 `INGR_CODE`(D)와 `MAIN_INGR`([M]…)가 함께 있다. (D, M) 동시출현표를 만들면 D:M = 1:N(염·수화물)이 예상된다. 복합제는 N:M이다. 동시출현 빈도와 품목 수를 근거로 기록하고, 단일제(`MIX=단일`) 레코드에서만 확정 링크를 만든다.
- **M↔gnlNmCd 브리지**: 직접 코드 공유가 없다. 경로는 ITEM_SEQ → EDI = mdsCd → gnlNmCd이고, ITEM_SEQ → MTRAL_CODE 집합과 교차한다. 품목이 단일 성분일 때만 (M, gnlNmCd[:4]=성분 일련번호) 후보 링크를 만든다.

### 2.4 약효분류
- `CLASS_CODE[1:4]` ⊂ `meftDivNo`: 103/105 (98.1%). 미매칭 `260`, `390`.
- dur_product `CLASS_NO=[222]`는 3자리, pill `CLASS_NO=04210`은 5자리다. 이름이 같아도 자릿수가 다르다.
- 가설 "MFDS 5자리 = 0 + HIRA 3자리 + 0"은 전체 데이터에서 품목 단위로 검증한다(같은 품목의 CLASS_CODE와 HIRA meftDivNo 비교).

### 2.5 업체
- BIZRNO → permit_list: DUR·easy_drug·permit_detail 100%, pill 91.7%, ingredient_detail 63.0%, recall_drug 55.1%, recall_etc 3.9%.
- 동일 ITEM_SEQ의 업체명·BIZRNO는 데이터셋 간 100% 일치한다(비교 가능한 모든 쌍).
- 업체명 정규화: `(주)`, `주식회사`, `㈜` 위치 차이, 후행 공백(ENTP_NAME trim 12–215건). 1차 키는 BIZRNO, 업체명은 별칭 테이블로 둔다.

### 2.6 속성 일관성 (같은 ITEM_SEQ)

| 소스 | 품목명 일치 | 허가일 일치 | 주된 차이 |
|---|---|---|---|
| dur_age/dose/duplication/elderly/pregnancy, permit_detail, ingredient_detail, easy_drug | 99.6–100% | 100% | 개행 삽입 |
| dur_product | 99.8% | 0% (형식 차이) | 영어 서수 날짜 |
| dur_extended_release | 99.7% | 0% (형식 차이) | 영어 서수 날짜 |
| dur_combination(표본) | 100% | **23%** | 필드 의미 불일치(RAW S3) |
| pill | 99.8% | 100% | 개행 |
| recall_drug | 98.6% | — | 실제 품목명 변경 |

## 3. 프로파일링 방법 (전체 스캔 시 산출물)

각 후보 링크 `L = (src_dataset.src_field → dst_dataset.dst_field, normalizer)`마다 다음 표를 만든다.

1. **Coverage**: |src∩dst| / |src|, |src∩dst| / |dst| (양방향), 그리고 미매칭 표본 50개.
2. **Cardinality**: 매칭 쌍에서 src별 dst 수와 dst별 src 수의 분포 → 1:1 / 1:N / N:1 / N:M 판정.
3. **Code collision**: 같은 코드가 소스마다 다른 엔터티 속성(이름·업체·성분)을 가리키는 비율. 예: 같은 EDI가 permit에서는 품목 A, HIRA에서는 업체가 다른 품목.
4. **Name variance**: 매칭 쌍의 이름 비교. 원문 일치 / NFKC·공백·개행 제거 후 일치 / 괄호구 제거 후 일치 / 편집거리 ≤ k.
5. **Attribute disagreement**: 허가일, 업체, 전문·일반, 분류코드, 취소상태 ↔ 급여상태 교차표.
6. **Temporal consistency**: `CHANGE_DATE`, `NOTIFICATION_DATE`, `adtStaDd`, `CANCEL_DATE`의 선후관계 위반 수. 예: 취소 후 급여 적용 시작.
7. **Unmatched taxonomy**: 미매칭 레코드를 규칙(코드 prefix, 허가연도, CANCEL_NAME, 의약외품 키워드)으로 분류한 표.

출력: `link_profile/<link_id>.json` (수치), `link_profile/<link_id>.unmatched.jsonl` (표본). 모든 링크에 `normalizer_version`을 붙인다.

## 4. Entity Resolution 설계

### 4.1 정규화 함수 (결정론적, 버전 관리)
- `norm_code(s)`: trim, 내부 공백 제거, 대문자화, 선행 0 보존. 숫자 변환 금지.
- `split_multi(s, sep)`: 필드별 구분자 사전에 따라 분리하고, 빈 토큰을 제거하고, 순서와 중복을 보존한 원본 배열과 집합 둘 다 저장.
- `norm_name_ko(s)`: NFKC, `\r\n`/`\n` 제거, 연속 공백 축약, 전각 괄호 → 반각, `(수출용)`·`(수출명:…)` 꼬리표 분리(삭제하지 않고 별도 필드로).
- `parse_mcodes(s)`: `\[(M\d{6})\]([^/|\[]*)` → (code, label) 목록.
- `parse_date(s, fmt_hint)`: §SCHEMA 4의 형식별 파서. 실패 시 `null` + `parse_error`.

### 4.2 결정적 링크 (규칙 기반, 1단계)
| 링크 | 규칙 | 확정 조건 |
|---|---|---|
| Product ↔ Product (소스 간) | ITEM_SEQ 동일 | 업체 BIZRNO 일치 |
| Product → ClaimCode | permit_list/detail EDI_CODE 분리 | mdsCd 존재. HIRA 업체명 정규화 일치 확인(불일치는 경고) |
| ClaimCode → HiraIngredient | HIRA price의 (mdsCd, gnlNmCd) | — |
| Product → Material | ingredient_detail (ITEM_SEQ, MTRAL_CODE) | — |
| DurIngredient ↔ Material | 단일제 DUR 레코드의 (INGR_CODE, MAIN_INGR M코드) | 2개 이상 품목에서 관찰 |
| Product → Barcode | BAR_CODE/STD_CD 분리 | GTIN 체크디지트 유효 |

### 4.3 확률적 링크 (2단계, 코드가 없을 때만)
- 대상: permit_list에 없는 recall 품목, 의약외품, HIRA 문자형 mdsCd, 이름만 있는 텍스트 언급(easy_drug 상호작용 텍스트 등).
- 블로킹: (BIZRNO), (정규화 이름 앞 4자 + 제형 토큰), (성분 M코드 집합).
- 특징: 이름 문자 n-gram Jaccard, 편집거리, 업체 일치, 함량 토큰(`\d+(\.\d+)?(mg|밀리그램|g|mL)`) 일치, 제형 일치, 허가연도(ITEM_SEQ[:4]) 근접.
- 결정: 임계값 규칙으로 시작하고, 수동 라벨 300–500쌍으로 정밀도를 측정한 뒤 조정한다. **정밀도 ≥ 0.98이 아니면 자동 확정하지 않고 `candidate`로 남긴다.**
- 라이브러리: 현재 Ray venv에는 rapidfuzz가 없다. 표준 라이브러리 구현으로 시작하고, 필요하면 별도 venv 승인을 받는다.

### 4.4 출력 스키마 (링크 테이블)
```
link_id, src_entity, src_id, dst_entity, dst_id, relation,
method {exact_code|bridge|probabilistic}, evidence [ {dataset, rec_uid, field} ],
score, link_status {verified|candidate|rejected|conflict},
normalizer_version, pipeline_run_id, created_at
```
충돌(`conflict`)은 삭제하지 않고 남긴다. 어느 쪽이 맞는지는 질의 시점에 출처와 함께 제시한다.

### 4.5 DUR 관계 모델
- `dur_rule(rule_id=DUR_SEQ, type, ingr_code, mixture_ingr_code, prohbt_content, remark, notification_date)`: 성분 수준 규칙.
- `dur_pair(rule_id, item_seq, mixture_item_seq, change_date, mixture_change_date)`: 제품쌍 materialization.
- 무방향 관계 키는 `(min(item), max(item), rule_id)`로 두고, 원 방향은 속성으로 보존한다. 대칭 누락은 데이터 그대로 두고 통계만 낸다.
- 단일 품목 DUR(임부·연령·노인·용량·기간·분할·효능군중복)은 `dur_item_flag(item_seq, type, ingr_code, condition_text, …)`로 둔다.

### 4.6 회수 사건 모델
- `recall_event_key = sha256(ITEM_SEQ | RECALL_COMMAND_DATE | norm(RTRVL_RESN) | sorted(MNFCTUR_NO 토큰))`
- list ↔ detail은 위 키로 조인한다. 실패한 행은 `(ITEM_SEQ, RECALL_COMMAND_DATE, PRDUCT)`로 재시도하고 결과를 보고한다.
- 회수 사건은 품목 상태(`permit_status`)를 바꾸지 않는다. "이 품목에 회수 이력이 있다"는 사건 링크로만 표현한다.

## 5. 범위 제한
- 외부 참조 CSV(ATC 매핑)는 링크 생성 입력에서 제외한다. coverage 계산(메모리 내, 결과는 수치만)까지만 수행했다. 라이선스 확인 전에는 ATC 링크를 permit_detail `ATC_CODE`에서만 만든다.
- 임상적 동등성·대체가능성 링크(같은 ATC·같은 성분이니 대체 가능)는 만들지 않는다. `sbstPsblTpNm`(생동성 등)은 HIRA가 제공한 속성 그대로만 노출한다.

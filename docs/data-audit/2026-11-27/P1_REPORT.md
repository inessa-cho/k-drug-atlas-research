# K-Drug Atlas — P1 전체 프로파일링 보고 (2026-11-27)

- job / rsm run: `k-drug-atlas-20261127-p1-profile-02` (COMPLETE, Parrot 확정 + Darek 백업 + verify ok)
- 입력: 논리 스냅샷 `k-drug-atlas-raw-20261127-v2` — 22개 물리 데이터셋, 2,454파일, 1,253,151레코드(Marek 작업 사본, 파싱 전 파일마다 SHA-256 재검증 → **불일치 0**)
- 코드: `tools/p1/profile_p1.py`(stdlib), 상태 `tools/kda/kda_state.py`. 실행 위치 Marek, 단일 프로세스, Ray·pyarrow·pandas 미사용.
- 결과 원본: `machine/p1_profile.json`(297KB), `machine/resource_samples.txt`(5초 간격 ps 샘플)
- 원본 데이터 변경 없음. 정규화·통합·임베딩 미실행.

## 0. 실행 기록과 자원 사용
| 항목 | `-01` (실패) | **`-02` (성공)** |
|---|---|---|
| 시작–종료(KST) | 00:56:17 – 01:03:31 | 01:04:21 – 01:11:32 |
| 결과 | 모든 데이터셋 처리 후 **결과 JSON 쓰기에서 실패**: `TypeError`(새 통계 `mix_flags`의 tuple 키). kda에 `failed` / `TypeError`로 정상 표시됨 | 성공(exit 0) |
| 조치 | — | 키를 문자열로 바꾸고, 결과 저장 전에 모든 키를 재귀적으로 안전화하는 `jsonable()`을 추가 |
| 소요(wall) | 7분 14초 | **430.9초(7분 11초)** |
| CPU | ps 평균 99.9% | user **426.5s** + sys 3.5s → **단일 코어 이용률 0.998**(Marek 4스레드 중 1개) |
| 최대 메모리 | 약 1.55GB | **peak RSS 1,554MB**(ps 최대 1,414MB). major page fault 0, 스왑 사용 없음 |
| 노드 부하 | — | load1 최대 1.25. 다른 작업 영향 없음(`nice -n 10`) |

데이터셋별 소요(초) / 누적 peak RSS:
| 데이터셋 | 레코드 | 초 | MB/s | RSS |
|---|---:|---:|---:|---:|
| dur_combination | 789,716 | **257.1** | 4.8 | 1,380MB (pair 집합 보유) |
| permit_detail | 42,719 | **105.4** | 22.3 | 1,554MB (99MB 페이지 `json.load`) |
| ingredient_detail | 125,592 | 13.4 | 3.8 | |
| hira_drug_price | 94,362 | 11.6 | 3.3 | |
| permit_list | 42,719 | 7.2 | | |
| 나머지 17개 | 158,043 | 합계 약 21 | | |

- 병목은 레코드 단위 필드 통계(필드마다 정규식 9개)다. I/O는 병목이 아니다(permit_detail 22MB/s).
- 전체 프로파일을 Ray로 나누면 이론상 Marek 2–4코어로 약 2–3분이 가능하다. 그러나 7분짜리 일회성 작업이므로 **분산은 불필요**하다고 판단한다.

## 1. 데이터셋 품질 요약
| 데이터셋 | 레코드 | 완전 중복 | 스키마 변종 | 확정 키 | 비고 |
|---|---:|---:|---:|---|---|
| permit_list | 42,719 | 0 | 1 | ITEM_SEQ (=PRDLST_STDR_CODE) | EDI_CODE 결측 52.2%, CANCEL_DATE 82.4% |
| permit_detail | 42,719 | 0 | 1 | ITEM_SEQ | permit_list와 ITEM_SEQ·EDI 집합 **완전 일치** |
| ingredient_detail | 125,592 | 0 | 1 | (ITEM_SEQ, TAMT_SEQ, MTRAL_SN) 고유 | null 성분 행 31,883 |
| easy_drug | 4,744 | 0 | 1 | 없음 — itemSeq 13개가 최대 3행 | 같은 품목의 다른 문서 버전으로 추정 |
| dur_product | 23,505 | 0 | 1 | ITEM_SEQ | 키 `"TYPE_NAME  "` |
| dur_elderly / dur_extended_release | 2,298 / 2,195 | 0 | 1 | ITEM_SEQ | |
| dur_age | 2,741 | 0 | 1 | (ITEM_SEQ, INGR_CODE, PROHBT_CONTENT, REMARK)도 8건 중복 | 조건 텍스트가 키의 일부 |
| dur_dose | 6,407 | **1** | 1 | 위 5필드 조합 1건 중복 | |
| dur_duration | 526 | 0 | 1 | (ITEM_SEQ, INGR_CODE, MIX_INGR, REMARK) 고유 | PROHBT_CONTENT 100% null |
| dur_pregnancy | 16,105 | **78** | 1 | 5필드 조합 78건 중복 = 완전 중복과 같음 | 중복이 **같은 페이지 안의 인접 행**(예: page 21 idx 172/176) → 페이지 밀림이 아니라 API 원천 중복 |
| dur_duplication | 7,095 | 0 | 1 | (DUR_SEQ, ITEM_SEQ, INGR_CODE) 3건 중복 | |
| dur_combination | 789,716 | 0 | 1 | (DUR_SEQ, ITEM, MIX_ITEM) **3,480건 중복(최대 4)** | §3 |
| pill_identification | 25,521 | 0 | 1 | ITEM_IMAGE(대리), ITEM_SEQ 10개가 최대 7행 | 낱알 이미지 변형 |
| recall_drug_list / detail | 1,000 / 1,000 | 6 / 0 | 1 | (ITEM_SEQ, RECALL_COMMAND_DATE, MNFCTUR_NO, RTRVL_RESN) 1건 중복 | |
| recall_etc_list / detail | 237 / 237 | **103** / 7 | 1 | list는 43% 중복 → list는 사건 단위가 아님 | detail을 기준 테이블로 사용 |
| hira_drug_price | 94,362 | 0 | **90** | mdsCd | XML 요소 누락형 스키마 |
| hira_herbal_drug_price | 3,522 | 0 | 3 | mdsCd | |
| hira_ingredient_classification (numeric) | 27,962 | 0 | 5 | (gnlNmCd, gnlNm, iqtyTxt, unit) 고유 | gnlNmCd 단독은 최대 42행(복합 성분) |
| hira_ingredient_classification_alpha | 32,948 | **8** | 3 | 위 4필드 조합 8건 중복 | 코드 형식 `A99999AAA`, 4,725종 |

## 2. permit_detail 내장 문서 (전체)
| 문서 | 보유 | 파싱 실패 | 문자수 합계 | p50 / p90 / p99 / max | ARTICLE p50/max | 표 포함 문단 | 청크 추정* |
|---|---:|---:|---:|---|---|---:|---:|
| EE 효능효과 | 42,718 | **0** | 7.6M | 82 / 433 / 1,197 / 3,653 | 1 / 17 | 0 | 71,328 |
| UD 용법용량 | 42,718 | **0** | 31.3M | 353 / 1,798 / 4,179 / 17,962 | 1 / 37 | 5 | 101,188 |
| NB 사용상의주의사항 | 42,718 | **0** | **403.8M** | 6,137 / 23,492 / 40,880 / 281,487 | 10 / 67 | 102 | **689,342** |
| PN 주의사항(전문가) | 14,748 | **0** | 52.3M | 1,361 / 9,532 / 26,131 / 118,809 | 1 / 25 | 16 | 62,381 |
| **합계** | | 0 | **495.0M자** | | | 123 | **924,239** |

\* 청크 추정: ARTICLE 경계를 우선하고 1,000자 상한으로 자른다고 가정한 값이다(Stage 7 설계 기준값, 실제 청킹은 미실행).
- 내장 XML 문서 142,902개 모두 파싱됐다(표본 때 PN 1건 실패는 전체 기준으로 재현되지 않았다. 공백만 있는 값을 제외한 차이로 추정).
- 문단 안 HTML(엔티티 이스케이프 해제 후): `<p>` 5.45M, `<td>` 4.33M, `<tr>` 1.26M, `<sup>` 345K, `<sub>` 280K, `<img>` 7,111, `<table>` 168. 그 밖에 `crcl`, `qtc`, `lloq` 같은 **비표준 태그가 수식·약어 표기에 쓰였다** → HTML 파서는 관대 모드로 쓰고, sub/sup는 텍스트로 보존(예: CrCl, C<sub>max</sub>)해야 한다.
- easy_drug 텍스트 7필드: 합계 약 455만 자, 청크 추정 27,929(대부분 문서당 1청크).
- **청킹 작업량 추정**: 약 95만 청크, 약 5억 자. 현재 파서 기준 단일 코어 약 2분(permit_detail 105초 중 대부분이 문서 파싱)이다. 청크 생성 자체는 작지만 임베딩(범위 밖)이 Ray를 쓸 실질적 이점이 있는 단계다.

## 3. DUR 병용금기 관계 구조 (전체 789,716행)

### 3.1 제품 쌍 수준
| 지표 | 값 |
|---|---:|
| 순서 있는 제품쌍(A→B) | 639,314 |
| 무방향 제품쌍 {A,B} | 319,657 (= 639,314 / 2) |
| 역방향(B→A)이 존재하는 순서쌍 | **639,314 (100%)** |
| 자기쌍(A→A) | 0 |
| 같은 순서쌍이 여러 행 | 149,730쌍(최대 8행) |
| 무방향 쌍당 행 수 | 평균 2.5, p50 2, p99 4, 최대 16 |
| 좌측/우측 품목 수 | 7,555 / 7,555 (모두 permit_list에 존재) |

### 3.2 개별 규칙 수준 (DUR_SEQ)
| 지표 | 값 |
|---|---:|
| 규칙 수(DUR_SEQ) | 838 |
| 규칙당 성분쌍 | 정확히 1개 |
| `MIXTURE_DUR_SEQ == DUR_SEQ` | 789,716 / 789,716 |
| 서로 다른 순서 있는 성분쌍 | 692 (= 838 − 146 → **146개 규칙이 다른 규칙과 같은 성분쌍을 공유**) |
| 역방향 성분쌍 규칙이 있는 규칙 | **838 / 838** — 역방향은 항상 **다른 DUR_SEQ**(같은 DUR_SEQ 0) |
| 역방향 규칙과 PROHBT_CONTENT 동일 | 838 / 838 |
| 역방향 규칙과 NOTIFICATION_DATE 동일 | 838 / 838 |
| 역방향 규칙의 제품쌍이 정확히 거울상 | **676** |
| 부분적으로만 거울상 | **162** (제품 수준 역방향 쌍은 다른 규칙이 채움) |
| 규칙 안 내용(PROHBT_CONTENT) 변종 | 0 |
| 규칙당 행 수 | p50 76, p90 1,615, p99 15,314, 최대 43,527 |

### 3.3 복수 규칙·근거
- 무방향 제품쌍 319,657개 가운데 **4,347쌍은 서로 다른 성분 규칙 2개**에 해당한다. 복합제는 두 성분이 각각 금기를 일으킨다. 단일 성분 규칙 쌍은 315,310개다.
- **53,305쌍은 금기 내용(PROHBT_CONTENT)이 2가지**다. 이 경우는 같은 성분쌍에 규칙이 2개(조건·제형 차이)이거나, 복합제의 서로 다른 성분 규칙이다.
- 행 플래그: (단일, 단일) 620,006, (복합, 복합) 169,710.

### 3.4 무방향 표현 평가 (KG·Multi-hop)
| 수준 | 무방향 가능? | 근거 | 표현안 |
|---|---|---|---|
| 성분 규칙 | **가능** | 모든 규칙에 내용·고시일이 같은 역방향 규칙이 있다 | `INTERACTS_WITH(ingrA, ingrB)` 무방향 엣지 1개. 속성 `rule_ids=[DUR_SEQ(A→B), DUR_SEQ(B→A)]`, `content`, `remark`, `notification_date`. 같은 성분쌍의 서로 다른 규칙(146건)은 **엣지를 따로** 둔다(내용·조건이 다를 수 있음) |
| 제품쌍 | **존재 여부는 가능**(100% 역방향) | 162개 규칙은 거울상이 불완전하다 → "A→B를 만든 규칙"과 "B→A를 만든 규칙"이 다를 수 있다 | 무방향 제품 엣지 `{A,B}`. 근거는 **양방향 원본 행 전체**의 합집합(`evidence=[(rule_id, direction, rec_uid)…]`). 방향 정보는 속성으로 보존 |
| 원본 행 | 제거하지 않음 | 사용자 지침 | 원본 789,716행은 `dur_combination_raw`(directed)로 그대로 둔다. 무방향 뷰는 파생 테이블이다 |

권장 그래프: `Product -[HAS_INGREDIENT]-> DurIngredient -[CONTRAINDICATED_WITH {rule_ids, content, remark, date}]- DurIngredient`. 제품쌍 엣지는 질의 가속용 materialized view로만 둔다. Multi-hop("A와 B를 같이 먹어도 되나")은 제품 → 성분 → 규칙 → 성분 → 제품의 2-hop 경로로 근거 규칙까지 추적할 수 있다.

## 4. 데이터셋 간 연결 (전체)
| 연결 | 결과 |
|---|---|
| 품목 마스터 합집합(ITEM_SEQ) | **78,438** |
| DUR 9종·easy_drug·permit_detail → permit_list | 100% |
| dur_combination 좌·우 품목(7,555) → permit_list | 100% |
| ingredient_detail → permit_list | 57.0% (원료·한약재) |
| pill → permit_list | 86.0% |
| recall_drug → permit_list | 55.0% |
| permit_list/detail EDI → HIRA mdsCd | 21,700 / 21,703 (99.99%) |
| pill EDI → mdsCd | 15,844 / 15,845 |
| dur_product EDI → mdsCd | 100% |
| HIRA mdsCd → permit EDI | 23.0% |
| ITEM_SEQ → EDI 카디널리티 | 1:N(최대 10), EDI 공유 0 |
| **HIRA price gnlNmCd → 성분분류 (숫자만)** | **12,601 / 14,076 (89.52%)** |
| **HIRA price gnlNmCd → 성분분류 (숫자+문자)** | **12,601 / 14,076 (89.52%) — 변화 없음** |
| 숫자 ∩ 문자 성분코드 | 0(코드 충돌 없음) |
| price meftDivNo → 분류(숫자+문자) | 141 / 144 (97.9%) |
| 주성분 M코드 → ingredient_detail MTRAL_CODE | permit_detail 98.4%, DUR 71–98% |
| DUR D코드 ↔ M코드 브리지(단일제) | 1,545쌍, D 943 / M 1,433. M당 D 최대 7, D당 M 최대 42 |
| D코드 ∩ M코드 | 0 |
| permit_detail ATC_CODE | 2,226종. 길이 7: 1,951, 5: 215, 4: 47, 3: 12, 1: 1 |
| MFDS CLASS_CODE[1:4] → HIRA meftDivNo | 105 / 107 (98.1%) |
| recall STD_CD → 제품 바코드(permit_detail·dur_product·pill) | 1,941 / 2,940 (66.0%) |
| dur_combination ITEM_PERMIT_DATE = permit_list | 2,568 / 7,555 — 필드 의미가 다름(확정) |

**문자형 성분코드 보완 전후 연결률**: 보완은 **성분약효정보 모집단을 완성**했다(+32,948행, `A99999AAA` 4,725종). 그러나 약가 데이터의 미연결 1,474종은 `A9999999`(8자리) 과거 코드라서 **연결률은 변하지 않았다**(89.52%). 즉 새 문자형 코드는 현재 약가 목록과 gnlNmCd로 직접 연결되지 않는다. 쓰임새(복합 일반의약품 등)는 permit/pill 쪽 경로(예: 명칭·성분 집합)로 추가 조사가 필요하다.

## 5. 정규화 요구사항 (164개 필드)
| 유형 | 필드 수 | 예 |
|---|---:|---|
| YYYYMMDD | 44 | 대부분 날짜 |
| 영어 서수 날짜 `1957April26th` | 3 | dur_product ITEM_PERMIT_DATE·CHANGE_DATE, dur_extended_release ITEM_PERMIT_DATE |
| 영어 날짜 범위 | 1 | dur_product REEXAM_DATE |
| YYYY-MM-DD / + 시각 | 2 / 2 | easy_drug updateDe / permit_detail DATA_PROTECT_* |
| YYYYMMDDhhmmss | 4 | recall RTRVL_CMMND_DT |
| 키 공백 | 1 | dur_product `"TYPE_NAME  "` |
| trim 필요·nullish(`-`, `N/A`) | 나머지 | ENTP_NAME, CHART, PROHBT_CONTENT, LINE_FRONT 등 |

## 6. 결론
1. 원본 무결성·완전성: 2,454파일 전부 SHA-256 일치. 성분약효정보는 보완 후 60,910행.
2. 문서 파싱: 내장 XML 142,902개가 실패 0으로 파싱된다. 표 123개, HTML·비표준 태그 처리가 필요하다.
3. DUR: 성분 규칙 수준은 완전 대칭(내용·고시일 동일). 제품 수준은 존재 여부만 대칭이고 162개 규칙은 거울상이 불완전하다 → 무방향 엣지 + 양방향 근거 보존.
4. 성분코드 보완은 모집단 완성 효과만 있고 약가 연결률은 그대로다.
5. 자원: 단일 코어 7분, 1.55GB. 현 단계 Ray 불필요 판단이 재확인됐다.

정규화·통합 설계 수정안: `docs/design/NORMALIZATION_INTEGRATION_v2.md`

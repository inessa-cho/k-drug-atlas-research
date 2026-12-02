# K-Drug Atlas — RAW_DATA_AUDIT

- 조사일: 2026-11-26 · 조사 범위: 읽기 전용. API 재호출, 원본 수정·이동, 노드 간 데이터 이동은 하지 않았다.
- 실행 내역 (모두 Marek에서 `python3 -I`, 결과는 stdout으로만 받음, Marek 디스크 쓰기 없음)
  - `machine/verify.py`: 2,399개 파일 SHA-256 전체 재계산 (12.3초)
  - `machine/profile.py`: 필드·키·연결 프로파일 (62.5초, 최대 RSS 328MB). 전체 파싱은 permit_detail과 dur_combination을 **제외한** 19개 데이터셋(약 221MB)만 했다. permit_detail은 5페이지(2,219건, 5.2%), dur_combination은 9페이지(4,216건, 0.53%)만 표본으로 파싱했다.
  - `machine/extra.py`: 날짜·상태·회수·참조 CSV 보조 점검

## 1. 파일 무결성

| 검사 | 결과 |
|---|---|
| manifest ↔ 파일 대응 | 21개 manifest의 2,399개 항목이 모두 실재함. manifest에 없는 원본은 `raw/test_*.json` 7개뿐 |
| SHA-256 | 2,399/2,399 일치 |
| 파일 크기 | 2,399/2,399 일치 |
| 레코드 수 | 각 manifest의 `downloaded_records` = 페이지별 `records` 합계 = `expected_records`(API `totalCount`) |
| 페이지 결번 | 없음 |
| 미완료 파일(`.tmp`) | 없음 |
| 페이지 단위 검증 | 다운로드 시 `resultCode=00`, `pageNo` 일치, `totalCount` 불변, 페이지당 행 수를 검사함 (`download.py` `validate`) |

판정: **파일 수준 무결성은 확인됐다.** 다만 아래 결과는 무결성이 아니라 "수집 시점의 API 응답을 정확히 보존했다"는 뜻이다. 응답 자체의 완전성은 따로 검증해야 한다.

## 2. 수집 완전성 (모집단 관점)

| ID | 데이터셋 | 관찰 | 위험도 | 판정·후속 |
|---|---|---|---|---|
| C1 | recall_drug_list / detail | totalCount가 정확히 **1000**이다. 회수명령일이 2023-12-04 ~ 2026-11-23 범위로 최신순 정렬되어 있다. 반면 recall_etc(237건)는 2015–2026 범위다 | **높음** | API가 최신 1,000건만 반환할 가능성이 크다. "공개기간 3년" 정책 때문일 수도 있다(OPEN_END_DATE가 명령일 + 3년). 회수 이력을 완전한 모집단으로 취급하지 않는다. 검증하려면 API 문서를 확인하거나 날짜 필터 테스트가 필요하다(재호출 승인 필요) |
| C2 | hira_ingredient_classification | prefix를 숫자 0–9로만 분할했다. 그런데 hira_drug_price의 `gnlNmCd` 중 **2,932건이 문자형 코드**(`A0056306`, `0182401` 등 8·7자리)다. price의 gnlNmCd 1,475종은 분류 데이터에 없다 | **높음** | 문자 prefix 성분코드가 분류 수집에서 빠졌을 가능성이 높다. 커버리지 테스트(`hira_coverage_test_summary.json`)도 숫자 prefix만 검사했다 |
| C3 | hira_drug_price | 0–9·A–Z 36개 prefix 모두 테스트하고 수집했다. 각 행의 `mdsCd`가 prefix로 시작하는지 전수 검증했다. `mdsCd`는 94,362건 모두 고유하다 | 중간 | 소문자·특수문자로 시작하는 코드는 검사하지 않았다. 외부 참조 CSV의 제품코드 21,998개가 **100%** price에 존재하는 점은 커버리지를 지지하는 근거다. permit_list EDI 21,703개 중 3개는 price에 없다(`643705321`, `652105661`, `653805881`) |
| C4 | hira_drug_price | 현재 스냅샷 1행/코드만 있다(`mdsCd+adtStaDd`도 고유). 약가 변경 이력은 없다 | 중간 | 시계열 질의("작년 가격")에는 답할 수 없다. `adtStaDd`는 적용시작일(1995-05-01 ~ 2026-11-23) |
| C5 | MFDS offset 페이지네이션 | 다운로드 중 `totalCount` 불변은 검사했지만 정렬 안정성은 보장되지 않는다. 일부 데이터셋에 완전 중복 레코드가 있다: dur_pregnancy **78**, recall_etc_list **103**, recall_etc_detail 7, recall_drug_list 6, dur_dose 1 | 중간 | 중복이 API 원천 중복인지, 페이지 경계에서 생긴 밀림(한 행 중복 + 한 행 누락)인지 구분해야 한다. 전체 스캔 때 중복 위치(page, index)를 기록한다 |
| C6 | permit_list | ITEM_SEQ 42,719개다. 그러나 ingredient_detail에는 **74,012개**의 ITEM_SEQ가 있고 그중 31,852개는 permit_list에 없다. pill_identification의 3,581개도 permit_list에도 ingredient_detail에도 없다 | **높음** | permit_list는 품목 전체 모집단이 아니다. 단일 마스터 테이블로 가정하지 않는다. 품목 마스터는 소스별 출처 플래그를 단 합집합으로 구성한다(`ENTITY_LINKING_PLAN.md` §3) |
| C7 | ingredient_detail | 31,883행(25.4%)의 `MTRAL_CODE/MTRAL_NM/MTRAL_SN/TAMT_SEQ`가 null이다. 이 행들은 permit_list 밖 품목과 대체로 겹친다(예: 1957년 `네오마겐산`) | 중간 | 성분 미등재 품목, 생약·한약, 구품목 등이 원인일 수 있다. 원인 분류가 필요하다 |
| C8 | permit_detail / dur_combination | 표본만 파싱했다. 전체 필드 결측률, 문서 파싱 실패율, 관계 대칭성은 미확정이다 | — | 전체 스캔 계획: `RAY_PREPROCESSING_PLAN.md` §5 Stage 1 |

## 3. 의미적 품질 — 주요 발견

| ID | 발견 | 근거 | 설계 반영 |
|---|---|---|---|
| S1 | **허가 상태와 급여 상태는 독립적이다** | permit EDI ↔ HIRA price를 교차하면 (정상, 급여) 20,766건, (정상, 삭제) 9, (취하, 급여) 113, (유효기간만료, 급여) 31, (정상, 임의불가) 685 | `permit_status`(CANCEL_NAME/DATE)와 `reimbursement_status`(payTpNm)를 별도 속성으로 둔다. 하나에서 다른 하나를 추론하지 않는다 |
| S2 | HIRA price의 69%가 `payTpNm=삭제` | 65,201/94,362 | 삭제된 급여 목록을 포함한 이력성 스냅샷이다. 현재 급여 의약품만 다룰 때는 필터링이 필요하다 |
| S3 | **dur_combination의 `ITEM_PERMIT_DATE`는 permit_list 허가일과 다르다** | 표본 310개 품목 중 238개가 다르다. 예: ITEM_SEQ `201900986`이 combination에서는 `20010202`/`20021011`(같은 품목에 두 값), permit_list에서는 `20190219` | 같은 필드명이지만 의미가 다를 수 있다. 원값은 보존하고, 표준 허가일은 permit_list/permit_detail에서만 가져온다 |
| S4 | dur_product·dur_extended_release의 허가일은 영어 서수 형식이다 | `1957April26th`, `CHANGE_DATE=2018June14th`, `REEXAM_DATE=2001-December-17th~2007-December-16th` | 날짜 파서를 형식별로 분기한다. 정규화 후 permit_list와 재대조한다(현재 100% 문자열 불일치) |
| S5 | DUR 성분코드(D코드)와 MFDS 원료코드(M코드)는 별개의 코드 체계다 | DUR `INGR_CODE` 954종과 ingredient_detail `MTRAL_CODE` 5,499종의 교집합은 0 | DUR 레코드의 `MAIN_INGR`(`[Mxxxxxx]...`)를 통해 D↔M 다대다 브리지를 만든다 |
| S6 | 주성분코드(gnlNmCd)와 제품코드(mdsCd/EDI)는 다른 계층이다 | gnlNmCd 14,076종 ↔ mdsCd 94,362종 | 성분 수준 질의와 제품 수준 질의를 분리한다 |
| S7 | 같은 ATC/약효분류가 대체 가능성을 뜻하지 않는다 | ATC는 permit_detail 표본의 88%(1,949/2,219)에만 있고 3–7자리 수준이 섞여 있다(`V07AB`, `B05BA03`) | ATC는 분류 메타데이터로만 쓴다. 대체약 추천 근거로 쓰지 않는다 |
| S8 | DUR 병용금기는 **규칙(성분쌍)을 제품쌍으로 펼친 관계형 데이터**다 | 표본 4,216행 = DUR_SEQ 18개 규칙, 성분쌍 17개, 제품쌍 4,215개. 역방향 쌍은 96개만 공존한다 | 규칙 테이블(성분쌍)과 제품쌍 materialization을 분리한다. 대칭성은 전체 스캔으로 확인한다. 문서 청크로 평탄화하지 않는다 |
| S9 | 회수 레코드는 제조번호·회수사건 단위다 | ITEM_SEQ 1,000행 → 880개 고유. `MNFCTUR_NO`가 다값(`J07473, J38010, …`)이고 최대 6,058자 | 사건 키 = (ITEM_SEQ, RECALL_COMMAND_DATE, MNFCTUR_NO 집합, RTRVL_RESN). 품목 상태로 승격하지 않는다 |
| S10 | 회수 데이터에 의약외품이 섞여 있다 | recall_drug_list 1,000건 중 62건이 마스크(KF94) 등이다. recall_drug의 ITEM_SEQ 45%는 permit_list에 없다. recall_etc는 0% | 회수 엔터티에 `product_domain`(의약품/의약외품/미상)을 둔다 |
| S11 | recall list ↔ detail은 위치(순번)로 대응하지 않는다 | 같은 순번에서 ITEM_SEQ와 PRDUCT가 모두 일치하는 경우 923/1000 | 복합키로 조인한다. 순번 조인은 금지 |
| S12 | 텍스트 표기 차이 | DUR·pill의 ITEM_NAME이 permit_list와 다른 사례 10–54건. 대부분 `\n`, `\r\n` 삽입 차이이고, 괄호·공백 제거 후 일치율 80–90%. 일부는 실명 변경(`메네신정` → `메네신정16밀리그램`) | 이름 비교용 정규화 키를 원문과 별도로 둔다. 이름 변경은 시간 속성으로 다룬다 |
| S13 | HIRA 품명은 규격 접미사를 포함한다 | `아셀렉스캡슐2밀리그램(폴마콕시브)_(2mg/1캡슐)`. 원문 일치율 3.2%, `_(...)` 제거 후 30.7% | 이름 기반 조인 대신 EDI/mdsCd 코드 조인을 1순위로 쓴다 |
| S14 | 이미지·문서 URL 표기 불일치 | permit_detail은 `HTTPS://NEDRUG.MFDS.GO.KR/PBP/CMN/PDFDOWNLOAD/...`(대문자), dur_product는 `https://nedrug.mfds.go.kr/pbp/cmn/pdfViewer/...`. INSERT_FILE은 health.kr과 nedrug가 섞여 있다 | URL은 원문을 보존하고 정규화 URL을 별도로 둔다. 이미지·PDF 다운로드는 범위 밖 |

## 4. 원본 구조상의 함정 (파서 요구사항)

1. 필드명 공백: dur_product의 키가 **`"TYPE_NAME  "`**(후행 공백 2칸)이다. 같은 데이터셋에서 `CLASS_CODE` 값 2,195건 전부에 후행 공백이 있다(dur_extended_release).
2. 결측 표현이 섞여 있다: JSON `null`, `""`, 공백만 있는 문자열, `"-"`(예: LINE_FRONT 2,072건, dur_pregnancy PROHBT_CONTENT 532건), `"N/A"`. XML은 **요소 자체가 빠지는 경우**(hira_drug_price 스키마 변종 90개)와 빈 요소가 섞여 있다.
3. 다값 필드 구분자가 제각각이다: EDI_CODE(`,`, 최대 10개), BAR_CODE/STD_CD(`,`, 13자리 GTIN), MAIN_INGR(`/`), INGR_NAME(`|`), MATERIAL_NAME(dur_product는 `,` CSV형, permit_detail은 `키 : 값|` 형), MNFCTUR_NO(`, `).
4. 같은 성분이 반복 표기된다: `[M040359]아세클로페낙/[M040359]아세클로페낙/…`
5. 항목 래핑: recall 계열은 `items: [{"item": {...}}]`로 한 번 더 감싼다. 나머지 MFDS는 `items: [{...}]`다.
6. 정규식 타입 추정은 위험하다: ENTP_SEQ(8자리 숫자)가 YYYYMMDD 패턴에 98.8% 맞는다. 코드 필드는 문자열로 유지하고 선행 0을 보존한다(`050100010`).
7. permit_detail은 한 페이지가 최대 99.2MB다. 페이지 단위 `json.load`는 피크 메모리가 GB 단위가 될 수 있다.
8. permit_detail 내장 문서: `<DOC><SECTION><ARTICLE><PARAGRAPH>` XML이다. 문단 텍스트 안에 HTML이 엔티티 이스케이프되어 있다(`&lt;` 등, NB 99.7%). 표(`table`)가 있는 문서는 표본 NB 5건, PN 3건이다. 표본 PN_DOC_DATA 1건은 XML 파싱에 실패했다.

## 5. 이슈 등록부 (우선순위)

| 우선 | ID | 내용 | 필요한 결정 |
|---|---|---|---|
| P0 | OPS-1 | 원본 유일 사본이 Marek(ata3 오류 이력)에 있음 | rsm으로 Parrot 영구 보존 + Darek 선별 백업 승인 |
| P0 | C1 | 회수 1,000건 상한 의심 | 문서 확인 또는 소규모 재호출 테스트 승인 |
| P0 | C2 | HIRA 성분약효 문자 prefix 누락 의심 | 문자 prefix 커버리지 테스트(재호출) 승인 |
| P1 | C6 | permit_list가 품목 전체가 아님 | 품목 마스터를 합집합으로 구성하는 방식 승인 |
| P1 | C8 | permit_detail/dur_combination 전체 프로파일 미실시 | 전체 스캔 실행 승인(예상 5–6분, Marek 단일 프로세스) |
| P1 | LIC-1 | MFDS 데이터셋 라이선스가 manifest에 없고 HIRA 값도 미검증 | 공공데이터포털 이용허락범위 확인 |
| P2 | C5 | 완전 중복 레코드의 원인 미확인 | 전체 스캔에서 위치 추적 |
| P2 | TST-1 | `raw/test_*.json` 7개가 raw 최상위에 있음 | 이동 승인 또는 allow-list 처리 유지 |
| P2 | S3 | dur_combination ITEM_PERMIT_DATE 의미 불명 | 원값 보존, 사용 보류 |

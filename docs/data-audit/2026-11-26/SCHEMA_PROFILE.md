# K-Drug Atlas — SCHEMA_PROFILE

- 기준: 2026-11-26 원본. 전체 필드 통계(결측·패턴·길이·고유값·예시)는 [`machine/schema_profile.json`](machine/schema_profile.json)에 있다.
- 범위: 19개 데이터셋은 전체 레코드, **permit_detail은 5/86페이지(2,219건), dur_combination은 9/1,580페이지(4,216건) 표본**이다. 표본 데이터셋의 수치는 확정값이 아니다.
- 길이 표기: `p50/p95/max` 문자 수.

## 1. 공통 응답 구조

**MFDS (JSON)**
```json
{"header": {"resultCode": "00", "resultMsg": "NORMAL SERVICE."},
 "body": {"pageNo": 1, "totalCount": 42719, "numOfRows": 500,
          "items": [ {...record...} ]}}          // recall_*: [ {"item": {...}} ]
```
- 모든 값은 문자열 또는 `null`이다. 숫자형 JSON 값은 레코드 안에 없다.
- 레코드는 평면 구조다. 중첩은 (a) recall의 `item` 래퍼, (b) 문자열 안에 내장된 XML 문서(permit_detail `*_DOC_DATA`), (c) 문자열 안의 구분자 다값 필드뿐이다.

**HIRA (XML)**
```xml
<response><header><resultCode>00</resultCode>…</header>
 <body><items><item><mdsCd>…</mdsCd>…</item></items>
  <numOfRows>1000</numOfRows><pageNo>1</pageNo><totalCount>…</totalCount></body></response>
```
- 값이 없는 필드는 요소가 아예 빠진다. hira_drug_price는 레코드 스키마 변종이 **90개**, herbal은 3개, 성분분류는 5개다. 정규화 시 스키마 합집합에 맞춰 누락 요소를 `null`로 채운다.
- 네임스페이스는 없다(다운로더는 대비 코드만 둠). 인코딩은 UTF-8이다.

## 2. 데이터셋별 프로파일

### 2.1 permit_list (42,719 · 21 필드)
- PK: `ITEM_SEQ`(9자리, 고유) = `PRDLST_STDR_CODE`(값이 같음)
- 코드: `ENTP_SEQ`(8–10자리), `ENTP_NO`(4자리), `BIZRNO`(10자리), `PRDUCT_TYPE` = `[03310]혈액대용제`(5자리 분류코드 + 명칭), `EDI_CODE`(`,` 다값, 품목당 최대 10개, 47.8% 보유)
- 상태: `CANCEL_NAME` ∈ {정상 35,194, 유효기간만료 4,672, 취하 2,723, 폐업 84, 취소 23, 행정(취소) 23}, `CANCEL_DATE` YYYYMMDD(7,525건)
- `PERMIT_KIND_CODE`에는 코드가 아니라 명칭(허가/신고)이 들어 있다. `SPCLTY_PBLC`(전문/일반)
- 텍스트: `ITEM_NAME` 34/391, 401건 trim 필요, 153건 개행 포함. `ITEM_ENG_NAME` 결측 2,096(null, 공백, `-`, `N/A`)
- URL: `BIG_PRDT_IMG_URL` 21,927건(나머지 `""`)

### 2.2 permit_detail (표본 2,219 · 44 필드)
- PK: `ITEM_SEQ`. permit_list와 1:1이 예상되며 표본은 100% 매칭
- 코드: `ATC_CODE`(87.8% 보유, 3–7자리 수준 혼재), `EDI_CODE`(다값), `BAR_CODE`(`,` 다값 최대 10개 이상, 909자), `ENTP_NO`, `BIZRNO`, `NARCOTIC_KIND_CODE`(실제로는 명칭: 향정/마약/한외마약)
- 날짜: `ITEM_PERMIT_DATE`, `CANCEL_DATE`, `CHANGE_DATE`는 YYYYMMDD. `DATA_PROTECT_*`는 `YYYY-MM-DD 00:00:00`. `GBN_NAME`은 변경 이력 목록(`사용상주의사항변경(부작용포함), 2026-03-23/…`, 최대 1,009자)
- 성분: `MAIN_ITEM_INGR`(`[Mxxxxxx]명칭`, `|` 다값), `INGR_NAME`(**첨가제**, `[M…]` `|` 다값), `MATERIAL_NAME`(`총량 : …|성분명 : …|분량 : …|단위 : …|규격 : …|성분정보 :` 반복, 최대 6,190자), `MAIN_INGR_ENG`
- 표본의 `CANCEL_NAME`: 정상 1,819, 유효기간만료 239, 취하 157, 행정(취소) 3, 폐업 1
- URL: `EE/UD/NB_DOC_ID`, `INSERT_FILE` 모두 대문자 `HTTPS://NEDRUG.MFDS.GO.KR/PBP/CMN/PDFDOWNLOAD/<ITEM_SEQ>/<EE|UD|NB|II>`. `INSERT_FILE`은 47%가 `""`
- **내장 문서 (주의 대상)**

| 필드 | 보유율 | 텍스트 문자수 p50/p95/max | ARTICLE/문서 p50(max) | 표 포함 | 파싱 실패 |
|---|---:|---|---|---:|---:|
| EE_DOC_DATA (효능효과) | 100% | 64 / 527 / 1,597 | 1 (15) | 0 | 0 |
| UD_DOC_DATA (용법용량) | 100% | 254 / 2,757 / 46,005 | 1 (13) | 0 | 0 |
| NB_DOC_DATA (사용상의주의사항) | 100% | 5,204 / 44,970 / 814,871 | 10 (29) | 5 | 0 |
| PN_DOC_DATA (사용상의주의사항-전문가) | 29.6% | 4,358 / 29,231 / 2,180,622 | — | 3 | 1 |

  - 구조: `<DOC title type><SECTION title><ARTICLE title><PARAGRAPH tagName textIndent marginLeft>text</PARAGRAPH>`. 개행은 `\r\n`이다.
  - PARAGRAPH 텍스트 안에 HTML(`&lt;table&gt;`, `&lt;sub&gt;` 등)이 엔티티 이스케이프되어 있다(NB 99.7%). 따라서 XML 파싱 뒤 HTML을 한 번 더 파싱해야 한다.
  - 표본 용량의 대부분을 NB(65.8MB)와 PN(9.5MB)이 차지한다.

### 2.3 ingredient_detail (125,592 · 13 필드)
- PK: **`(ITEM_SEQ, TAMT_SEQ, MTRAL_SN)`이 고유**하다. `(ITEM_SEQ, MTRAL_SN)`은 최대 40중복이다(TAMT_SEQ = 총량 단위 묶음). 단, 31,883행은 세 필드가 모두 null이므로 이 행들은 `(ITEM_SEQ, row_ordinal)`로 식별한다.
- 코드: `MTRAL_CODE`(M+6자리, 5,499종), `ENTRPS_PRMISN_NO`(4자리), `BIZRNO`(765건 null)
- 수량: `QNT`(int 21,890, float 41,008, null 62,226), `INGD_UNIT_CD`는 코드가 아니라 명칭(그램/밀리리터… 27종)
- `CPNT_CTNT_CONT`(성분함량 자유텍스트, 88.5% null), `MAIN_INGR_ENG`(`/` 다값, 최대 753자)

### 2.4 easy_drug (4,744 · 14 필드)
- PK 후보: `itemSeq`는 4,728종이다. 16건이 중복이고 완전 중복은 0이라 같은 품목에 내용이 다른 행이 있다. 복합키 조사가 필요하다.
- 필드명: camelCase(`itemSeq`, `entpName`, `bizrno`). MFDS의 다른 API와 표기가 다르다.
- 문서형 텍스트 6종(`efcyQesitm` 효능, `useMethodQesitm` 용법, `atpnWarnQesitm` 경고, `atpnQesitm` 주의, `intrcQesitm` 상호작용, `seQesitm` 부작용, `depositMethodQesitm` 보관). 거의 모두 끝에 `\n`이 있다(trim 필요 약 3,150건).
- 날짜: `openDe` YYYYMMDD, `updateDe` **YYYY-MM-DD**
- URL: `itemImage` 2,754건

### 2.5 DUR 9종 공통
공통 필드: `TYPE_NAME`, `INGR_CODE`(D+6자리), `INGR_NAME`/`INGR_KOR_NAME`, `INGR_ENG_NAME(_FULL)`, `MIX_TYPE`/`MIX`(단일/복합), `MIX_INGR`(`[Dxxxxxx]Eng(한글)`, `/` 다값. 단 dur_elderly는 `[Mxxxxxx]`), `ITEM_SEQ`, `ITEM_NAME`, `ENTP_NAME`, `CHART`, `CLASS_CODE`(5자리), `CLASS_NAME`, `ETC_OTC_NAME`, `MAIN_INGR`(`[Mxxxxxx]`, `/` 다값), `NOTIFICATION_DATE`(고시일), `CHANGE_DATE`, `PROHBT_CONTENT`, `REMARK`

| 데이터셋 | 행 | 필드 | PK 관찰 | 특이사항 |
|---|---:|---:|---|---|
| dur_age (특정연령대금기) | 2,741 | 21 | (ITEM_SEQ, INGR_CODE) 32쌍 중복 | 연령 조건이 PROHBT_CONTENT/REMARK 자유텍스트에 있음. `-` 22건 |
| dur_pregnancy (임부금기) | 16,105 | 21 | (ITEM_SEQ, INGR_CODE) 최대 6중복 | **완전 중복 78건**. PROHBT_CONTENT `-` 532건. 등급은 별도 필드가 없음 |
| dur_dose (용량주의) | 6,407 | 21 | 145쌍 중복(최대 3) | 1일 최대용량이 PROHBT_CONTENT 텍스트에 있음 |
| dur_duration (투여기간주의) | 526 | 21 | 39쌍 중복(최대 5) | PROHBT_CONTENT 100% null. 기간 정보가 다른 곳에 있는지 확인 필요 |
| dur_elderly (노인주의) | 2,298 | 21 | ITEM_SEQ 고유 | MIX_INGR이 M코드 체계 |
| dur_duplication (효능군중복) | 7,095 | 28 | (DUR_SEQ, ITEM_SEQ) 3쌍 중복 | `EFFECT_NAME`(9종), `SERS_NAME`(계열) |
| dur_extended_release (분할주의) | 2,195 | 16 | ITEM_SEQ 고유 | 허가일 영어 서수 형식, `CLASS_CODE` 후행 공백 100% |
| dur_product (DUR 품목) | 23,505 | 25 | ITEM_SEQ 고유 | **키 `"TYPE_NAME  "`**. `TYPE_CODE`(50종)/`TYPE_NAME`이 `,` 다값(예: `C,I`). 허가일·변경일·재심사일 영어 형식. `CLASS_NO`=`[222]진해거담제`(3자리!). `MATERIAL_NAME` CSV형 |
| dur_combination (병용금기) | 789,716 | 43 | 표본: (ITEM_SEQ, MIXTURE_ITEM_SEQ) 1쌍 중복 | 아래 2.6 |

`CLASS_CODE` 5자리(`01190`)와 dur_product `CLASS_NO` 3자리(`[222]`), HIRA `meftDivNo` 3자리(`114`)는 같은 약효분류 체계의 다른 표기로 보인다. `CLASS_CODE[1:4]`의 98.1%(103/105)가 meftDivNo 집합에 있다. 단, 가설이므로 전체 검증이 필요하다.

### 2.6 dur_combination (표본 4,216 · 43 필드)
- 쌍 구조: 좌측(`DUR_SEQ, MIX, INGR_CODE, INGR_KOR_NAME, …, ITEM_SEQ, ITEM_NAME, ENTP_NAME, CHART, FORM_CODE, ETC_OTC_CODE, CLASS_CODE, MAIN_INGR, ITEM_PERMIT_DATE, CHANGE_DATE`)와 우측(같은 항목에 `MIXTURE_` 접두사)이 있고, 공유 필드는 `TYPE_CODE`(A), `TYPE_NAME`(병용금기), `NOTIFICATION_DATE`, `PROHBT_CONTENT`, `REMARK`, `BIZRNO`(좌측 업체)다.
- 카디널리티(표본): 4,216행 / DUR_SEQ 18 / 성분쌍 17 / 제품쌍 4,215 / 좌측 품목 310 / 우측 품목 868. **규칙 1개가 수백~수천 개의 제품쌍으로 펼쳐진다.**
- `DUR_SEQ == MIXTURE_DUR_SEQ`는 표본에서 항상 성립한다(규칙 ID).
- PROHBT_CONTENT는 2,000건이 `\n`을 포함한다(trim 필요). 고유값은 13개(규칙 단위)다.
- 전체 규모 추정: 1.24GB / 789,716행. 제품쌍 테이블로 정규화하면 행당 약 30B(ID 2개 + 규칙 ID)로 수십 MB 수준까지 줄어든다.

### 2.7 pill_identification (25,521 · 33 필드)
- PK: `ITEM_SEQ`는 25,504종이다(17건 중복, 낱알 변형 여부 조사 필요). `ITEM_IMAGE` URL은 고유하다.
- 형태: `DRUG_SHAPE`(11종), `COLOR_CLASS1/2`, `PRINT_FRONT/BACK`(각인, `분할선` 같은 설명어 혼재), `LINE_FRONT/BACK`(`-`가 결측 의미), `LENG_LONG/SHORT`, `THICK`(문자열 float), `MARK_CODE_*`(r0062형 코드, `*_ANAL` 다값, `*_IMG` URL)
- 코드: `STD_CD`(GTIN `,` 다값, 최대 10개 이상), `EDI_CODE`(최대 6개), `CLASS_NO`(5자리. 다른 데이터셋의 CLASS_CODE와 이름이 다름)
- 날짜: `IMG_REGIST_TS`(이름은 TS지만 YYYYMMDD), `ITEM_PERMIT_DATE`, `CHANGE_DATE`

### 2.8 recall 4종
| 데이터셋 | 행 | 필드 | 고유 ITEM_SEQ | 완전중복 |
|---|---:|---:|---:|---:|
| recall_drug_list | 1,000 | 9 | 880 | 6 |
| recall_drug_detail | 1,000 | 15 | 880 | 0 |
| recall_etc_list | 237 | 6 | 134 | **103** |
| recall_etc_detail | 237 | 12 | 134 | 7 |
- 날짜 형식 3종: `RECALL_COMMAND_DATE` YYYYMMDD, `RTRVL_CMMND_DT` **YYYYMMDDhhmmss**(12.9% null), `MNFCTUR_DT` YYYYMMDD(90% null), `OPEN_END_DATE`(공개종료일)
- `MNFCTUR_NO`: 다값 자유텍스트, `-`·`""` 결측, 최대 6,058자. `USGPD`: 유효기간 표기가 흔들림(`제조일로부터 36개월`, `제조일로 부터 36개월`)
- `ENFRC_YN`(강제회수 여부 추정, Y/N), `RTRVL_RESN`(사유), `ENTRPS_ADRES`(업체 주소, 시군구 또는 전체 주소)
- list에 없는 detail 전용 필드: MNFCTUR_NO/DT, USGPD, PACKNG_UNIT, RM, OPEN_END_DATE, ENTRPS_ADRES

### 2.9 HIRA 3종
| 데이터셋 | 행 | 필드 | PK | 비고 |
|---|---:|---:|---|---|
| hira_drug_price | 94,362 | 19 | `mdsCd` 고유 | `mdsCd` 9자리 숫자 50,816 + 문자 시작(A 38,915, E 2,549, W 1,202, G 350, C 298, B 69…). `gnlNmCd`(9자리 `NNNNNNAAA` 91,430 + 비표준 2,932). `mxCprc`(상한가, 70,915건만 있음), `nomNm`(규격 수치), `unit`, `payTpNm`(8종), `spcGnlTpNm`, `injcPthNm`(4종), `chgBfMdsCd`/`chgAfMdsCd`(코드 변경 전후 → 코드 계보), `sbstPsblTpNm`(생동성 등 대체가능 유형), `lprcEss*`(저가필수), `optCpmdImplTpNm`(마약·향정 등), `sellEptDd` |
| hira_herbal_drug_price | 3,522 | 8 | `mdsCd` 고유 | 한방 제제. `perCuprc`(단가), `nomNm` float, `payTpNm` 삭제 91.7% |
| hira_ingredient_classification | 27,962 | 8 | **`gnlNmCd` 비고유**(15,786종, 최대 42중복) | `gnlNm`(한·영 혼재, 242건 trim), `iqtyTxt`(함량 문자열, 일부가 날짜 패턴에 오탐), `unit`(1,723종 자유표기 `g(55mg/mL)`), `fomnTpCdNm`, `injcPthCdNm`, `meftDivNo`, `divNm`. 행 고유키는 `(gnlNmCd, iqtyTxt, unit, fomnTpCdNm)` 후보(미검증) |

## 3. 결측 표현 매트릭스

| 표현 | 출현 위치(예) | 정규화 |
|---|---|---|
| JSON `null` | 전 MFDS | `null` |
| `""` | BIG_PRDT_IMG_URL, INSERT_FILE, MATERIAL_NAME, NEWDRUG_CLASS_NAME, GBN_NAME, STD_CD, MARK_CODE_* | `null` (원값 유지 플래그) |
| 공백만 | ITEM_ENG_NAME, ENTP_ENG_NAME, PACK_UNIT, CPNT_CTNT_CONT, unit | `null` |
| `"-"` | LINE_FRONT/BACK, PROHBT_CONTENT(dur_pregnancy·dur_age), MNFCTUR_NO, ENTP_ENG_NAME | 필드별 판단(LINE_*은 "없음" 의미일 수 있음). 원값 보존 |
| `"N/A"` | ITEM_ENG_NAME | `null` |
| XML 요소 누락 | hira_* | `null` + `field_absent=true` |

## 4. 날짜 형식 목록

| 형식 | 예 | 필드 |
|---|---|---|
| `YYYYMMDD` | 19710202 | 대부분 |
| `YYYY<Month><D><st|nd|rd|th>` | 1957April26th | dur_product ITEM_PERMIT_DATE·CHANGE_DATE, dur_extended_release ITEM_PERMIT_DATE |
| `YYYY-<Month>-<D>th~…` (범위) | 2001-December-17th~2007-December-16th | dur_product REEXAM_DATE |
| `YYYY-MM-DD` | 2024-05-09 | easy_drug updateDe |
| `YYYY-MM-DD hh:mm:ss` | 2015-10-27 00:00:00 | permit_detail DATA_PROTECT_* |
| `YYYYMMDDhhmmss` | 20261124000000 | recall RTRVL_CMMND_DT |
| 텍스트 내 날짜 목록 | `…, 2026-03-23/…` | permit_detail GBN_NAME |

## 5. 기본키 후보 요약

| 데이터셋 | 자연키 | 상태 |
|---|---|---|
| permit_list / permit_detail | ITEM_SEQ | 확정 / 표본 확정 |
| ingredient_detail | (ITEM_SEQ, TAMT_SEQ, MTRAL_SN) + null 행 서수 | 확정(전체) |
| easy_drug | itemSeq + ? | 16건 충돌, 미확정 |
| dur_product, dur_elderly, dur_extended_release | ITEM_SEQ | 확정 |
| dur_age/dose/duration/pregnancy | (ITEM_SEQ, INGR_CODE) + 조건 텍스트? | 중복 있음, 미확정 |
| dur_duplication | (DUR_SEQ, ITEM_SEQ) | 3건 충돌 |
| dur_combination | (DUR_SEQ, ITEM_SEQ, MIXTURE_ITEM_SEQ) | 표본 1건 충돌, 전체 스캔 필요 |
| pill_identification | ITEM_IMAGE(대리키) / ITEM_SEQ | ITEM_SEQ 17건 충돌 |
| recall_* | 없음 → (ITEM_SEQ, RECALL_COMMAND_DATE, RTRVL_RESN, MNFCTUR_NO) | 미확정 |
| hira_drug_price, herbal | mdsCd | 확정 |
| hira_ingredient_classification | (gnlNmCd, iqtyTxt, unit, fomnTpCdNm)? | 미확정 |

자연키가 확정되지 않은 데이터셋은 결정론적 대리키 `rec_uid = sha256(dataset | raw_sha256 | page | index)[:16]`를 1차 식별자로 쓰고, 자연키는 속성으로 둔다.

# norm-v1.1 재정규화 보고 (2026-11-27)

- 승인: N-2 계획 결정 D1(변경) — N-2 전에 norm-v1.1을 별도 버전·별도 rsm run으로 만든다.
- 확정 run: **`k-drug-atlas-20261127-n1-normalize-03`** (norm-v1.1). 재현성 job `…-03-repro`
- 기존 **`…-n1-normalize-01`(norm-v1.0, COMPLETE)은 변경·삭제하지 않았다.** v1.1과의 비교에서 읽기만 했다.
- 첫 시도 `…-02`는 검증에서 멈췄다(§4). seal하지 않았고 rsm run은 shard 없이 닫았다(OPEN 상태로 기록만 남음).
- 코드: `tools/n1/normalize_n1.py`(norm-v1.1), 비교 `tools/n1/diff_norm.py`, 검증 `tools/n1/verify_n1.py`, 저장 `tools/stage_tree.py` + `tools/n1/spec_n1_run.py`

## 1. v1.1 수정 항목 (전부. 그 밖의 처리는 v1.0과 같다)
| # | 대상 | v1.0 | v1.1 | 값 변경 |
|---|---|---|---|---|
| C1 | `REEXAM_DATE` 쉼표 목록 | `parse_error`(63건) | 모든 원소가 완전한 `시작~끝` ISO 범위일 때만 `value=[{start,end}, …]`(원문 순서, **중복 유지, 대표값 선택 없음**), `items`, `n_items`, `distinct_items`, `format=range_list:…`. 원소 하나라도 해석이 불확실하면(형식 불명, 달력에 없는 날짜, 시작>끝, 빈 원소) 필드 전체를 `parse_error`로 둔다. 단일 범위는 v1.0과 같은 출력 | 정규화 값만 생김. 원문 그대로 |
| C2 | `ENTP_NO`, `ENTRPS_PRMISN_NO` | 형식표 `\d{4}` → 1–3자리 30,017건 `format_unexpected` | 형식표 `\d{1,4}`, 라벨 `entp_no` | 없음 |
| C3 | `mdsCd`, `chgBfMdsCd`, `chgAfMdsCd` | 변종 246건 `format_unexpected` | 이름 붙은 형식 `\d{8}[A-Z]`(`hira_product9_suffix`), `[AB]\d{7}`(`hira_herbal8`) | 없음 |
| C4 | `ATC_CODE` | `RO5F` `format_unexpected` | 같은 상태 + `suspected_typo=letter_O_for_digit_0`. **수정하지 않음** | 없음 |
| C5 | `_prov.normalizer_version` | `norm-v1.0` | `norm-v1.1` | — |

## 2. 63건 날짜 검토
- 63건 모두 `YYYY-MM-DD~YYYY-MM-DD` 범위가 쉼표로 이어진 목록이다(범위 2–19개). 잘린 값, 미지 형식, 달력 오류, 역순 범위는 없었다 → **63건 모두 C1 규칙으로 해석됨, 미해석 0**.
- 대부분 같은 범위의 반복이다. 일부는 서로 다르다. 예: `2021-03-05~2027-03-04,2023-04-03~2027-03-04`, `…~2028-05-18,…~2028-05-19`, `2022-07-07` 과 `2022-07-08`, `…~2030-04-24,…~2030-04-23`.
  - 원천은 여러 범위의 의미(효능·함량별 등)를 밝히지 않는다. 그래서 고르거나 합치지 않고 **모든 범위를 순서대로** 남긴다. `distinct_items`로 서로 다른 범위의 수만 표시한다.
- 해석 규칙은 원소 단위로 엄격하다. 테스트로 확인: 달력 오류(`2021-02-30`), 역순, 끝 쉼표 → 필드 전체 `parse_error`.

## 3. 검증 결과 (`…-03`)
| 항목 | 결과 |
|---|---|
| 레코드 수(입력 = 출력 = 다운로드 manifest) | **1,253,151 = 1,253,151 = 1,253,151**, 22개 데이터셋 모두 일치 |
| 무손실 복원 | 1,253,151 / 1,253,151 |
| 실패 필드가 있는 레코드 | **0**(v1.0: 63) |
| `format_unexpected` | **1**(`RO5F`, v1.0: 30,264) |
| 출력 무결성 | `OUTPUT_MANIFEST.sha256` 2,459파일 재해시 불일치 0, 목록 밖 파일 0 |
| provenance 역추적 | 997번째마다 1,256건 → 원본 파일·SHA-256·index로 다시 찾아 1,256 / 1,256 일치 |
| **v1.0 대비 변경(레코드 단위)** | 같은 순서·같은 `rec_uid`. 변경 가능 필드와 `normalizer_version`을 가린 레코드 해시 **1,253,151건 모두 같음**. 변경 내역 C1 63 · C2 상태 30,017(+ 라벨만 181,013) · C3 246 · C4 1 = 예상과 일치, **예상 밖 변경 0** |
| 재현성 | 별도 프로세스 동시 실행: 2,459파일 중 2,458 byte-identical. 다른 1개(`n1_report.json`)는 `job_id`만 다름(확인: 그 키를 빼면 동일) |
| 자원 | 1,177.8초(19분 38초), 단일 코어, peak RSS 1,520MB, 출력 1,438,939,396B. Marek, nice 10, 재현성 실행과 동시 |
| kda · PPR | job `…-03`, `…-03-repro` 시작·완료 알림. 첫 시도 `…-02`, `…-02-repro`도 job으로는 `done`이다(정규화 자체는 성공, 검증 단계에서 멈춤) |

## 4. 첫 시도 `…-02`를 멈춘 이유
- C3 규칙을 `A\d{7}`로 선언했었다. 그런데 한방 약가에는 **`B`로 시작하는 코드 56개**(`B0001000` 등)도 있었다. 앞선 형태 집계가 첫 글자를 모두 `A`로 묶어 보여 준 탓에 놓쳤다.
- 결과: C3 190건(예상 246). 예상 밖 변경 0, 값 변경 0이었지만 검증 기준(건수 일치)을 통과하지 못해 **seal 전에 멈추고 보고했다**.
- 사용자 결정(2026-11-27): 규칙을 `[AB]\d{7}`로 넓혀 다시 실행 → `…-03`. `…-02`의 보고서·manifest·검증 결과·비교 결과는 `…-03` meta shard의 `verification/attempt-02-stopped/`에 보존했다. `…-02` 작업 출력 원본(Marek scratch, 약 2.8GB)은 삭제하지 않았다(정리는 사용자 결정).

## 5. 저장
- rsm run `k-drug-atlas-20261127-n1-normalize-03`: 23 shard(데이터셋 22 + 보고·증거 1, 2,492파일).
  - seal 전에 모든 데이터 part를 run 자신의 `OUTPUT_MANIFEST` 해시와 대조했다(`stage_tree.py`, `rsm_safe_stage`).
  - Parrot collect(913초, promoted 23) → `rsm verify` ok 23/23 → Darek backup(223초, 23) → Darek `sha256sum -c` **23/23 통과**(1.4GB) → `rsm close` → **COMPLETE**
  - v1.0 run `…-01`은 COMPLETE 23/23 그대로다
- meta shard 구성: `reports/`, `OUTPUT_MANIFEST.sha256`, `code/`(v1.1 코드·검증·저장 도구), `input/`(스냅샷 정의), `job/`·`job/repro/`(이벤트·상태·로그·5초 자원 샘플), `verification/`(verify_n1, v1.0 비교, 재현성 보고, attempt-02 증거)

# N-1 정규화 결과 보고 (2026-11-27)

- job / rsm run: `k-drug-atlas-20261127-n1-normalize-01`(재현성 검증 job `…-01-repro`)
- 입력: 논리 스냅샷 `k-drug-atlas-raw-20261127-v2`(22 데이터셋, 2,454파일, 1,253,151레코드). raw-snapshot-02와 alpha run은 **변경 없음**.
- 코드: `tools/n1/normalize_n1.py`(`norm-v1.0`), 검증 `tools/n1/verify_n1.py`. 실행 계획은 `N1_PLAN.md`.
- 원자료: `machine/n1/`(n1_report, resources, verify_n1, failures, conflicts_summary, hira_gnl_link_report, dur_rule_symmetry)

## 1. 결과 요약
| 검증 항목 | 결과 |
|---|---|
| 입력 레코드 = 출력 레코드 = 다운로드 manifest | **1,253,151 = 1,253,151 = 1,253,151**(22개 데이터셋 모두 일치. 출력 part 파일을 다시 세어 확인) |
| 정규화 성공률(레코드) | 1,253,088 / 1,253,151 = **99.995%**. 실패 필드가 있는 레코드 63건도 **삭제하지 않고 출력**했으며 `failures`에 기록 |
| 필드 상태 | ok 39,771,882 · empty 2,657,206 · nullish 587 · format_unexpected 30,264 · not_numeric 2,198 · **parse_error 63** |
| 정보 손실(무손실 복원) | 모든 레코드를 `fields[*].raw` + `raw_keys`로 다시 조립해 원본과 비교: **1,253,151 / 1,253,151 일치** |
| 문서 텍스트 보존 | 내장 문서 142,902개 파싱 실패 0, 문단 글자·숫자 수 보존 검사 **불일치 0** |
| 정규화로 생긴 키 충돌 | **0**(`normalization_induced` 0) |
| provenance 추적 | 997번째마다 1,256건을 표본으로 뽑아 `raw_path`·`raw_sha256`·`index`로 원본 파일의 해당 레코드를 다시 찾았다. 원본과 일치 **1,256 / 1,256** |
| 출력 무결성 | `OUTPUT_MANIFEST.sha256` 2,459파일 재해시 불일치 0, 목록 밖 파일 0 |
| 재현성 | 같은 코드·입력으로 별도 프로세스를 동시 실행: **2,458 / 2,459 파일 byte-identical**. 다른 1개(`n1_report.json`)는 `job_id` 필드 한 줄만 다름(실행 식별자) |
| 저장 | rsm run 23 shard(데이터셋 22 + 보고·증거 1). seal 전 검증 통과 → Parrot collect → Darek backup → verify (§6) |

## 2. 실행 자원
| 항목 | 본 실행 | 재현성 실행 |
|---|---|---|
| 시작–종료(KST) | 02:11:37 – 02:30:59 | 동시 |
| wall | **1,162.1초(19분 22초)** | 1,162.2초 |
| CPU | user 1,150.7s + sys 7.1s → 단일 코어 **99.6%** | user 1,151.8s |
| peak RSS | **1,528MB**(ps 최대 1,216MB) | 1,453MB |
| 노드 | Marek 4스레드 중 2개 사용(동시 2 실행), load1 최대 2.94, 가용 메모리 최저 3,847MB, 스왑 미사용 | |
| 출력 크기 | **1,439,078,986B(1.44GB, gzip)** | 동일(+6B, 실행 식별자) |

데이터셋별 소요: permit_detail 686.5초, dur_combination 380.3초, ingredient_detail 23.2초, hira_drug_price 19.0초, permit_list 11.4초, 나머지 합계 약 40초.
- 계획 대비: 계획은 17–20분 / 약 2GB / 약 1.2GB였고, 실제는 19.4분 / 1.53GB / 1.44GB였다.
- Ray 판단: 이 규모에서 Ray는 불필요하다. 다만 permit_detail(약 11분)은 파일 단위로 독립적이다. 재실행이 잦아지면 Marek 로컬 multiprocessing 4개로 약 3분까지 줄일 수 있다(노드 간 분산은 여전히 불필요).

## 3. 실패·예외 레코드 (삭제 없음)
| 구분 | 건수 | 원인 | 처리 |
|---|---:|---|---|
| `parse_error` | 63 | 모두 `permit_detail.REEXAM_DATE`. 실제 값이 **쉼표로 이어진 ISO 날짜 범위 목록**(예: `2021-01-28~2027-01-20,2021-12-13~2027-05-20`)으로, P1 표본에 없던 형식 | 원문 보존, `value=null`, failures 기록. norm-v1.1에서 `,` 분리 후 범위 배열로 처리하도록 제안(§7) |
| `format_unexpected` | 30,264 | ① `ENTP_NO` 5,484 ×2(permit_list·detail), `ENTRPS_PRMISN_NO` 19,049: 실제는 **1–3자리 숫자**(0으로 채우지 않음) → 형식표(`\d{4}`)가 엄격했다 ② HIRA `mdsCd` 변종 `A9999999`(한방 181), `99999999A`(약가 59), chgAf/Bf 6 ③ ATC `RO5F` 1건(숫자 0 자리에 영문 O — **원천 오타로 추정**) | 값은 변환하지 않고 그대로 둔다. ①②는 형식표만 갱신(v1.1). ③은 표시만 하고 수정하지 않는다 |
| `not_numeric` | 2,198 | QNT·LENG_*·nomNm 등의 비수치 텍스트(예: `약간`) | 원문 유지 |
| `nullish` | 587 | `-`, `N/A` 등(LINE_FRONT/BACK의 `-`는 값으로 유지) | `value=null`, `empty_kind`에 원래 표기 |

## 4. 원본 중복과 키 충돌 (구분 결과, 레코드 제거 없음)
| 데이터셋 | source_duplicate(내용 동일) | key_conflict(키 같고 내용 다름) | 그룹 최대 크기 |
|---|---:|---:|---:|
| dur_combination (DUR_SEQ, ITEM, MIX_ITEM) | 0 | **3,480** | 4 |
| dur_pregnancy | 78 | 0 | 2 |
| dur_dose | 1 | 0 | 2 |
| dur_age | 0 | 8 | 2 |
| dur_duplication | 0 | 3 | 2 |
| easy_drug (itemSeq) | 0 | 13 | 3 |
| hira_ingredient_classification_alpha | 8 | 0 | 2 |
| recall_drug_list | 5 | 1 | 3 |
| recall_drug_detail | 0 | 1 | 2 |
| recall_etc_list | 30 | 14 | **49** |
| recall_etc_detail | 0 | 50 | 6 |
| 합계 | 122 | 3,570 | |

- source_duplicate 122개 그룹 = P1의 완전 중복과 같다. 모든 행을 보존했고, 같은 `content_hash`로 식별된다.
- key_conflict는 자연키 정의로는 구분되지 않는 서로 다른 원본 행이다(예: dur_combination 3,480건은 같은 규칙·제품쌍에 변경일 등이 다른 행). 모두 보존하며, 통합 단계(N-2/N-3)에서 키 정의를 보완할 근거가 된다.

## 5. HIRA 성분코드 (변환 없음)
| 상태 · 코드 형식 | 코드 수 | 약가 행 수 |
|---|---:|---:|
| linked · current_9 (`\d{6}[A-Z]{3}`) | 12,582 | 91,429 |
| linked · current_9_alpha5 (`5300A4COS`형) | 19 | 23 |
| **unlinked · legacy_8** (`A0093201`형) | **1,473** | 2,908 |
| unlinked · current_9 (`502200ATB`) | 1 | 1 |
| unlinked · numeric_7 (`0182401`) | 1 | 1 |
| **연결률** | 12,601 / 14,076 = **89.52%** | |

- 성분약효정보 쪽 코드는 current_9 15,764 / current_9_alpha5 22 / letter_first_9 4,725(alpha 보완분)이다. letter_first_9는 약가에서 쓰이지 않는다.
- 공식 매핑 근거가 없으므로 legacy_8을 9자리로 맞추거나 변환하지 않는다. 미연결 행은 그대로 두고 `code_class`로만 원인을 분류한다. 추가 API·외부 매핑은 사용하지 않았다.

## 6. DUR 병용금기 (원본 보존 + 규칙 주석)
- `dur_combination` 출력에는 원본 789,716행이 그대로 있다(1행 = 1 정규화 레코드, DUR_SEQ·MIXTURE_DUR_SEQ·경고문·비고 원문 보존).
- `dur_rule_symmetry.json`(838개 규칙): `reverse_rule_ids`, `mirror_status`(**exact 676 / partial 162**), `same_ingr_pair_rule_ids`(같은 성분쌍의 다른 규칙이 있는 규칙 **192**), `reverse_same_content`, `product_pairs`. 역방향 규칙이 2개 이상인 규칙 192.
- 부분 대칭 규칙은 병합하지 않는다. 무방향 그래프는 `NORMALIZATION_INTEGRATION_v2.md` §4.3의 **파생 뷰**로만 설계하며 N-3에서 생성한다(이번 범위 밖).

## 7. norm-v1.1 개선 제안 (실행은 별도 승인)
1. `REEXAM_DATE`: `,`로 나눈 범위 목록 → `[{start,end}]`. 63건 해소 예상.
2. `ENTP_NO`, `ENTRPS_PRMISN_NO`: 형식을 `\d{1,4}`로 갱신(값은 그대로).
3. `mdsCd`: `A\d{7}`, `\d{8}[A-Z]` 형식 추가(값은 그대로).
4. ATC `RO5F`: `suspected_typo=true` 표시만 하고 수정하지 않는다.
- v1.1은 새 run(`…-n1-normalize-02`)으로 만든다. `-01`은 불변으로 유지한다.

## 8. 작업 이벤트 보존 (Sandbox 재사용)
- 실제 job 이벤트(`kda-event/v1`)를 rsm run의 meta shard `job/events.jsonl`, `job/repro/events.jsonl`에 보존했다. 함께 들어 있는 것: state, log, 5초 자원 샘플, stdout.
- P1(`-01` 실패, `-02` 성공)과 N-1의 이벤트를 합치면 start / progress / done / fail / superseded 사례가 모두 있다 → `SANDBOX_TEST_PLAN.md` S0-3 픽스처로 사용한다.

## 9. kda 개선
- 같은 lineage(뒤 번호만 다른 job id)·kind의 이후 시도가 성공하면 이전 실패를 `failed_superseded`로 분류한다. `kda jobs` / `progress` / `logs` / `report`에는 그대로 보이고 HEALTH에서는 제외한다.
- 확인: P1 `-01` → `failed_superseded (by …-02)`, HEALTH OK, `kda logs …-p1-profile-01`로 실패 로그 조회 가능.

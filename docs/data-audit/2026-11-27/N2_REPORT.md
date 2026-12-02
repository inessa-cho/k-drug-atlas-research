# N-2 엔터티·코드 테이블 결과 보고 (2026-11-27 실행)

- rsm run: **`k-drug-atlas-20261127-n2-er-01`** (er-v1.0) — **COMPLETE**, Parrot 확정본 + Darek 백업(`sha256sum -c` 2/2 통과)
- 입력: **`k-drug-atlas-20261127-n1-normalize-03`**(norm-v1.1, `N1_V11_REPORT.md`). v1.0 run `…-01`은 그대로다
- 계획·결정: `N2_PLAN.md`(D1 변경: v1.1 먼저. D2·D3·D4 기본안). 코드: `tools/n2/build_er.py`, `verify_n2.py`(commit `a582e70`에서 실행)
- 범위 밖으로 둔 것: N-3–N-5, 추가 API 호출, 외부 매핑, 임베딩, RAG. ATC 참조 CSV는 열지 않았다

## 1. 결과 요약
| 항목 | 결과 |
|---|---|
| 품목 | **78,438**(P1과 같음): in_permit 42,719 · ingredient_detail_only 31,852 · pill_only 3,581 · recall_only 286 · referenced_only 0 |
| 테이블 | 21개, 합계 1,697,748행(§3) |
| 공식 코드 연결 | 허가 EDI 21,703 중 HIRA 21,700 · 약가 일반명코드 14,076 중 12,601(89.52%) · permit_detail 주성분 M코드 5,578 중 정의 5,488 · ATC 2,226종 |
| 비공식 후보 | D2 `dm_cooccurrence` 1,545쌍(D 943, M 1,433) · D3 `class_crosswalk_candidate` 271행(후보 261, 미매칭 10). 모두 `official=0` |
| 검증 | V1–V8 **전부 통과**(§5). 재현성: 23개 파일과 sqlite 파일까지 byte-identical |
| 자원 | 315.2초(5분 15초), 단일 코어, 프로세스 peak RSS 1.93GB(ps 5초 표본; 내부 `ru_maxrss` 1,516MB), 출력 462.7MB |

## 2. 입력 확인 (V1)
- `rsm verify k-drug-atlas-20261127-n1-normalize-03` ok 23/23, 각 shard `.COMPLETE` digest = ledger digest(불일치 0). 기록은 meta shard `input/input_ref.json`
- 실제로 연 파일 2,451개, 모두 입력 run 안. 금지 경로(ATC 참조) 0(V8)

## 3. 테이블 (행 수)
| 테이블 | 행 | 테이블 | 행 |
|---|---:|---|---:|
| product | 78,438 | dur_ingredient | 984 |
| product_source | 303,404 | product_dur_ingredient | 49,827 |
| product_attr_variant | 144 | drug_class | 422 |
| claim_code | 97,887 | product_class | 135,586 |
| product_claim_code | 76,392 | atc_code | 2,226 |
| gnl_code | 21,986 | product_atc | 40,583 |
| gnl_component | 60,910 | dm_cooccurrence (D2, 비공식) | 1,545 |
| claim_code_gnl | 94,362 | class_crosswalk_candidate (D3, 비공식) | 271 |
| material | 14,523 | unlinked | 46,243 |
| ingredient_row | 125,592 | build_meta | 5 |
| product_material | 546,418 | | |

## 4. 연결·미연결·충돌
| 대상 | 결과 | 처리 |
|---|---|---|
| HIRA 구형 8자리 gnlNmCd | 1,473코드 `price_only_unlinked`, `code_class=legacy_8` | 변환·패딩 없음. `unlinked.gnl_price_only` 1,475(current_9 `502200ATB`, numeric_7 `0182401` 포함) |
| 허가 EDI 중 HIRA에 없음 | 3 | `claim_code(source=mfds_reference_only, in_hira=0)` |
| HIRA 청구코드 중 MFDS에 없음 | 73,536 | `in_mfds_any=0`, 품목 연결 없음 |
| 허가에 없는 품목 | 35,719 | 품목으로 두고 category로 구분, `unlinked.item_not_in_permit` |
| 정의 없는 M코드 | 9,024 | `material(defined=0)`. 대부분(8,935) permit_detail `INGR_NAME`(첨가제 포함 전체 성분)에서 온 코드다. 주성분(`MAIN_ITEM_INGR`)은 90 |
| 코드 없는 성분 표기 | 32(permit_detail 주성분 23, DUR 9) | 연결하지 않고 건수만 보고 |
| 분류 미매칭 | MFDS 10행 + HIRA쪽 12 = `unlinked.class_unmatched` 22 | D3 후보에 `status=unmatched` |
| 같은 출처 안의 값 충돌 | recall_drug_detail의 품목명 2품목 | **고르지 않음**: `product.item_name=null`, `conflict_attrs`, 모든 값을 `product_attr_variant`에 |
| 출처 간 표기 차이 | 72품목(품목명) | 정본 출처 값 유지 + 변형 144행(값·출처·rec_uid) |
| REEXAM_DATE | ok 449(쉼표 목록 63 포함, 기간 배열) · empty 42,270 · 허가 외 품목 35,719 | v1.1 값 그대로(`reexam_periods`), 해석 불가 0 |
| ATC `RO5F` | `suspected_typo=letter_O_for_digit_0` | 수정하지 않음 |
| DUR | 성분 엔터티 984, 품목 소속 49,827 | 관계·금기·경고문은 만들지 않음(N-3). 부분 대칭 규칙·복수 경고문 정책은 `N2_PLAN.md` §6 |

- **D2·D3는 실험용이다.** 별도 테이블에 출처(datasets), 근거(basis), 방법(method), `official=0`, `status`를 기록했다. 공식 엔터티 병합, 기본 검색, 의약품 안전성 판단에는 쓰지 않는다.

## 5. 검증 (`verify_n2.py`, 별도 프로세스, 201초)
| # | 결과 |
|---|---|
| V1 입력 | ok 23/23, digest 일치 |
| V2 귀속 | 사용한 20개 데이터셋의 모든 레코드가 산출 행에서 참조됨. dur_combination 789,716건은 양쪽(품목·병용 품목) 집계가 정확히 789,716씩. 알 수 없는 rec_uid 0 |
| V3 코드 무변환 | 위반 0(입력 코드 값 216,325종과 대조) |
| V4 기준 수치 | P1과 전부 일치(차이 0) |
| V5 sqlite | `integrity_check` ok, `foreign_key_check` 0, sqlite 행 수 = jsonl 행 수(21개) |
| V6 provenance | 997번째마다 589행: 산출 행 → N-1 레코드 → Parrot 원본 파일(SHA-256, index) 역추적 589/589 |
| V7 재현성 | 동시 실행 결과와 23개 파일 byte-identical, 테이블 digest 같음, **sqlite 파일도 byte-identical** |
| V8 입력 범위 | 위 §2 |

## 6. 저장
- 작업 위치: Parrot rsm staging 안의 run 폴더(`~/.cache/research-staging/k-drug-atlas-20261127-n2-er-01/.work`). `/tmp`·다른 노드 미사용, Ray 미사용
- shard-0001 `er.sqlite` + `tables/*.jsonl.gz` 22파일(462.6MB). shard-0002: 보고서, manifest, 코드, 입력 참조, job 이벤트·상태·자원 표본(본·재현), 검증 결과(25파일)
- seal 전 SHA-256 대조 → collect → `rsm verify` ok 2/2 → Darek backup → Darek `sha256sum -c` 2/2 → `rsm close` → COMPLETE
- 정정: meta shard의 `verification/ps_peak.txt`는 표본 파일이 두 프로세스를 함께 기록해 두 줄 모두 1,931,096KB로 적혀 있다. 프로세스별 실제 peak는 본 실행(pid 3020150) 1,931,096KB, 재현 실행(pid 3020151) 1,553,208KB다(같은 shard의 `job/*resource_samples.txt` 원자료로 확인)

## 7. kda · PPR 모니터링
- `kda jobs`/`progress`로 진행을 추적했다(예: `14/24 steps · load:dur_combination` → `23/24 · export`).
- PPR 알림(실제 그룹):
  - N-2: 시작 2 · 완료 2 · 📦 백업 완료 1
  - norm-v1.1: `-02` 시작·완료 각 2, `-03` 시작 1 · 완료 2 · 📦 3, 스모크 `smoke-n1v11` 시작·완료
- `-03-repro` 시작 알림은 Telegram 연결 재설정(`ConnectionResetError`)으로 **전달이 불확실**했다. 정책대로 재전송하지 않았고, 다음 알림(`-03` 완료)에 "누락 가능 1건"이 붙었다.
- 발견(관제 개선 후보, 이번에는 변경하지 않음): 23 shard 백업이 watcher 회차 3번에 걸치면서 `📦 백업 완료`가 3건(shard 수만 다름)으로 나뉘었다. run 단위로 묶으려면 notifier 수정이 필요하다(현 버전 고정 방침에 따라 보류).

## 8. 남은 정리(사용자 결정)
| 위치 | 내용 | 크기 |
|---|---|---|
| Parrot `~/.cache/research-staging/k-drug-atlas-20261127-n2-er-01/.work` | N-2 본·재현 빌드, 번들 | 883MB |
| Marek `~/research-scratch/temporary/n1v11-work` | v1.1 첫 시도 `-02`·`-03` 작업 출력(본·재현), 다이제스트 | 5.5GB |
| Parrot `~/.cache/kda-work` | v1.0 다이제스트(40MB), rsm 결과 JSON, 스모크 출력 | 60MB |
- 확정본은 Parrot·Darek에 있고 체크섬 검증을 마쳤다. 위 항목은 모두 재생성 가능한 작업 파일이다.

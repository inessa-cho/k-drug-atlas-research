# N-5 문서 추출 · 청킹 결과 보고 (2026-11-28)

- rsm run: **`k-drug-atlas-20261128-n5-chunks-02`** (n5-v1.1, 청크 집합 `struct-article-v1` `8c40818decf3`) — **COMPLETE**. Parrot 확정본 2.2GB, Darek 백업 shard별 `sha256sum -c` 3/3 통과
- 입력: `n1-normalize-03`(permit_detail · easy_drug 96파일), `n3-dur-recall-01`(dur_rule · dur_item_flag · recall_row). 실행 전 `rsm verify` 23/23 · 2/2, shard digest는 `input/input_ref.json`(-01과 같음)
- 계획·결정: `N-5_PLAN.md`(H1–H3 기본안 승인), Ray 판단은 `N5_RAY_BENCHMARK.md`(Ray 미사용, 로컬 4프로세스). 코드: `tools/n5/`(commit `5b8573d`에서 실행)
- 먼저 실행한 `-01`(n5-v1.0)은 검증 V6 실패로 **seal하지 않고 중단**했다(§6). 사용자 결정에 따라 제목만 있는 조항을 heading 단위로 추가한 v1.1로 다시 실행했다
- 범위 밖으로 둔 것: 토크나이저 측정(H4, 별도 승인), 임베딩, 검색 인덱스, RAG, 추가 API 호출. ATC 참조 CSV는 열지 않았다

## 1. 결과 요약
| 항목 | 결과 |
|---|---|
| 문서 | 172,321 = N-1 문서 필드 144,902(EE · UD · NB 42,718, PN 14,748, e약은요 27,926) + 짧은 텍스트 문서 1,493(서로 다른 텍스트마다 하나, 연결 28,559) |
| 단위 | 4,141,231 = 문단 4,095,391(N-1 문단 수와 같음) + **heading 45,840**(제목만 있는 조항 45,663 · 섹션 177) |
| 청크 | 975,813(위치 기준), 서로 다른 본문 176,104(8,434만 자). text 929,635 · split 46,042 · table 136 |
| 청크 길이 | 최대 1,000자, 중앙값 411, p90 969. 1,000자 초과 0, 강제 절단(hard_cut) 3,707 |
| 검증 | V1–V8 **전부 통과**. 재현성: 11개 파일 byte-identical(sqlite 포함) |
| 자원 | 본 567초 · 재현 396초(순차), 4프로세스, peak RSS 5.75GB, 검증 487초. 출력: shard-0001 1.6GB · shard-0002 589MB |

## 2. 출력
- shard-0001 추출: `n5_extract.sqlite`, `extract/{doc,doc_link,doc_unit,unit_text}.jsonl.gz`. 단위 텍스트는 `unit_text`에 해시로 한 번만 둔다(서로 다른 486,732)
- shard-0002 청크: `n5_chunks.sqlite`, `chunks/{chunk_set,chunk_text,chunk}.jsonl.gz`. 본문은 `chunk_text`에 content-addressed로 한 번만(H2)
- shard-0003: reports, OUTPUT_MANIFEST, code, input_ref, job(본·재현), verification(V1 · verify_n5 · 시험 실행 · **-01 중단 기록** `attempt-01-stopped/`)
- 문서 유형별 청크: NB 710,823 · UD 101,649 · EE 71,216 · PN 62,703 · e약은요 27,929 · 짧은 텍스트 1,493

## 3. heading 단위 (n5-v1.1에서 추가)
- 규칙: 문단이 없는 조항, 또는 조항과 문단이 모두 없는 섹션의 제목이 비어 있지 않으면 그 제목을 단위 하나(`kind = heading`, `para_no = null`)로 만든다. 문단이 있는 조항의 제목은 지금처럼 청크의 맥락 필드(`article_title_raw`, `heading_norm`)에만 둔다
- 본문: N-1이 문단 `raw_text`에서 `text`를 만든 규칙을 그대로 쓴다(`normalize_n1.para_to_struct`와 같은 코드, 예: `B<sub>1</sub>` → `B_1`, `&nbsp;` → U+00A0, 태그가 아닌 `<`는 그대로). 원문 제목은 다르면 `raw_text`에 남긴다. 실제 제목 45,840개 모두 N-1 함수 결과와 같음을 확인했다
- 공백뿐인 제목 17개는 단위를 만들지 않았다. 텍스트가 전혀 없는 문서는 PN 100개뿐이다(단위 0, 청크 0)
- 청킹: heading 단위는 조항마다 따로 묶이므로 각각 청크 하나가 된다. **-01의 청크는 (문서, 본문, 종류) 기준으로 하나도 바뀌지 않았고**, 새로 생긴 청크는 정확히 45,840개다

## 4. 검증 (`verify_n5.py`, 별도 프로세스, n5_core를 import하지 않고 N-1을 직접 순회)
| # | 결과 |
|---|---|
| V1 입력 | `rsm verify` 23/23 · 2/2 |
| V2 개수 | 문서 유형별 수가 N-1과 같음, 단위 4,141,231 = 기대값, 빠진·남는 문서 0 |
| V3 텍스트 보존 | 문단 텍스트 · raw · 표 셀 불일치 0. heading 45,840: 위치 · 원문 제목 · 글자(문자·숫자) 보존 불일치 0. 청크 본문 = 단위 텍스트(연결 · 분할 조각 · 표 행) 불일치 0 |
| V4 경계 | 비어 있지 않은 단위는 모두 정확히 한 청크에. 빈 문단 372개만 청크 없음. 1,000자 초과 0 |
| V5 ID | text_hash · text_id 재계산 일치, chunk_id 중복 0, n_chars 일치 |
| V6 provenance | 표본 342: 청크 → 단위 → 문서 → N-1 레코드 → 원본 파일 342/342. 짧은 텍스트 연결 583/583, 연결 수 28,559 = N-3 기대값 |
| V7 재현성 | 11개 파일 byte-identical |
| V8 입력 · sqlite | N-1은 permit_detail · easy_drug 96파일만, N-3은 3개 표만, 금지 경로 0, `integrity_check` ok |

## 5. 계획과 다른 점
| 항목 | 계획 | 실제 | 이유 |
|---|---|---|---|
| 추출 단위 | 문단만 | 문단 + heading 45,840 | -01에서 제목에만 내용이 있는 조항(약 261만 자)이 빠진 것을 찾았다. 사용자 결정(제목만 있는 조항 → 단위) |
| 실행 | -01 | -02 | -01은 seal 전에 중단했다(§6) |
| Ray | 벤치마크 후 결정 | 미사용, 로컬 4프로세스 | B2 5.2초 vs Ray 3노드 79–242초. 결과 전송이 병목(`N5_RAY_BENCHMARK.md`) |
| 서로 다른 청크 본문 | 20–30만(추정) | 176,104 | 문서 중복률이 추정보다 높았다 |
| peak RSS | 1.5–2.5GB | 5.75GB | 전체 단위·청크를 모아 정렬한 뒤 내보낸다. 스왑이 없어 본·재현을 **순차로** 실행했다 |
| V7 | 동시 실행 비교 | 순차 실행 비교 | 위 메모리 때문 |
| V3 기준 | 단위 = 문단 | 단위 = 문단 + heading | heading 검사를 추가했다. V6은 텍스트가 전혀 없는 문서를 실패로 세지 않는다 |

## 6. -01 중단 기록 (`k-drug-atlas-20261128-n5-chunks-01`, n5-v1.0, commit `80ff405`)
- 빌드와 재현은 성공(byte-identical)했고 V2–V5 · V7 · V8은 통과했다. V6에서 표본 342 중 14개 문서에 단위가 없어 실패했다
- 원인: N-1 구조에서 문단 없이 제목에만 내용이 있는 조항 45,663개(EE 25,275 · UD 12,559 · NB 7,496 · PN 333, 문서 약 19,706개)와 조항 없는 섹션 177개. 그중 6,228개 문서는 내용이 그것뿐이었다. V3은 문단만 비교해서 이를 잡지 못했다
- 처리: seal · collect 하지 않았다. 예약은 TTL로 자동 해제됐고 `rsm close`를 실행했다(shard 0, 상태 OPEN). 검증 결과 · 요약 · 매니페스트는 -02 shard-0003 `verification/attempt-01-stopped/`에 있다

## 7. 저장 · 모니터링
- 순서: 시험 실행(3파트, 알림 없음, 검증 통과) → 본 · 재현 → 검증 → seal 전 SHA-256 대조(52파일) → collect → `rsm verify` 3/3 → Darek backup → Darek `sha256sum -c` 3/3 → close → COMPLETE
- 남은 공간: Parrot `research` 107GB, Darek 35GB
- PPR(실제 그룹): 시작 2 · 완료 2 · 📦 백업 완료 1 (kda job `…-n5-chunks-02`, `-repro`, kind `n5-chunk`). 미전송 0. -01도 시작 2 · 완료 2가 나갔다

## 8. 남은 정리(사용자 결정)
- Parrot `~/.cache/research-staging/k-drug-atlas-20261128-n5-chunks-01/.work`(4.2GB): -01 본 · 재현 빌드. 기록은 -02 shard-0003에 옮겼다
- Parrot `~/.cache/research-staging/k-drug-atlas-20261128-n5-chunks-02/.work`: -02 본 · 재현 · 시험 빌드와 증거 사본. 확정본은 Parrot과 Darek에 있다
- Parrot `~/.cache/kda-bench/n5-20261128/`(벤치마크 결과, 비교용 `normalize_n1.py` 사본), Marek `~/research-scratch/temporary/n5-bench-20261128/`(125MB)
- Parrot `~/.local/lib/kda-n5.80ff405`: 이전 배포본(n5-v1.0)
- 다음 단계: 토크나이저 측정(H4)은 파일명 · 출처 · 크기를 밝혀 별도 승인을 받는다

### 8.1 정리 결과 (2026-11-28 16:5x KST, 사용자 지시)
- 정리 전 확인
  - `rsm verify -02` ok 3/3
  - Darek 백업 `sha256sum -c`: shard-0001 6, shard-0002 5, shard-0003 44파일 모두 ok
  - -01 실패 증거: staging 원본과 shard-0003 `verification/attempt-01-stopped/`의 매니페스트 · stdout · summary · job_state · verify_n5(.json, stderr)가 모두 같음(`cmp`)
  - -02 staging의 본 · 재현 OUTPUT_MANIFEST, stdout, resources, verify, smoke verify, attempt-01 디렉터리가 FINAL shard-0003과 같음
- 벤치마크 원본 측정값은 다른 곳에 사본이 없어 지우기 전에 저장소 `machine/n5-bench/`로 옮겼다. 파일은 B1–B4b, parts, rel, sha 목록, smoke.verify, eq_titles.py이고 `SHA256SUMS`가 원격 해시와 같다
- 삭제한 것
  - Parrot staging `…-n5-chunks-01`(4.42GB), `…-n5-chunks-02`(4.60GB). 둘 다 `.work`만 있었다
  - Parrot `~/.cache/kda-bench/n5-20261128`(63MB)
  - Marek `temporary/n5-bench-20261128`(130MB). 파일이 읽기 전용이라 이 디렉터리에만 `chmod u+w`를 한 뒤 지웠다
- 남긴 것
  - `~/.local/lib/kda-n5.80ff405`(이전 배포본, 지시대로 유지)
  - -01 rsm run 기록(OPEN, shard 0)
  - 이번 목록에 없던 Marek `temporary/p0c-20261126`(30KB), Parrot staging의 N-2 · N-3 · N-4 빈 run 디렉터리
  - 주의: -01의 `ps` 자원 샘플(`.resources.txt` 84KB · 85KB)은 attempt-01 기록에 들어 있지 않았는데 `.work`와 함께 지워졌다. -01의 자원 수치는 이제 남아 있지 않다. 실패 증거(V6 결과, 매니페스트, stdout, job_state)는 영향이 없고, 이 보고서의 자원 수치(§1)는 -02 값이라 shard-0003 `job/resource_samples.txt`에 있다
- 정리 후 `rsm df`: Parrot 112.5G 가용 / 예산 92.5G, Darek 14.1G, Marek 73.9G(rsm 표기는 GiB)

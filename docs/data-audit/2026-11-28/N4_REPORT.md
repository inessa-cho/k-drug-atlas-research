# N-4 통합 품목 뷰 · 지식 그래프 결과 보고 (2026-11-28)

- rsm run: **`k-drug-atlas-20261128-n4-kg-01`** (n4-v1.0, profile `core`) — **COMPLETE**. Parrot 확정본 1.45GB, Darek 백업 shard별 `sha256sum -c` 2/2 통과
- 입력: `n1-normalize-03`(norm-v1.1, permit_detail 86파일만), `n2-er-01`, `n3-dur-recall-01`. 실행 전 `rsm verify` 23/23 · 2/2 · 2/2, shard digest는 `input/input_ref.json`
- 계획·결정: `N-4_PLAN.md`(G1–G3 기본안 승인). 코드: `tools/n4/build_n4.py`, `verify_n4.py`, `run_n4.sh`(commit `ac6d25d`에서 실행)
- 범위 밖으로 둔 것: N-5, 추가 API 호출, 임베딩, 검색 인덱스, RAG, 그래프 DB 설치·적재, Neo4j/GraphML/RDF 내보내기. ATC 참조 CSV는 열지 않았다

## 1. 결과 요약
| 항목 | 결과 |
|---|---|
| 노드 | 14종 318,213 |
| 엣지(공식) | 21종 1,393,053 — 파생 엣지(CONTRAINDICATED_WITH 366, DUR_COMBINATION_WITH 319,657)는 `derived=true` |
| 엣지(비공식, 별도 파일) | CANDIDATE_SAME_SUBSTANCE 1,545 · CANDIDATE_SAME_CLASS 261, 모두 `official=false` |
| 품목 뷰 | 78,438행(품목 전부) |
| 검증 | V1–V9 **전부 통과**. 재현성: 8개 파일과 sqlite까지 byte-identical |
| 자원 | 본 279초 · 재현 296초(순차), 단일 코어, peak RSS 5.6GB, 검증 448초. 출력: sqlite 1.33GB, graph/ 100MB, product_view 20MB |

## 2. 노드
| 타입 | 수 | 타입 | 수 |
|---|---:|---|---:|
| Product | 78,438 | DrugClass | 422 |
| Company | 1,105 | AtcCode | 2,226 |
| ClaimCode | 97,887 | DurRule | 838 |
| GenericCode | 21,986 | DurFlag | 37,367 |
| GenericComponent | 60,910 | DurCategory | 9 |
| Material | 14,523 | DurDuplicationGroup | 268 |
| DurIngredient | 1,101 (N-2 984 + 조건 목록에만 있는 117) | RecallEvent | 1,133 |

## 3. 엣지
| 타입 | 수 | 타입 | 수 |
|---|---:|---|---:|
| CONTAINS_MATERIAL | 507,710 | FLAG_ON | 37,367 |
| DUR_COMBINATION_WITH | 319,657 | FLAG_INGREDIENT | 35,172 |
| HAS_GENERIC_CODE | 94,362 | FLAG_CONDITION | 10,773 |
| MADE_BY | 77,692 | IN_CATEGORY | 38,205 |
| IN_CLASS | 69,698 | IN_GROUP | 7,095 |
| HAS_COMPONENT | 60,910 | REVERSE_OF | 1,802 |
| LISTS_DUR_CATEGORY | 41,637 | RECALL_OF | 1,133 |
| HAS_ATC | 40,583 | SAME_INGREDIENT_PAIR_AS | 964 |
| HAS_CLAIM_CODE | 24,351 | RULE_FROM / RULE_TO | 838 / 838 |
| HAS_DUR_INGREDIENT | 21,900 | CONTRAINDICATED_WITH | 366 |

- 같은 연결이 여러 출처에 있으면 엣지 하나로 묶고 출처를 모두 남겼다. 묶는 기준: 청구코드는 (품목, 코드), 성분은 (품목, M코드, 역할), 분류는 (품목, 체계, 코드), DUR 성분은 (품목, D코드). `bases`, `datasets`, `n_records_by_dataset`, `prov.rec_uids`에 출처를 모두 둔다.
- 성분은 역할(main · listed · ingredient_detail · dur_main_ingr)마다 엣지가 따로다. DUR 규칙은 DUR_SEQ마다 노드, 단일 품목 DUR 레코드는 레코드마다 노드, 회수는 사건마다 노드다. 경고문이 다르면 성분쌍 엣지를 나눴다. 제품쌍 엣지에는 규칙·경고문·비고를 모두 목록으로 두었다.
- 조건 성분(FLAG_CONDITION)은 원문 코드 체계대로 연결했다. D코드는 DurIngredient, M코드는 Material로 가고, 서로 변환하지 않았다(불일치 0).

## 4. 품목 뷰 (`product_view.jsonl.gz`, sqlite `product_view`)
- 블록: identity(출처별 변형 값 포함) · permit_status · claim_codes(코드별 급여 상태, 일반명 연결 상태) · ingredients(역할별, DUR 성분) · classes(체계별) · atc · dur(병용금기 요약, 단일 품목 레코드 전체, 유형 목록) · recalls(사건, list 행 대응 상태, 제공 범위 주석) · status_summary · documents · provenance
- 상태는 따로 둔다: `permit`(허가 42,719, 나머지 35,719는 `not_in_permit`), `reimbursement`(청구코드별), `recall_events`(건수), `sale_suspension: "no_source_data"`.
- 문서: 허가 품목 42,719 중 EE · UD · NB 42,718, PN 14,748. e약은요는 rec_uid 목록이다. `chunks`는 N-5 뒤에 연결하므로 지금은 비어 있다.
- 병용금기 상대 품목 목록은 뷰에 넣지 않았다. 상대 품목 수, 규칙, 경고문, 비고와 함께 `n3.dur_product_pair`와 그래프 엣지를 참조로 둔다(상대 품목은 최대 1,316개).

## 5. 공식 · 비공식, 미연결 · 충돌
- 비공식 후보는 `graph/edges_unofficial.jsonl.gz`와 sqlite `edge_unofficial`에만 있다. 기본 그래프와 품목 뷰에서 비공식 엣지는 0이다(V5). 매칭되지 않은 분류 후보 10개는 엣지로 만들지 않았다.
- N-2 `unlinked` 46,243행은 모두 해당 노드의 `props.unlinked`로 옮겼다(붙지 않은 행 0): Product 35,719 · Material 9,024 · GenericCode 1,475 · DrugClass 22 · ClaimCode 3. 지운 노드는 없다.
- 값이 충돌하는 품목 2개는 속성을 비운 채 `conflict_attrs`와 변형 값을 그대로 두었다. 충돌 회수 사건 51은 `conflict=1`이고, 모호한 list 행은 연결하지 않고 상태만 두었다.
- Company는 사업자번호로만 만들었다(G1). 이름이 둘 이상인 사업자번호 14개는 이름을 모두 남겼다. 사업자번호가 없는 746품목은 MADE_BY 엣지가 없고, 업체명은 품목 속성에만 있다.

## 6. 검증 (`verify_n4.py`, 별도 프로세스, 기대값은 N-2/N-3 sqlite에서 SQL로 다시 계산)
| # | 결과 |
|---|---|
| V1 입력 | `rsm verify` 23/23 · 2/2 · 2/2 |
| V2 개수 | 노드 14종 · 엣지 21종 · 비공식 2종 모두 출처 집계와 같음 |
| V3 엣지 | 끊어진 엣지 0, ID 중복 0, 모든 엣지 ID를 (type, src, dst, 구분값)으로 다시 계산해 일치 |
| V4 품목 뷰 | 78,438행. 품목마다 블록 내용(코드 집합)이 그래프 이웃과 같음(불일치 0) |
| V5 분리 | 기본 그래프 비공식 0, 비공식 파일 공식 0, 품목 뷰의 후보 언급 0 |
| V6 코드 · 상태 | 노드 키 집합이 출처와 같음. D/M 불일치 0. 허가 42,719 · 급여 97,884가 출처와 값까지 같음. 교차 속성 0, 판매중지 상태 0 |
| V7 provenance | 표본 3,428: 출처 행 3,428/3,428, rec_uid 2,973/2,973, 원본 파일까지 2,960/2,960, item_seq 2,002/2,002 |
| V8 재현성 | 8개 파일 byte-identical(sqlite 포함) |
| V9 sqlite · 입력 | `integrity_check` ok, sqlite 개수 = JSONL 개수, sqlite에서도 끊어진 엣지 0. N-1은 permit_detail 86파일만, 금지 경로 0 |

## 7. 계획과 다른 점 (데이터 변경은 없음)
| 항목 | 계획 | 실제 | 이유 |
|---|---|---|---|
| DurIngredient | 1,199 (984 + 215) | 1,101 (984 + 117) | 계획의 215는 조건 목록의 D코드 전체였다. 그중 98개는 이미 N-2에 있어 새 노드는 117개다 |
| IN_CLASS | 약 12만 | 69,698 | 계획은 출처 행 수(135,586)로 추정했다. 엣지는 (품목, 체계, 코드)마다 하나이고 출처는 `datasets`에 모았다 |
| 엣지 합계 | 약 145만 | 1,393,053 | 위 IN_CLASS 차이 때문 |
| IN_CATEGORY | DurFlag → 유형 | 추가로 DurRule → 병용금기 838 | 병용금기 유형 노드도 규칙과 연결되게 했다 |
| peak RSS | 3–4GB | 5.6GB | 표와 품목 뷰를 동시에 메모리에 둔다. Parrot에 스왑이 없어 본·재현을 **동시가 아니라 순차로** 실행했다(시간 +5분) |
| sqlite 크기 | 0.6–0.9GB | 1.33GB | 엣지 속성(JSON)과 인덱스. rsm 예약 3G 안이다 |
| 입력 읽기 | N-2/N-3 sqlite | N-2/N-3 정본 JSONL 표 | 값의 형식(정수, 목록)을 그대로 쓰려고 바꿨다. 검증은 sqlite로 해서 둘을 독립적으로 대조했다 |

## 8. 저장 · 모니터링
- shard-0001: `n4.sqlite`, `graph/{nodes,edges,edges_unofficial}.jsonl.gz`, `graph/graph_schema.json`, `product_view.jsonl.gz`
- shard-0002: reports, OUTPUT_MANIFEST, code, input_ref, job(본·재현), verification(V1 · verify_n4 · smoke)
- 순서: seal 전 SHA-256 대조(36파일) → collect → `rsm verify` 2/2 → Darek backup → Darek `sha256sum -c` 2/2 → close → COMPLETE
- 시험 실행: permit_detail 3파트로 한 번(알림 없이) 돌려 검증기를 확인했다. 그 결과도 같은 `.work`에 있다
- PPR(실제 그룹): 시작 2 · 완료 2 · 📦 백업 완료 1 (kda job `…-n4-kg-01`, `-repro`, kind `n4-kg`). 미전송 0

## 9. 남은 정리(사용자 결정)
- Parrot `~/.cache/research-staging/k-drug-atlas-20261128-n4-kg-01/.work`(4.1GB): 본 · 재현 · 시험 빌드와 증거 사본. 확정본은 Parrot과 Darek에 있고 검증을 마쳤으며, 다시 만들 수 있다

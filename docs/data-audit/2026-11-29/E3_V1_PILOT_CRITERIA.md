# E3 V1 파일럿 — 품질 통과 기준과 실행 규칙 (실행 전 확정, 2026-11-29)

이 문서는 파일럿을 제출하기 **전에** 고정한다. 기준은 파일럿 결과를 본 뒤 바꾸지 않는다. 바꿔야 한다면 변경 사유와 날짜를 이 문서에 추가하고, 원래 기준에 따른 판정도 함께 보고한다.

## 1. 대상과 설정
- 표본: `pilot_plan.jsonl`(rsm `k-drug-atlas-20261129-e3-data-draft-03`).
  - sentinel 100: known_positive 40(영어 8), known_negative 30, keyword_trap 30
  - curated 실제 300쌍
- 판정자(OpenRouter Batch, 원 제공자 고정, fallback 금지)

  | 판정자 | 모델 slug | 날짜 고정 버전 | provider.only |
  |---|---|---|---|
  | Gemini 4 Argon | `google/gemini-4-argon` | `gemini-4-argon-20261013` | `google-vertex` (Batch는 Vertex만 제공, 최대 96시간) |
  | Claude Opus 5.5 | `anthropic/claude-opus-5.5` | `claude-opus-5.5-20260921` | `anthropic` |
  | GPT-6.2 Astra | `openai/gpt-6.2-astra` | `gpt-6.2-astra-20261117` | `openai` |

  - 요청을 제출하기 직전에 공개 모델 · endpoint 목록에서 이 버전, batch 경로, 가격, 제공자를 다시 확인한다. 하나라도 다르면 제출하지 않는다.
- 판정 설정: effort `low`, 구조화 출력(JSON schema, strict), 추론 본문 미반환(`include_reasoning: false`, 토큰 수는 기록), `max_tokens` 1,200(추론 + 출력). 응답이 길이 초과로 잘리면 실패로 처리하고 재시도한다(최대 2회, 재시도 때는 `max_tokens` 2,000).
- 판정 단위: 질의와 텍스트 한 쌍(pointwise). 판정자끼리는 서로의 결과를 보지 않는다.
- 판정 출력
  - `grade`: 2 직접 답함 / 1 부분 · 간접 · 관련 제품만 / 0 답 없음
  - `about_asked_product`: yes / no / unclear / not_applicable
  - `condition_mismatch`: none / population / dose / route_or_form / product / other
  - `quote`: grade ≥ 1이면 원문을 그대로 옮긴 구간
  - `needs_expert`, `confidence`: high / medium / low
  - `rationale`: 200자 이내

## 2. 품질 통과 기준 (판정자별, 필수 = 하나라도 미달이면 그 판정자 탈락)
| # | 항목 | 기준 | 필수 |
|---|---|---|---|
| Q1 | 구조화 출력 성공률(스키마 검증 통과, 재시도 포함) | ≥ 98% | 필수 |
| Q2 | 근거 인용 원문 일치율(grade ≥ 1 판정 중 quote가 공백 정규화 후 원문의 부분 문자열인 비율) | ≥ 95% | 필수 |
| Q3 | 확인용 정답 문항 재현율(known_positive 40에서 grade ≥ 1) | ≥ 90%(36/40) | 필수 |
| Q4 | 정답 없음 판정 정확도(known_negative 30에서 grade 0) | ≥ 95%(29/30) | 필수 |
| Q5 | 함정 문항 오탐률(keyword_trap 30에서 grade ≥ 1) | ≤ 10%(3/30 이하) | 필수 |
| Q6 | sentinel 전체 정확도 | ≥ 90% | 필수 |
| Q7 | 영어 · 한국어 교차 질의(known_positive 영어 8) 재현율 | ≥ 75%(6/8), 한국어 대비 차이 보고 | 보고(소표본) |
| Q8 | 조건 구별: 실제 쌍 중 조건 충돌 · 다른 제형 음성에서 grade 2 비율과 `condition_mismatch` 표시율 | grade 2 ≤ 20%면 정상, 초과하면 표본을 질적으로 검토 | 보고 |
| Q9 | curated 근거 쌍(작성자가 지정한 정답 근거)에서 grade ≥ 1 비율 | ≥ 85%. 미달 쌍은 질의 · 근거 문제 후보로 기록 | 보고 |
| Q10 | 판정 보류(`confidence` low 또는 `needs_expert`) 비율 | 기록. 30% 초과면 보고 | 보고 |

## 3. 판정자 간 합의와 편향
- 실제 300쌍에서 이진 관련성(grade ≥ 1)의 쌍별 Cohen's κ와 3판정자 Krippendorff's α(ordinal, 0/1/2), 불일치 유형표(역할 · 언어 · 조건 유형별)를 낸다.
- **C1 주 판정자(Argon · Astra) 쌍의 κ ≥ 0.60**을 본 판정 진행 조건으로 한다(필수).
- 작성자 편향: (Opus의 양성 비율 − 다른 두 판정자 평균)을 curated 실제 쌍과 sentinel에서 각각 구해, 두 차이의 차(difference-in-differences)를 계산한다. **+10%p를 넘으면 편향 경고**를 내고, C2(Opus가 주 판정자인 방안)는 쓰지 않는다.
- Claude(Opus)의 중재 결과는 그 자체로 최종 정답이 아니다. S1은 "서로 다른 계열 2개 이상 일치 + 인용 검증 통과"일 때만 확정한다. 중재 뒤에도 2:1 이상의 일치가 없거나 인용 검증에 실패하면 U로 둔다.

## 4. 비용 · 진행 결정 규칙
- 파일럿 API 사용 상한은 $15(소량 실검증 포함)다. 상한에 들어가는 금액 = 실제 과금액 + 제출했지만 완료되지 않은 배치의 최대 비용(`max_tokens` 기준).
- 파일럿 뒤 본 판정 결정
  1. Argon과 Astra가 Q1–Q6을 모두 통과하고 κ ≥ 0.60이며, 실측 단가로 다시 계산한 **전체 예상 비용(파일럿 실제 + 본 판정 + 재시도 10% + 수수료)이 $34.2 이하**이면 C1을 권고한다.
  2. 1이 비용 때문에만 불가하고, Argon · Opus가 Q1–Q6을 통과하며 편향 경고가 없으면 C2를 대안으로 권고한다.
  3. 그 밖의 경우(low effort 품질 미달 포함) **본 판정을 시작하지 않고** 대안을 보고한다. 대안 예: 특정 유형에 한정한 medium effort, 범위 축소, 예산 재검토. 저가형 모델로 바꾸지는 않는다.
- 어떤 경우든 본 판정은 사용자의 별도 승인 뒤에만 진행한다.

## 5. 오답 후보의 상태 구분 (표본 감사 정책 반영)
| 상태 | 의미 | 평가 사용 |
|---|---|---|
| `neg_deterministic` | 규칙 R-NEG-1(다른 성분 코드 + 다른 조항)로 오답 확정 | S0 음성 |
| `neg_unverified` | 기존 qrels · hard negative에서 오답으로 지정됐으나 의미 판정을 받지 않음 | 확정 오답으로 쓰지 않는다. 지표는 "미판정"으로 처리(condensed / judged@k)하고 민감도를 보고 |
| `neg_llm_confirmed` | LLM 판정(S1 규칙)으로 grade 0 확인 | S1 음성 |
| `pos_llm_found` | 오답 후보였으나 LLM 합의로 관련(grade ≥ 1) | S1 양성(기존 오답 지정의 오류로 기록) |
- 본 판정에서 오답 후보 표본 300쌍은 hard negative 유형 × 질의 언어 × 제품 · 성분 관계(rel_product) × 후보 출처(BM25 · 규칙 기반)로 층화한다. 오류가 특정 유형에 몰리면 그 유형의 추가 검증 규모와 비용을 보고한다.

## 6. 재현성 기록
- **결과 재현(reproduction of results)**: 원 응답 JSON 전체, 프롬프트 · 스키마 · 입력 쌍 파일의 sha256, 요청 파라미터, 모델 canonical 버전, 제공자, 토큰, 비용을 rsm에 보존한다. 이것만으로 S1 라벨을 다시 계산할 수 있다.
- **실험 반복(re-execution)**: 같은 모델 · 설정으로 다시 실행하면 결과가 달라질 수 있다(결정적 디코딩 미보장). 파일럿 뒤 예산 안에서 sentinel 30개를 다시 판정해 반복 일치율을 측정하고, 그 수치를 "반복 가능성"으로 따로 보고한다.

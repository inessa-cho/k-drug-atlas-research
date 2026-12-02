# E3 평가 데이터 검증 방법론 재설계 (조사 · 계획, 2026-11-29)

- 범위: 방법론 조사와 개선 계획만 작성한다. **LLM 판정 호출, 임베딩, 평가 실행, 추가 다운로드는 하지 않았다.** v1 · v2 데이터(rsm `…-e3-data-draft-01` · `-02`)와 Gold Review UI는 그대로 보존한다.
- 배경: 사용자(비전문가)가 150개 질의의 관련성 등급, 제품별 hard negative, 금기 · 적용 조건을 판정하는 것은 어렵고, 잘못된 판정을 더할 위험이 있다. 연구 목적은 약학 · 임상이 아니라 IR · Adaptive/Agentic IR이다.
- 이 문서의 수치 중 **[실측]**은 v2 데이터에서 로컬로 계산한 값이고, **[추정]**은 계산한 값이다(측정 전).

## 0. 요약 (권장안)
1. **"관련성"을 두 층으로 나눈다.**
   - **구조적 관련성(structural)**: 공식 메타데이터 연결(품목 코드, 성분 코드, 조항 범주, DUR 규칙 ID, 회수 이력, 투여경로)만으로 **결정적으로** 정한다. 비용 0, 재현성 100%.
   - **답 포함 관련성(answer-bearing)**: "이 텍스트가 이 질문에 실제로 답하는가"처럼 의미 판단이 필요한 경우에만 쓴다. 여기에만 LLM 판정을 쓴다.
   - NFCorpus가 링크 구조로 등급을 자동 생성한 방식과 같은 계열이다.
2. **"Gold"라는 이름을 질의 · 정답에 쓰지 않는다.** 전문가가 검증한 qrels가 없으므로 등급을 다음처럼 부른다.
   - Tier S0: 구조적 qrels(결정적)
   - Tier S1: LLM 합의 silver(독립 판정 2개 이상 일치 + 인용 검증)
   - Tier U: 불확실(불일치 · 저신뢰)
   - Expert Gold: 현재 없음
   - 현재 "gold 150"은 **curated 질의**(Claude 초안 + 사용자의 자연스러움 검토)로 이름을 바꾼다. Bailey et al.(2008)의 gold/silver/bronze 판정자 구분처럼 판정 주체와 신뢰도를 명시한다.
3. **LLM 판정은 서로 다른 계열 판정자를 단계적(cascade)으로 쓴다.**
   - 결정적 판정으로 대부분을 확정하고, 남는 의미 판단만 판정자 A(저비용)와 판정자 B(다른 계열)에 맡긴다.
   - 둘이 불일치할 때만 판정자 C를 쓴다.
   - 판정마다 **근거 인용 구간**을 받고, 그 구간이 원문에 실제로 있는지 결정적으로 검증한다(quote-then-verify).
   - 정답을 이미 아는 **sentinel**(결정적으로 확정된 양성 · 음성 쌍, 질의어가 들어간 함정 음성 포함)을 섞어 판정자별 정확도를 잰다.
4. **사용자 검토는 비전문 판단으로 제한한다.** 대상은 질의의 자연스러움 · 현실성, 명백한 오류, "인용한 문장이 원문에 그대로 있고 말 그대로 그 뜻인가"를 보는 독해 수준 표본 검수, 그리고 "전문가 판단 필요" 분리다. 의학적 판정은 하지 않는다.
5. **편향 · 오염 점검을 평가 보고에 포함한다.**
   - 판정자와 평가 대상의 같은 계열 편향(self-preference, circularity)
   - LLM의 질의어 포함 과대판정(keyword bias)
   - BM25로 고른 음성이 BM25에 불리하게 작용하는 문제
   - pool 편향(미판정 문서)
   - 사전학습 오염(공개 허가 문서)
   - 이 밖에 수출용 · 허가 비정상 품목(현실성)과 공유 텍스트(제품 단위 모호성) 문제도 함께 다룬다.
6. **비용 · 재현성 균형**: 1차는 결정적 검증(비용 0)과 소규모 파일럿(판정 약 400쌍 × 3계열)으로 판정자 신뢰도를 먼저 측정한다. 그 결과로 판정자와 프롬프트를 고정한 뒤 본 판정(curated 2,447쌍과 silver 표본)을 진행한다. 로컬 open-weight 판정자 1개를 포함하면 재현성(가중치 해시 고정, 결정적 디코딩)을 확보할 수 있다.

## 1. 관련 연구 (확인한 문헌)
| 주제 | 문헌 | E3에 주는 시사점 |
|---|---|---|
| LLM 관련성 판정의 가능성 | Thomas, Spielman, Craswell, Mitra, *LLMs can Accurately Predict Searcher Preferences*, SIGIR 2024 (arXiv 2309.10621) | 잘 설계한 프롬프트의 LLM 라벨이 크라우드 작업자 수준 이상이다. 다만 **프롬프트를 조금만 바꿔도 결과가 흔들리므로** 고품질 기준 라벨이 여전히 필요하다 |
| 오픈 재현 판정자 | Upadhyay et al., *UMBRELA*, arXiv 2406.06519 · *A Large-Scale Study of Relevance Assessments with LLMs* (TREC 2024 RAG), arXiv 2411.08275 · *Does UMBRELA Work on Other LLMs?*, arXiv 2507.09483 | UMBRELA(DNA 프롬프트, 0–3 등급) 판정의 시스템 순위는 수동 판정과 상관이 높다. LLM 보조를 받은 인간 판정이 상관을 높이지는 않았다. 오픈 모델로도 비슷한 성능이 보고됐다 → 프롬프트 표준과 오픈 판정자 근거 |
| 반대 · 신중론 | Soboroff, *Don't Use LLMs to Make Relevance Judgments*, IRRJ 2025 (arXiv 2409.15133) · Clarke & Dietz, *LLM-based relevance assessment still can't replace human relevance assessment*, arXiv 2412.17156 · Faggioli et al., *Perspectives on LLMs for Relevance Judgment*, ICTIR 2023 (arXiv 2304.09161) | LLM이 정답 데이터를 쓰면 그 LLM이 성능 상한이 된다. 평가를 공략(gaming)할 수 있고, 판정이 LLM 재순위화와 개념적으로 겹친다(circularity). 인간–기계 협업 스펙트럼 → **LLM 판정을 "정답"이 아니라 "등급이 표시된 silver"로 다루고, 결정적 기준과 인간 검수를 함께 쓴다** |
| 판정자 편향 | Alaofi, Thomas, Scholer, Sanderson, *LLMs can be Fooled into Labelling a Document as Relevant*, SIGIR-AP 2024 (arXiv 2501.17969) · Balog, Metzler, Qin, *Rankers, Judges, and Assistants*, SIGIR 2025 (arXiv 2503.19092) · Panickssery, Bowman, Feng, *LLM Evaluators Recognize and Favor Their Own Generations*, NeurIPS 2024 (arXiv 2404.13076) | LLM은 질의어가 들어 있으면 관련 있다고 과대판정한다(LLM의 "비관련" 판정이 "관련" 판정보다 신뢰할 만하다). LLM 판정자는 LLM 기반 랭커를 과대평가한다. 자기 생성물을 선호한다 → **함정 음성 sentinel, 판정자와 평가 대상의 계열 분리, Claude 초안에 대한 비Claude 판정** |
| 합성 테스트 컬렉션 | Rahmani et al., *Synthetic Test Collections for Retrieval Evaluation*, SIGIR 2024 (arXiv 2405.07767) · Rahmani et al., *SynDL*, arXiv 2408.16312 · Rahmani et al., *LLMJudge*, arXiv 2408.08896 (+ *Judging the Judges*, arXiv 2502.13908) | LLM으로 만든 질의와 판정으로도 시스템 순위를 신뢰성 있게 재현할 수 있다는 보고가 있다. 동시에 LLM 기반 시스템 쪽 편향 위험이 있다. 판정자 42종의 편차가 크다 → **다판정자 비교와 순위 안정성 보고** |
| 소량 인간 라벨로 보정 | Saad-Falcon et al., *ARES*, NAACL 2024 (arXiv 2311.09476) — prediction-powered inference(PPI)로 소량 인간 라벨을 써서 LLM 판정 오차를 보정하고 신뢰구간을 낸다 | 사용자의 **비전문 독해 검수 표본과 결정적 sentinel**을 보정 집합으로 쓰면, 판정자 오류율을 추정하고 지표에 불확실성을 붙일 수 있다(ARES는 약 150개 이상의 인간 검증을 권장) |
| 판정자 교환 가능성 | Bailey et al., *Relevance assessment: are judges exchangeable and does it matter*, SIGIR 2008 | gold(주제 작성자) · silver(전문가) · bronze(비전문가) 판정자에 따라 점수와 순위가 작지만 일관되게 달라진다 → **판정자 등급을 데이터에 기록하고 혼용하지 않는다** |
| 의료 IR 컬렉션 | Voorhees et al., *TREC-COVID: Constructing a Pandemic IR Test Collection*, SIGIR Forum 54(1) (arXiv 2005.04474) · Roberts et al., *Searching for Answers in a Pandemic: An Overview of TREC-COVID*, J. Biomedical Informatics · Boteva et al., *A Full-Text Learning to Rank Dataset for Medical IR (NFCorpus)*, ECIR 2016 | TREC-COVID는 제출 시스템으로 판정 pool을 만들고, 의생명 전문 판정자가 여러 라운드로 판정했다. NFCorpus는 사이트 링크 구조로 3단계 관련성을 **자동** 추출했다(16.9만 개) → E3의 구조적 qrels가 같은 계열이다. 전문가 판정은 pool 판정에만 쓴다 |

(웹 검색으로 서지를 확인했다. 링크는 §9에 있다.)

## 2. 현재 E3 데이터 진단 [실측, v2]
| 항목 | 값 | 의미 |
|---|---|---|
| curated(현 "gold") 판정 쌍 | 2,447: 근거 162, 대상 제품 grade 2 158, grade 1 567, 음성 1,560(BM25 900, 유사 경고 242, 유사명 236, 조건 충돌 119, 다른 제형 63) | 사용자가 직접 판정하기 어려운 규모 · 전문성 |
| 구조적 grade 2의 의미 | 템플릿 질의("X 부작용")에서는 정의상 정답이다. 그러나 curated 질의는 **특정 사실**("1일 최대 몇 정?")을 묻기 때문에, 같은 조항의 다른 청크가 그 사실을 담지 않을 수 있다 | **두 관련성 층을 나눠야 하는 핵심 근거** |
| 여러 제품이 공유하는 텍스트 | 부분 코퍼스 문서 10,000 중 4,629가 2개 이상 제품에 연결됨 | text-level 대 product-level 지표를 반드시 분리해야 한다(결정적으로 처리 가능) |
| 현실성 | curated 대상 150 중 **수출용 20**, 허가 상태 비정상 20(유효기간 만료 11, 취하 6, 허가 목록에 없음 3). silver 444 중 수출용 44, 비정상 74 | 일반 사용자 관점에서 비현실적인 질의가 섞여 있다 → 결정적 플래그로 현실성 부분집합을 만든다 |
| 어휘 중복(질의 bigram이 근거에 포함된 비율, 중앙값) | curated 한국어 0.18, 영어 0.0(교차언어) | curated는 근거 문장을 베끼지 않았다. silver 템플릿은 제품명이 그대로 들어가 lexical 매칭에 유리하다 |
| 최신 허가 품목(2024년 이후) | curated 12 · silver 50 | 사전학습 오염 민감도를 볼 "fresh" 층으로 쓸 수 있다(작음) |
| 초안 작성자 | curated 150은 Claude(이 세션)가 근거를 읽고 작성 | Claude 계열 판정자의 self-preference 위험 → 비Claude 판정을 필수로 한다 |

## 3. 결정적 검증 (Deterministic validation) — 비용 0, 다음 단계에서 구현
### 3.1 결정적으로 확정할 수 있는 판정
| 판정 | 규칙(근거 데이터) | 결과 라벨 |
|---|---|---|
| 문서–제품 연결 | 청크 `item_seq`(N-5) → 텍스트 공유 시 다수 제품 | `products(doc)` |
| 조항 범주 | `heading_norm`, 문서 유형(EE/UD/NB/easy/DUR/회수), 범주 규칙 버전 | `cat(doc)` |
| 성분 동일성 | N-4 주성분 `mtral_code` 집합(이름이 아니라 코드) | `same_ingredient` |
| 제형 · 투여경로 | HIRA 일반명 코드의 투여경로 문자(커버리지 53%) → 없으면 이름 규칙(근거를 `form_basis`로 기록) | `form`, `form_basis ∈ {hira, name, unknown}` |
| DUR 병용 | N-3 `rule_ids`, 쌍 방향 | 규칙 텍스트 = 구조적 양성 |
| 회수 | N-3 `rec_uid` → 사유 텍스트 | 구조적 양성 |
| 허가 상태 · 수출용 | N-4 `permit_status`, 이름의 수출용 표기 | `realism_flags` |
| 텍스트 동일성 | V1 input id(본문 + 제목 해시) | 같은 텍스트 = 같은 text-level 등급 |
| 답 없음(dataset) | 정보 유형 부재(가격 · 구매 등)는 정의상 확정. 부재 성분은 한글 · 영문 문자열 전수 검색 | 확정 |
| 답 없음(subcorpus) | 양성 텍스트를 부분 코퍼스에서 뺐는지 검사 | 확정 |

### 3.2 구조적 qrels (Tier S0)
- 템플릿(silver) 질의: "제품 X의 조항 C"를 묻는 질의이므로, 해당 제품의 해당 범주 텍스트 = 2, 같은 성분 · 호환 제형의 같은 범주 = 1(product-level 0)이다. **이 정의 자체가 관련성 기준이다.** 별도 판정이 필요 없고, "조항 검색(navigational/known-section)" 과제로 명시한다.
- curated 질의: 구조적 qrels를 **상한(후보 집합)**으로만 쓴다. 답 포함 여부는 §4의 의미 판정으로 정한다.
- 음성의 결정적 확정
  - 다른 제품이면서 다른 성분 코드이면 → **product-level 0 확정**.
  - text-level 0은 의미 판단이 필요하다. 같은 성분 · 다른 제형 텍스트도 같은 이상반응을 말할 수 있기 때문이다.
- 모든 라벨에 `basis`(규칙 ID와 버전)를 남긴다. 그래서 어떤 판정이 결정적이고 어떤 판정이 의미 판단인지 데이터에서 바로 구분할 수 있다.

### 3.3 의미 판단이 필요한 판정 (LLM 대상) [실측 규모]
| 대상 | 수 | 질문 |
|---|---|---|
| curated 근거 162 + 같은 조항 다른 청크 158 | 320 | 이 텍스트가 질문의 특정 사실에 답하는가(완전 · 부분 · 아님), 인용 구간 |
| curated grade 1(같은 성분 · 호환 제형 타 제품) 567 | 567 | 대상 제품에도 그대로 적용되는 답인가 |
| curated 음성 1,560 | 1,560 | 정말 답하지 않는가(false negative 탐지) |
| silver grade 1(부분 코퍼스 안) | 931 | 위와 같음(표본 판정 가능) |
| silver 음성(유사명 · 유사 경고 · 조건 충돌 · 다른 제형) | 약 1,800 **[추정]** | 표본 판정 |

## 4. LLM-assisted relevance assessment (다음 승인 후)
### 4.1 판정 프로토콜
- 입력은 질의, 한 개 텍스트, (선택) 대상 제품 메타데이터다. 출력은 JSON이다.
  - `answer_grade ∈ {0: 답 없음, 1: 관련 있으나 부분 · 간접, 2: 질문에 직접 답함}`(text-level)
  - `quote`(원문에서 그대로 옮긴 1–2문장)
  - `about_target_product ∈ {yes, no, unclear}`. 결정적 판정이 우선하고, 이 값은 교차검증용이다.
  - `needs_expert`(의학적 해석이 필요한지)
  - 짧은 `rationale`
- 프롬프트는 UMBRELA 계열의 0–3 DNA 프롬프트를 바탕으로, 한국어 의약품 문서와 "특정 사실 질문"에 맞게 고친다. 프롬프트 · 예시 · 버전을 해시로 고정한다.
- 결정적 후처리
  - 인용이 원문 부분 문자열이 아니면 그 판정을 무효로 한다(환각 차단).
  - 제품 단위는 메타데이터 결정값만 쓴다.
- 판정자 독립성: 각 판정자는 다른 판정자의 결과를 보지 않는다. 문서 순서를 섞고, 질의와 텍스트를 한 쌍씩 판정한다(pointwise).

### 4.2 판정자 구성 (서로 다른 계열 2–3개)
- A: 로컬 open-weight(재현성 담당, 예: Apache-2.0 계열 7–9B instruct, 한국어 성능과 라이선스는 승인 때 확인). 결정적 디코딩(temperature 0, seed 고정), 가중치 sha256을 기록한다.
- B: 상용 API 모델(다른 계열, 저가형). 모델 ID와 날짜를 고정하고 원 응답을 보존한다.
- C(불일치 해소용): 또 다른 계열의 상용 API. **Claude 계열은 curated 질의를 Claude가 썼으므로, 쓰더라도 단독 결정권을 주지 않는다**(self-preference). 이후 LLM 기반 Agentic IR을 평가할 때는 판정자 계열과 평가 대상 계열이 겹치지 않게 하거나, 겹치면 민감도를 보고한다.

### 4.3 단계적 판정(cascade)으로 비용 최소화
1. 결정적 판정으로 확정할 수 있는 것은 LLM에 보내지 않는다(§3).
2. 판정자 A가 의미 판정 대상 전부를 판정한다(로컬이면 API 비용 0).
3. 판정자 B는 A가 양성(≥1)으로 판정한 것 전부, A가 음성으로 판정한 것 중 무작위 20%, sentinel 전부를 판정한다. Alaofi et al.에 따르면 LLM의 "비관련" 판정이 더 신뢰할 만하므로 양성 쪽을 집중 검증한다.
4. A와 B가 불일치하면 C가 판정한다. 그래도 2:1 미만이면 Tier U로 둔다.
5. 합의 규칙: 같은 등급 2개 이상 + 인용 검증 통과 → Tier S1. 등급이 1과 2로 갈리면 1로 보수적으로 정하고 기록한다.

### 4.4 신뢰도 측정
- **Sentinel**(결정적으로 정답을 아는 쌍)을 판정 묶음마다 10% 섞는다.
  - 확정 양성: 템플릿 조항 질의와 그 조항 텍스트
  - 확정 음성: 다른 성분 · 다른 범주
  - 함정 음성: 질의의 제품명이나 성분명이 들어 있지만 다른 제품 · 다른 범주인 실제 텍스트(Alaofi et al.의 keyword-stuffing 위험을 실제 데이터로 재현한 것)
- 판정자 간 일치도: Cohen's κ(쌍별), Krippendorff's α(ordinal, 3판정자), 혼동행렬.
- 판정자별 sentinel 정확도와 함정 음성 오판율을 잰다. 기준 미달(예: 함정 음성 오판율 > 10%) 판정자는 교체한다.
- PPI(ARES 방식) 보정: 사용자 독해 검수 표본과 sentinel을 보정 집합으로 써서 지표의 신뢰구간을 보정한다.

## 5. 인간 검토 범위 재정의
| 사용자가 하는 것 | 하지 않는 것 |
|---|---|
| curated 150과 silver 표본 100의 **자연스러움 · 현실성**(자연스러움 / 어색함 / 비현실, 예: 수출용 · 취하 품목 질의) | 관련성 등급(0/1/2) 직접 판정 |
| **명백한 오류**: 제품명 오기, 언어 오류, 질문과 근거가 전혀 다른 경우 | 금기 · 용량 · 상호작용의 의학적 해석 |
| **독해 수준 표본 검수**(약 60–150쌍, 판정 결과 층화): "판정자가 인용한 문장이 원문에 있고, 말 그대로 그 질문의 답을 담고 있는가" — 예 / 아니오 / 모르겠음 | hard negative가 "의학적으로" 다른지 판정 |
| 의학적 판단이 필요해 보이면 **"전문가 필요"로 분리**(억지 승인 금지) | — |
- UI: 기존 Gold Review UI와 v1/v2 데이터는 보존한다. **경량 검토 모드**를 새로 추가한다.
  - 등급 버튼을 숨기고, 자연스러움 · 현실성 · 오류 · 인용 검증 · 전문가 필요만 둔다.
  - 판정자의 인용 구간을 원문에서 강조해 보여 준다.
  - 이 모드는 기존 상태 파일과 분리해서 저장한다.
- 예상 부담: curated 150 + silver 100(각 30초 내외) + 인용 검수 100쌍 → 약 3–4시간 **[추정]**.

## 6. 신뢰성 등급과 보고 규칙
| 등급 | 정의 | 사용처 |
|---|---|---|
| S0 구조적 | 공식 메타데이터 연결로 결정 | 조항 검색 과제, 모든 질의의 product-level |
| S1 LLM 합의 silver | 서로 다른 계열 2개 이상 일치 + 인용 검증 + sentinel 기준 통과 판정자 | 답 포함(answer-bearing) 과제의 주 지표 |
| U 불확실 | 불일치 · 저신뢰 · 전문가 필요 | 주 지표에서 제외. 낙관 · 비관 두 경우의 민감도만 보고 |
| (Expert Gold) | 약사 · 의사 판정 | 현재 없음. 필요하면 외부 전문가 표본 검증을 별도 승인 |
- 보고 규칙
  - 질의 집단(curated / silver)과 qrels 등급(S0 / S1)을 **교차표로 따로** 보고하고, 합산하지 않는다.
  - text-level과 product-level을 분리한다. 언어(ko/en), 유형, 현실성 부분집합(수출용 · 비정상 허가 제외)과 fresh 층을 따로 본다.
  - 불완전 판정 대응: judged@k(상위 k 중 판정된 비율)를 같이 보고하고, 미판정 문서를 제거한 condensed-list 지표(Sakai)와 bpref를 보조 지표로 쓴다.
  - 순위 안정성: 판정자별 · 등급별 qrels로 각각 시스템 순위를 내고, Kendall τ와 bootstrap 95% 신뢰구간을 보고한다. 결론이 판정자에 따라 뒤집히면 결론을 보류한다.

## 7. 편향 · 데이터 오염 점검 계획
| 위험 | 근거 | 점검 · 완화 |
|---|---|---|
| 판정자 self-preference · circularity | Panickssery 2024, Balog 2025, Clarke & Dietz | curated는 Claude가 작성했으므로 비Claude 판정을 필수로 한다. 이후 LLM 기반 Agentic IR 평가에서는 판정자 계열을 분리하거나 계열별 민감도를 보고한다 |
| 질의어 포함 과대판정 | Alaofi 2024 | 함정 음성 sentinel, 인용 검증, 양성 판정 집중 재검증, 제품 단위의 결정적 우선 |
| 질의 생성 편향 | 템플릿에 제품명이 그대로 들어감 | 어휘 중복 지표를 유형 · 언어별로 보고한다(curated ko 0.18, en 0.0). 이후 표현 변형 질의 추가를 검토한다 |
| 음성 채굴 편향 | BM25 상위를 음성으로 넣음 → BM25에 불리 | E3 임베딩 승인 후 여러 dense 모델 상위 결과도 음성 · pool에 넣어 균형을 맞추고, 코퍼스 구성 사유별 분해를 보고한다 |
| pool 편향(미판정 관련 문서) | TREC pooling 관행 | E3 실행 후 모든 후보 시스템의 상위 10개를 pool로 모아 같은 프로토콜로 추가 판정한다. judged@k를 보고한다 |
| 사전학습 오염 | 공개 허가 문서 · 제품명 | 2024년 이후 허가 품목 층을 따로 보고한다(작음). LLM 판정자에게는 원문 근거만 보고 판정하도록 지시하고, 인용 검증을 강제한다 |
| 현실성 | 수출용 · 취하 · 만료 품목이 13–17% | 결정적 플래그로 "현실성 부분집합"을 만든다. IR 과제(문서 검색)에는 유지하되 사용자 시나리오 지표에서는 분리한다 |

## 8. 비용 · 재현성 비교 (판정 규모: curated 2,447쌍 + silver 표본 약 1,000쌍 + sentinel 10%)
- 쌍당 토큰 **[추정]**: 지시문 약 400(캐시 가능) + 질의 30 + 텍스트 약 350(M4 토큰 중앙값 기준 환산) ≈ 입력 800, 출력 약 80(등급 · 인용 · 근거). 1,000쌍당 입력 약 0.8M, 출력 약 0.08M 토큰.
- 단가는 승인할 때 각 사의 공식 가격표로 계산한다. Batch · prompt caching 할인 가능 여부도 그때 확인한다.

| 방안 | 금전 비용 | 시간 | 재현성 | 품질 근거 | 주요 위험 |
|---|---|---|---|---|---|
| A. 결정적 검증만 | 0 | 분 단위 | 완전 | 정의 기반(NFCorpus 계열) | 답 포함 여부 · 음성의 의미 판정 불가 |
| B. 로컬 open-weight 판정자 1–2개(CPU 3노드) | 0(전기료 제외) | 7–9B Q4 기준 쌍당 약 25–55초 → 3,800쌍에 약 15–35시간 **[추정, 미측정]** | 높음(가중치 해시 · 결정적 디코딩) | UMBRELA 오픈 모델 재현 보고 | 소형 모델의 한국어 · 의학 독해 한계. 모델 다운로드 수 GB(승인 필요). Marek은 AVX만 지원해 느림 |
| C. 상용 API 1개 | 낮음(입력 약 3M 토큰 규모) | 수 시간(배치 API면 최대 하루) | 중간(모델 버전 폐기 위험 → 원 응답 보존으로 보완) | Thomas et al. · UMBRELA | 단일 판정자 편향, 프롬프트 민감성 |
| D. 상용 API 3계열 전수 | C의 약 3배 | 수 시간 | 중간 | 다판정자 합의 | 비용 증가, 계열 간 상관 편향 |
| **E. 권장: A + 단계적 판정(로컬 A 전수 → API B 선택적 → API C 불일치만)** | C 이하 **[추정]**(B는 양성 + 음성 20% + sentinel만, C는 불일치만) | 로컬 15–35시간 + API 수 시간 | 높음(로컬 판정 전수 재현 가능, API 판정은 원 응답 보존) | 다판정자 + sentinel + 인간 독해 검수 | 로컬 모델 품질이 낮으면 B 호출이 늘어남 → 파일럿으로 확인 |
| F. 이 세션의 Claude가 직접 판정 | 별도 API 없음 | 세션 시간 | 낮음(대화 맥락 의존, 동일 재실행 어려움) | — | **초안 작성자와 같은 계열(self-preference)**. 단독 사용 비권장, 보조 · 오류 탐지용으로만 |

## 9. 단계별 실행 계획 (각 단계 별도 승인)
| 단계 | 내용 | 산출 | 비용 · 위험 |
|---|---|---|---|
| V0 결정적 검증기 (코드만) | `basis` · `form_basis` · `realism_flags` 부여, 구조적 qrels(S0)와 의미 판정 대기열 분리, sentinel 집합 생성(함정 음성 포함), 이름 변경(curated · S0 · S1 · U), 경량 검토 모드 UI 추가. v1/v2는 보존하고 e3-v3로 별도 관리 | `e3-data-draft-03`(S0만), `judge_queue.jsonl`, sentinel, 경량 UI | 비용 0 |
| V1 판정자 파일럿 | sentinel 100 + 의미 판정 300쌍 × 3계열(로컬 1 + API 2). κ · α · sentinel 정확도 · 함정 오판율 · 쌍당 시간 · 토큰 측정, 프롬프트 고정 | 판정자 선정 보고 | 로컬 모델 다운로드(수 GB) · API 소액 → **승인 필요** |
| V2 본 판정 + 사용자 경량 검토 | curated 2,447쌍 + silver 표본에 단계적 판정, 사용자 자연스러움 · 현실성 · 인용 검수 | S1 · U qrels, 일치도 보고 | V1 결과 기반 비용 산정 후 승인 |
| V3 데이터 확정 · 잠금 | e3-v3 생성 · 검증, test 잠금, 데이터 카드(방법 · 한계 · 등급 정의) | `e3-data-03` | 비용 0 |
| V4 E3 실행 후 pool 판정 | 후보 시스템 상위 10개 중 미판정 문서를 같은 프로토콜로 판정, judged@k 보고 | 최종 보고 | E3 실행과 함께 승인 |

## 10. 결정 요청
1. "Gold" 대신 curated 질의, 구조적 S0, LLM 합의 S1, 불확실 U로 등급 이름과 정의를 바꾸는 안.
2. V0(결정적 검증기 · 경량 검토 UI, 비용 0) 구현 승인.
3. V1 파일럿의 판정자 구성: 로컬 open-weight 포함 여부(다운로드 승인)와 사용할 상용 API(계정 · 예산 상한).
4. 사용자 검토 범위를 §5로 제한하는 안. 의학 판단이 필요한 항목은 "전문가 필요"로 남기고, 외부 전문가 검증은 필요할 때 별도 결정한다.

### 참고 문헌 링크
- Thomas et al. SIGIR 2024: https://arxiv.org/abs/2309.10621
- UMBRELA: https://arxiv.org/abs/2406.06519 · 대규모 연구(TREC 2024 RAG): https://arxiv.org/abs/2411.08275 · 다른 LLM 재현: https://arxiv.org/abs/2507.09483
- Soboroff: https://arxiv.org/abs/2409.15133 · Clarke & Dietz: https://arxiv.org/abs/2412.17156 · Faggioli et al.: https://arxiv.org/abs/2304.09161
- Alaofi et al.: https://arxiv.org/abs/2501.17969 · Balog, Metzler, Qin: https://arxiv.org/abs/2503.19092 · Panickssery et al.: https://arxiv.org/abs/2404.13076
- Rahmani et al. SIGIR 2024: https://arxiv.org/abs/2405.07767 · SynDL: https://arxiv.org/abs/2408.16312 · LLMJudge: https://arxiv.org/abs/2408.08896 · Judging the Judges: https://arxiv.org/abs/2502.13908
- ARES: https://aclanthology.org/2024.naacl-long.20
- Bailey et al. SIGIR 2008: https://www.microsoft.com/en-us/research/?p=156686
- TREC-COVID: https://arxiv.org/abs/2005.04474 · TREC-COVID overview(JBI): https://pmc.ncbi.nlm.nih.gov/articles/PMC8264272
- NFCorpus: https://www.cl.uni-heidelberg.de/statnlpgroup/nfcorpus

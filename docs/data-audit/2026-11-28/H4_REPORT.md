# H4 토크나이저 프로파일링 결과 보고 (2026-11-28)

- rsm run: **`k-drug-atlas-20261128-h4-tokens-01`** (h4-v1, 코드 commit `938c9d1`) — **COMPLETE**
  - Parrot 확정본 165.0MB(shard-0001 4파일 164.6MB, shard-0002 41파일 0.39MB)
  - Darek 백업 shard별 `sha256sum -c` 2/2 통과
- 입력: N-5 `k-drug-atlas-20261128-n5-chunks-02`(청크 975,813, 서로 다른 본문 176,104)
  - 실행 전 `rsm verify` 3/3
  - 연 파일은 shard-0002 `chunk_set` · `chunk_text` · `chunk`와 shard-0001 `doc`(문서 제목) 4개다. digest는 `input/input_ref.json`에 있다
- 계획·승인: `H4_TOKENIZER_PLAN.md`(2026-11-28 승인: 후보 5개, 79.8MB 다운로드, venv 2개, H4-b 포함, Darek 백업). 코드: `tools/h4/`
- 하지 않은 것: 모델 가중치 다운로드, 임베딩 생성, 검색 인덱스, RAG. 토큰 ID는 저장하지 않았다(길이만 저장)

## 1. 실행 순서와 시간 (KST)
| 순서 | 시각 | 작업 | 소요 |
|---|---|---|---|
| 1 | 17:00 | 기존 변경 커밋 `09d7d70` | |
| 2 | 17:00–17:15 | kda 개선 구현 · 단위 테스트 · Parrot 임시 사본 smoke · 커밋 `d62adfb` · 세 노드 배포 | 자원 경합이 없어 먼저 했다. H4 job이 고친 `finish()`와 로그 기록을 바로 쓰게 하려는 이유도 있다 |
| 3 | 17:15 | 패키지 사전 확인(Python 3.13.5 · glibc 2.41 · x86_64, 버전 · 의존성 · 라이선스 · 크기 · 게시일) | |
| 4 | 17:16 | venv 생성과 해시 고정 설치(Marek `~/Venvs/kda-hf` 46MB, Parrot `~/Venvs/kda-tok` 24MB), `pip check` 통과 | |
| 5 | 17:17 | Marek `HF_HOME=model-cache`로 토크나이저와 설정 26파일 다운로드, sha256 · git sha1 · 크기 대조 0 불일치 | 20초 |
| 6 | 17:20 | 커밋 `938c9d1`, Parrot 배포, `rsm verify` N-5, `rsm open`, Marek → Parrot 토크나이저 pull(79,792,391B) | 60초 |
| 7 | 17:22 | 시험 실행(청크 2만 개, 알림 없음) · 검증(`--partial`) V1–V7 통과 | 49초 + 22초 |
| 8 | 17:23:32–17:34:27 | 본 실행 | 654초 |
| 9 | 17:34:27–17:45:27 | 재현 실행(순차) | 659초 |
| 10 | 17:45:27–17:46:34 | 독립 검증 `verify_h4.py` | 67초 |
| 11 | 17:47–17:49 | stage · seal(SHA-256 대조 43파일) → collect → `rsm verify` 2/2 → backup → Darek `sha256sum -c` 2/2 → close | 약 1분(백업 34초) |
- 본·재현을 순차로 돌린 이유: peak RSS가 2.9GB이고 Parrot에는 스왑이 없다. 동시에 돌리면 약 6GB로 가용 메모리 8.6GB에 너무 가까웠다
- 자원(본/재현): CPU user 2,009/2,026초(4스레드), peak RSS 2,901/2,900MB. 모델별 토큰화(V0–V2 합) M1 92 · M2 94 · M3 106 · M4 106 · M5 128초

## 2. 모델과 입력 형식
| 모델 | revision | 최대 입력(실제 설정) | special token | 문서 측 prefix | query 측 instruction |
|---|---|---|---|---|---|
| M1 `BAAI/bge-m3` | `5617a9f6` | 8,192 (`sentence_bert_config`) | 2 (`<s>` `</s>`) | 없음 | 없음 |
| M2 `nlpai-lab/KURE-v1` | `444abe2a` | 8,192 (`sentence_bert_config`) | 2 | 없음 | 없음 |
| M3 `intfloat/multilingual-e5-large-instruct` | `274baa43` | **512** (`tokenizer_config`) | 2 | 없음 | `Instruct: …\nQuery: ` **25토큰**(예시 task) |
| M4 `Alibaba-NLP/gte-multilingual-base` | `6dde5e2e` | 8,192 (`sentence_bert_config`) | 2 | 없음 | 없음 |
| M5 `Qwen/Qwen3-Embedding-0.6B` | `97b0c614` | 32,768 (`max_position_embeddings`) | 1 (EOS) | 없음(공식 `document` prompt = 빈 문자열) | 공식 prompt **19토큰** |
- 모든 최대 입력값이 모델 카드 값과 같았다.
- KURE-v1 `tokenizer.json`에는 truncation 2,048과 padding이 내장돼 있다. 측정 때는 둘 다 껐다. 최대 길이가 843토큰이라 실제 영향은 없다. 다만 sentence-transformers 밖에서 그대로 쓰면 2,048에서 잘린다는 점을 기록해 둔다.
- instruction은 query에만 붙는다. 따라서 문서 truncation에는 영향이 없다. query 길이 예산을 잡을 때 M3는 25토큰, M5는 19토큰을 더해야 한다.
- special token의 영향: M3에서 512 초과 비율이 special token을 포함하면 15.67%, 본문 토큰만 세면 15.29%다(+0.38%p).
- 같은 토크나이저 확인(V4)
  - M3와 M4는 같은 파일이라 모든 입력에서 토큰 수가 같았다.
  - M1과 M2는 파일 해시가 다르지만 토큰 수는 모두 같았다.
  - M1과 M3는 같은 XLM-R 어휘인데 normalizer 판이 달라 합계가 4,587토큰(0.01%) 다르다.
  - 모델 평가는 위 표처럼 모델마다 따로 했다.

## 3. 토큰 길이 분포 (special token 포함 = 모델 입력 길이)
V0 본문 단독. D는 서로 다른 본문 176,104개 기준, C는 청크 위치 975,813개 가중 기준이다.

| 토크나이저 | 기준 | 평균 | 중앙값 | p90 | p95 | p99 | 최대 |
|---|---|---|---|---|---|---|---|
| XLM-R (M1 · M2) | D | 270.1 | 232 | 544 | 578 | 645 | 839 |
| | C | 274.1 | 235 | 562 | 596 | 651 | 839 |
| XLM-R (M3 · M4) | D | 270.1 | 232 | 544 | 578 | 645 | 839 |
| Qwen BPE (M5) | D | 352.9 | 298 | 703 | 733 | 785 | 939 |
| | C | 354.3 | 303 | 713 | 743 | 790 | 939 |

- 본문 글자/토큰: XLM-R 1.786, Qwen 1.361. Qwen은 같은 본문에 토큰이 약 31% 더 많다.
- `[UNK]` 비율: XLM-R 6.4×10⁻⁵. Qwen은 byte-level BPE라 UNK가 없다.

## 4. 초과(truncation) 비율
| 기준 | XLM-R D / C | Qwen D / C |
|---|---|---|
| > 256 | 47.6% / 48.0% | 53.4% / 53.3% |
| > 512 | **15.7% / 19.9%** | 36.3% / 37.4% |
| > 1,024 | 0 / 0 | 0 / 0 (V1 · V2는 2개, 0.001%) |
| > 2,048 | 0 / 0 | 0 / 0 |

- 모델별 최대 입력 기준으로는 **M3만 초과가 생긴다.** V0에서 본문 27,593개(15.67%), 청크 기준 19.90%가 넘고, 잘리는 토큰은 전체의 3.23%다. M1 · M2 · M4 · M5는 모든 변형에서 초과가 0이다.
- 청크 기준 비율이 더 높은 이유: 긴 NB · PN 본문이 여러 품목에서 반복돼서다.

## 5. 문맥 포함 입력 비교 (H4-b)
| 변형 | 서로 다른 입력 | 중복 제거율(청크 975,813 기준) | 임베딩 토큰 합 XLM-R / Qwen | XLM-R 평균 D / C | M3 > 512 D / C |
|---|---|---|---|---|---|
| V0 본문 | 176,104 | 81.95% | 47.56M / 62.14M | 270.1 / 274.1 | 15.67% / 19.90% |
| V1 + 섹션 · 조항 제목 | 188,680 (+7.1%) | 80.66% | 51.28M (+7.8%) / 67.12M | 271.8 / 280.3 | 16.07% / 20.65% |
| V2 + 문서 제목 | 194,790 (+10.6%) | 80.04% | 53.39M (+12.3%) / 69.96M | 274.1 / 285.4 | 16.91% / 21.47% |
- 같은 조항 본문은 같은 제목 아래에서 반복되므로, 문맥을 붙여도 서로 다른 입력은 10.6%만 늘어난다. 임베딩 비용은 토큰 합에 비례하고 V2에서 약 12% 늘어난다.
- V2의 최대 길이는 XLM-R 843, Qwen 1,039다. 문맥을 붙여도 8,192 · 32,768 모델은 초과가 0이다. M3의 512 초과는 청크 기준 1.6%p 늘어난다.
- 분포(V1 / V2, C 기준): XLM-R p50 242 / 247, p95 602 / 607, p99 656 / 661. Qwen p50 314 / 321, p95 750 / 758.

## 6. 문서 유형별 토큰화 효율 (V0, 청크 기준)
| 유형 | 청크 | 1,000자당 토큰 XLM-R / Qwen | 평균 토큰 XLM-R | p95 | M3 > 512 |
|---|---|---|---|---|---|
| NB 사용상의주의사항 | 710,823 | 569 / 737 | 303 | 606 | 169,196 (23.8%) |
| PN 전문가용 | 62,703 | 543 / 727 | 427 | 604 | 16,939 (27.0%) |
| UD 용법용량 | 101,649 | 565 / 748 | 169 | 536 | 7,370 (7.3%) |
| EE 효능효과 | 71,216 | 656 / 785 | 69 | 257 | 405 (0.6%) |
| e약은요 | 27,929 | 632 / 766 | 105 | 332 | 321 (1.1%) |
| 짧은 텍스트(DUR · 회수) | 1,493 | 659 / 791 | 33 | 85 | 0 |
- 청크 종류별 M3 초과: text 19.7%(182,732), split 24.9%(11,482), table 17/136. heading 단위는 text 청크에 포함된다.
- 긴 서술형 문서(NB · PN · UD)는 1,000자당 토큰이 적다. 짧은 항목형(EE · e약은요 · DUR)은 숫자 · 기호 · 성분명 비중이 높아 1,000자당 토큰이 15% 안팎 많다.

## 7. 검증 (`verify_h4.py`, 별도 프로세스, build_h4를 import하지 않음)
| # | 결과 |
|---|---|
| V1 입력 | 토크나이저 26파일 = 고정 해시. N-5 입력 4파일 = N-5 매니페스트 |
| V2 범위 | 청크 975,813개가 모두 정확히 한 번씩 있음. 참조 누락 0. V0 입력 = N-5 본문 176,104. 변형별 가중 합 = 975,813. 0 이하 값 0 |
| V3 재계산 | 표본 청크 20,371개(2% + 가장 긴 · 짧은 본문 각 500)에서 입력 41,984개를 독립 규칙으로 다시 만들고 다시 토큰화했다. 입력 ID와 5개 모델 토큰 수 모두 불일치 0 |
| V4 같음 | M3 = M4 불일치 0. M1 대 M2 불일치 0 |
| V5 재현성 | 6개 파일 byte-identical(sqlite 포함) |
| V6 격리 | N-5 파일 4개만 열었다. 예상 밖 파일 0, 소켓 사용 0(audit hook) |
| V7 보고서 | V0 분포 · 초과 수 · 입력 수를 다시 계산한 값이 보고서와 같음 |

## 8. 출력과 저장
- shard-0001: `h4_tokens.sqlite`(105MB, 표 `input`, `chunk_input`, `model`), `tokens/input.jsonl.gz`(19MB, 변형 · 입력별 글자 수, 문맥 글자 수, 청크 수, 모델별 토큰 수), `tokens/chunk_input.jsonl.gz`(40MB, 청크 → V0/V1/V2 입력 ID)
- shard-0002: `reports/h4_report.json`(분포 · 초과 · 유형별 · 히스토그램), `provenance.json`(revision · 파일별 sha256 · 설정 값 · 내장 truncation), `inputs_opened.json`, `resources.json`, code, input_ref, job(본 · 재현: state, events, stdout, log, resource samples, drive 스크립트 · 로그), verification(V1, Marek 다운로드 기록, 시험 실행 검증 · stdout · resources, 본 검증, repro 매니페스트 · 보고서)
- 정리 후 공간(`rsm df`, GiB): Parrot 112.1 가용 / 예산 92.1, Darek 13.9, Marek 73.8
- Marek model-cache: 26파일 79.8MB(`du` 61M), `MANIFEST-h4.json`. 가중치는 없다
- PPR 알림(실제 그룹): 시작 2 · 완료 2 · 📦 백업 완료 1(message_id 89–93). uncertain 0

## 9. 계획과 다른 점
| 항목 | 계획 | 실제 | 이유 |
|---|---|---|---|
| H4-b 문맥 입력 | `heading_norm + 본문` 하나 | V1(섹션 · 조항 원문 제목)과 V2(+ 문서 제목) 두 가지 | 승인 문구 "제목 및 섹션 문맥"과 N-5 계획 §6(섹션 + 조항 제목 접두어)에 맞췄다. 입력에 N-5 `doc.jsonl.gz`가 추가됐다 |
| 의존성 버전 | 승인 시 최신 안정판 | 2026-11-14 이전 판으로 고정(httpx2 · httpcore2 2.16.0, filelock 4.2.10, packaging 26.3, PyYAML 6.0.3) | 해석된 의존성 5개가 2주 이내 게시판이었다. 15개 모두 wheel sha256 고정(`tools/h4/requirements-*.txt`) |
| Parrot 설치 | `tokenizers` | `tokenizers` `--no-deps` | `huggingface_hub` 의존성은 `from_file()`에 필요 없다(import 시 로드되지 않음을 확인) |
| 소요 시간 | 10–25분 | 본 · 재현 · 검증 23분 | 추정 범위 안 |
| peak RSS | 2GB 미만 | 2.9GB | 변형 3개의 입력 문자열을 동시에 들고 있다. 가용 메모리 8.6GB 안이었고 순차 실행했다 |
| UNK 측정 | 모든 변형 | V0만 | V1 · V2는 V0 본문에 제목이 붙은 것뿐이다. V0에서 ID 목록 변환 비용이 크다 |
| heading 청크 문맥 | 제목 = 본문이면 생략 | 접두어는 제목이 본문과 글자 단위로 같을 때만 생략했다 | N-1 정규화(`B<sub>1</sub>` → `B_1`)로 본문과 제목 표기가 다른 소수 heading 청크에는 제목이 한 번 더 붙는다 |

## 10. 해석 (모델 선택에 쓰기 위한 사실)
- N-5 청크(최대 1,000자)는 XLM-R 계열에서 최대 843토큰, Qwen에서 최대 1,039토큰이다. **8,192 · 32,768 모델(M1 · M2 · M4 · M5)은 truncation이 없다.** 임베딩 단계에서 `max_seq_length`를 1,024(Qwen은 1,040 이상)로 낮춰도 아무것도 잘리지 않아서 CPU 비용을 줄일 수 있다.
- M3(512)는 청크 기준 약 20–21%가 잘린다(토큰 3–4% 손실). NB · PN에 집중된다. M3를 쓰려면 청크를 약 600자로 줄이거나 손실을 받아들여야 한다.
- 문맥 포함(V2)은 임베딩 입력을 10.6%, 토큰을 12% 늘린다.

## 11. 정리 결과 (2026-11-28 18:2x KST, 사용자 승인)
- 대상: Parrot staging `~/.cache/research-staging/k-drug-atlas-20261128-h4-tokens-01/`(`.work`만 있음, 82파일, 415,747,791B)
- 전체 manifest(경로 · 크기 · sha256 · 분류 · 보존 위치): `machine/h4-staging-preserved/WORK_MANIFEST.json`
  - preserved 53: 48개는 FINAL과 해시가 같다. 5개는 지우기 전에 저장소 `machine/h4-staging-preserved/`로 옮기고 해시를 대조했다
    - 옮긴 파일: `spec.json`(shard 구성 · 기대 해시), 시험 실행 `OUTPUT_MANIFEST.sha256` · `h4_report.json`, smoke-state job · events
    - events는 `.gitignore`의 `*.jsonl` 규칙 때문에 `smoke-h4.events.txt`로 이름만 바꿨다. 내용과 해시는 같다
  - re-downloadable 26: 토크나이저 · 설정 사본. 정리 직전 Marek 캐시를 `fetch_tokenizers.py --verify-only`로 다시 대조했다(26/26, 79,792,391B). 해시는 FINAL `reports/provenance.json`에 있다
  - regenerable 3: 시험 실행 데이터(`h4_tokens.sqlite`, `tokens/*.jsonl.gz`, 6.2MB). `build_h4.py --limit-chunks 20000`(commit `938c9d1`)로 다시 만들 수 있고, 기대 해시는 저장소의 시험 실행 매니페스트에 있다. 시험 실행 검증 · stdout · resources는 FINAL `verification/`에 있다
- 추가로 잃은 연구 증거: 없음. 파일 수(82)와 목록을 확인한 뒤 run staging 디렉터리를 지웠다
- 유지: Marek model-cache(61M, 26파일), Marek `~/Venvs/kda-hf`, Parrot `~/Venvs/kda-tok`
- 정리 후: `rsm df` Parrot 112.2G 가용 / 예산 92.2G, Darek 13.9G, Marek 73.8G(GiB). `kda status` HEALTH OK. Parrot 가용 공간은 btrfs 회수 지연 때문인지 0.1G만 늘었다(원인 미확인)

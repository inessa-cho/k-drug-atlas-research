# 임시 작업본 정리 · Darek 추론 환경 · E2 분산 벤치마크 · D2 다운로드 · E3 평가 데이터 초안 (2026-11-29)

- 승인 범위(2026-11-29): 임시 파일 정리, Darek 추론 환경 설치, E2 실행, 2차 모델 다운로드(D2), E3 평가 데이터 초안 작성. **E3 실제 검색 품질 평가, 전체 코퍼스 임베딩, 영구 검색 인덱스, RAG는 하지 않았다.** BGE-M3 ONNX 추가 다운로드(2.27GB)는 보류했다.
- rsm run(모두 COMPLETE, Darek full 백업 VERIFIED)
  - `k-drug-atlas-20261129-e2-bench-01`: shard-0001 lease 벡터 1,040파일 166.9MB, shard-0002 결과 · 로그 · 코드 67파일 5.2MB
  - `k-drug-atlas-20261129-e3-data-draft-01`: shard-0001 33파일 7.1MB
- kda job: `k-drug-atlas-20261129-e2-bench-01`(e2-bench, 8/8, exit 0), `k-drug-atlas-20261129-e3-data-draft-01`(e3-data, exit 0).
- 코드: `tools/e2/`(e2-v1), `tools/e3/`(e3-v1), `tools/e1/verify_d2.py`. 노드 배포본은 git과 같다(실행 전 3노드 해시 대조).
- 표기: **[실측]** 이번 측정값, **[추정]** 계산값.

## 0. 요약
1. **E2(M4 torch FP32, 1만 입력 271.5만 토큰)** [실측]
   - Parrot 단독 60.9분. Parrot+Darek 40.6분(1.50배), 3노드 독립 워커 35.7분(1.71배), Ray 2노드 40.3분(1.51배), Ray 3노드 35.5분(1.72배).
   - 동적 분배 효율(달성 처리량 ÷ 노드 처리량 합)은 0.997–0.998, 마지막 꼬리 구간은 8–15초다. **Ray와 독립 워커의 차이는 1% 미만이다.**
2. **노드 처리량(M4, 배치 8)** [실측]: Parrot 4스레드 740 토큰/초, **Darek 2스레드 385 토큰/초(0.52배, E1 추정 0.30–0.45배보다 높음)**, Marek 2스레드 155 토큰/초(0.21배).
   - 3노드 전체 코퍼스(M4) 예상은 **11.1–11.2시간**(Parrot 단독 19.1시간)이다.
3. **장애 복구** [실측]
   - Marek 워커 강제 종료는 0.24초(독립) · 0.22초(Ray) 만에 감지했고, 해당 lease를 재배정했다. 재시작 워커는 8.2 · 8.7초 뒤 준비됐다.
   - 코디네이터를 중단한 뒤 재개하면 확정 lease 6개를 12ms 만에 검증 · 재사용했다.
   - 모든 구성의 벡터는 Parrot 단독과 cos ≥ 0.99999999989로 같다.
4. **D2**
   - BGE-M3(safetensors 변환본 refs/pr/130)와 KURE-v1을 받았다(4.54GB, 해시 불일치 0).
   - 두 모델 모두 기본 클래스로 깨끗하게 로딩된다(trust_remote_code 없음, pickle 없음).
   - 모델 카드의 유사도 예시를 재현했다(최대 차이 0.0006 · 0.00005).
5. **E3 초안**
   - 질의 600개: gold 150개(Claude 초안, **사용자 검토 대기**), silver 450개, 영어 18.5%(정정), 답 없는 질의 10%.
   - 등급 qrels(text · product), 어려운 음성 5종, 근거 포함이 보장된 1만 부분 코퍼스, 제품 · 성분 단위 dev/test 분할, TREC 형식을 만들었다. 자동 검사는 모두 통과했다.
   - Mac(백업 사본)과 Parrot(FINAL)에서 각각 생성한 결과가 같다(재현 확인).
6. **정리**: Parrot ONNX 변환본 15.7GB, Marek 변환 시험 5.6GB 등을 전체 manifest 대조 뒤 삭제했다. 보존되지 않은 파일은 0개다.

## 1. 임시 작업본 정리 (완료)
- 절차: 대상 디렉터리의 **모든 파일**(sha256)을 보존본(rsm FINAL shard `k-drug-atlas-20261128-e1-bench-01`, git, EXPORT.json에 기록된 해시)과 대조했다. 보존본이 없는 파일 7개(약 120KB: 스테이징 spec, 중간 보고서, smoke 결과 2개, 세션 표식 2개, 합성 시험 입력 1개)는 git `docs/data-audit/2026-11-28/machine/e1-staging-preserved/`에 먼저 보존했다(합성 입력은 해시만 기록). 대조 결과 보존되지 않은 파일 0개를 확인한 뒤 삭제했다. 전체 목록은 같은 위치의 `WORK_MANIFEST.json`에 있다(commit 664c4a8).

| 노드 | 삭제 | 크기 | 분류 |
|---|---|---|---|
| Parrot | `~/.cache/kda-models/derived/{M3,M4,M5}` | 15.7GB(394파일) | 재생성 가능한 ONNX · INT8 변환본(해시는 shard-0002 `derived/*/EXPORT.json`) |
| Parrot | E1 staging `.work` | 77MB(229파일) | 226개 shard와 동일 + 3개 보존 |
| Marek | `temporary/e1-exporttest` | 5.6GB(24파일) | 12개 shard와 동일, 10개 재생성 가능(M4 ONNX, Parrot 변환본과 해시 동일), 2개 보존 |
| Marek | `e1-smoke`, `e1-fetch.json`, `e1-fetch.err`, E1 Marek 작업 디렉터리 | 7.4MB | shard와 동일 또는 보존 |
- 유지: 모델 가중치(Marek model-cache, Parrot `kda-models/hub` 2.8GB), 토크나이저, 추론 venv, 벤치마크 결과, 재현성 메타데이터.
- 여유 공간: Marek은 삭제량만큼(5.98GB) 늘었다. Parrot은 15.7GB를 지웠는데 9.98GB만 늘었다. H4 정리 때와 같은 btrfs 차이이며, 저우선 읽기 전용 점검 항목에 함께 기록한다(§9).

## 2. Darek 추론 환경 (완료)
- 설치 전 점검 [실측, 2026-11-29 14:03]

  | 항목 | 결과 |
  |---|---|
  | CPU | i7-4600U 2C/4T, 최대 3.3GHz, avx · avx2 · fma · f16c · sse4_2 있음. AVX-512 · VNNI 없음. governor schedutil |
  | 메모리 | 7,827MB 중 가용 6,796MB, 스왑 8,070MB(1,468MB 사용 중) |
  | 디스크 | / 34GB 여유(85% 사용). rsm 예산(여유 − 20GB) 13.4GB |
  | 온도 · 냉각 | 대기 31–35 °C(acpitz · coretemp), ThinkPad 팬 0rpm(대기), no_turbo 0 |
  | Docker(변경 · 중단 안 함) | habr-madlad-openai-pwa 0.39% · 26MiB, widget-board 0.29% · 90MiB, dream-museum 0.22% · 454MiB, youkan_haikyou 0.38% · 23MiB(모두 Up 10 days). 전체 CPU 98.6% 유휴 |
  | 기타 상주 | Ray worker(raylet 등), ollama 서비스 active(대기 상태), tailscaled, transmission |
- 설치: `~/Venvs/kda-embed`. Parrot · Marek과 같은 `requirements-kda-embed.txt`(wheel 43개 sha256 고정, `--require-hashes --only-binary :all: --no-deps`)로 설치했고 71초가 걸렸다. `pip check` 이상 없음, 1.3GB. Ray venv(`~/Venvs/ray-worker`)는 바꾸지 않았다.
- 모델: Parrot의 M4 사본을 Darek `~/.cache/kda-models`(노드 캐시)로 복사하고 해시를 대조했다(§4.3 초기 전송).
- E2 이후: Docker 컨테이너 4개가 모두 Up이고 자원 사용도 같다. 메모리 가용 6,782MB.

## 3. 2차 모델 다운로드 D2 (완료)
| 모델 | 출처 · revision | 라이선스 | 가중치 sha256 | 원본 대응 |
|---|---|---|---|---|
| M1 BAAI/bge-m3 | `refs/pr/130` commit `9a0624b8`(HF SFconvertbot safetensors 변환, **유지보수자 미병합**) | MIT | `993b2248881724788dcab8c644a91dfd63584b6e5604ff2037cb5541e1e38e7e`(2,271,064,456B) | PR 부모 = 고정 revision `5617a9f6`. tree 비교 결과 추가된 파일은 `model.safetensors` 하나뿐이고 변경 · 삭제는 없다. 원본 `pytorch_model.bin`(sha256 `b5e0ce34…`)은 2024-01-28 이후 바뀌지 않았다. 2024-04부터 2025-08까지 독립적으로 생성된 변환 PR 5개(#46 · #71 · #103 · #118 · #130)의 sha256이 모두 같다 |
| M2 nlpai-lab/KURE-v1 | main `444abe2a`(E1 계획 때 고정한 revision과 같음) | MIT(base_model: BAAI/bge-m3 fine-tune) | `c18156e80caf8ff4…`(2,271,064,456B) | 저장소 원본 safetensors |
- 다운로드: Marek model-cache, 16파일 4,576,316,436B(토크나이저는 H4 캐시 blob 재사용), 956초, 해시 불일치 0. 기록: `MANIFEST-d2.json`, git `docs/data-audit/2026-11-29/machine/d2/`.
- 받지 않은 것: `pytorch_model.bin`(pickle), `onnx/*`(2.27GB, 보류), `colbert_linear.pt`, `sparse_linear.pt`, `*.py`. pickle은 어떤 방식으로도 열지 않았고, `trust_remote_code`는 쓰지 않았다.
- 검증(Marek, `tools/e1/verify_d2.py`, `D2_VERIFY.json`)
  - safetensors 헤더: 두 모델 모두 텐서 391개, 전부 F32, 파라미터 567,754,752개.
  - 로딩: `XLMRobertaModel`(transformers 기본 구현). missing · unexpected · mismatched key 0.
  - pooling: `1_Pooling` = CLS, `modules.json` = Transformer → Pooling → Normalize, max_len 8,192.
  - 모델 카드 수치 재현(고정 revision의 README 예시)
    - BGE-M3 dense 유사도 FP32 [[0.6259, 0.3475], [0.3499, 0.6782]], 카드 값(fp16 추론) [[0.6265, 0.3477], [0.3499, 0.678]]. 최대 차이 0.0006(허용 0.003).
    - KURE-v1 [[1, 0.6967, 0.5306], [0.6967, 1, 0.4427], [0.5306, 0.4427, 1]]. 카드 값과의 최대 차이 0.00005(허용 0.001).
  - 판정: 두 모델 모두 통과. E3 품질 비교 후보로 쓸 수 있다.

## 4. E2 분산 임베딩 벤치마크 (완료)
### 4.1 설계 (승인안 반영)
- 공통 조건
  - 모델 M4(gte-multilingual-base), torch FP32, 배치 8. 스레드는 물리 코어 수(Parrot 4, Darek 2, Marek 2).
  - 입력 S10K = E1 S2000 + 비례 층화 8,000(271.5만 토큰, 입력 ID · 텍스트 · 부분집합이 E1과 같음을 확인).
- 동적 분배(`e2_sched`)
  - 작업을 20입력 단위로 나눴다(길이 섞임). lease 크기 = 노드 처리율(EWMA) × 120초.
  - 꼬리 구간에서는 남은 양을 처리율 비례로 나눈다. 반 단위 미만이면 느린 노드에는 주지 않는다.
  - 큐가 비면 빠른 노드가 느린 노드의 lease를 투기 재실행할 수 있다. 이번에는 꼬리가 짧아 발생하지 않았다.
- 독립 워커(A · B)
  - Parrot 코디네이터가 ssh 파이프로 각 노드 워커에 lease를 준다. 새 키나 열린 포트는 쓰지 않는다.
  - 원격 결과는 rsync로 받아 MANIFEST sha256을 검증한 뒤 확정한다(`LEASE.json` = 재개 표식).
- Ray(C)
  - 기존 클러스터와 Ray venv를 그대로 쓴다. actor를 노드마다 1개(num_cpus = 스레드, node:IP 고정)로 두고, actor가 kda-embed 워커를 자식 프로세스로 실행한다.
  - 결과는 object store로 전달하고, 장애는 RayActorError로 감지한다. Ray 설정 · venv · 시작 스크립트는 바꾸지 않았다.
- 순서: A → B2 → B3 → C2 → C3 → FB → FC. 각 구성 전에 쿨다운 120초를 두었다(Parrot 시작 온도 32–40 °C).

### 4.2 구성별 결과 [실측]
| 구성 | 노드 | 전체 시간 | 토큰/초 | 입력/초 | 가속(vs A) | 분배 효율 | 시작(최종 노드 준비) | 꼬리 | lease | 전체 코퍼스 M4 예상 |
|---|---|---|---|---|---|---|---|---|---|---|
| A 단독 | P | 3,653.9초(60.9분) | 743.1 | 2.74 | 1.00 | 1.001 | 7.0초 | 71.1초* | 30 | **19.1시간** |
| B2 독립 | P+D | 2,437.4초(40.6분) | 1,114.0 | 4.10 | 1.499 | 0.998 | 7.7초 | 8.7초 | 42 | 12.8시간 |
| B3 독립 | P+D+M | 2,140.6초(35.7분) | 1,268.5 | 4.67 | 1.707 | 0.997 | 8.3초 | 14.6초 | 52 | 11.2시간 |
| C2 Ray | P+D | 2,420.0초(40.3분) | 1,122.0 | 4.13 | 1.510 | 0.998 | 8.2초 | 8.3초 | 42 | 12.7시간 |
| C3 Ray | P+D+M | 2,130.0초(35.5분) | 1,274.8 | 4.70 | 1.715 | 0.998 | 9.3초 | 8.8초 | 54 | **11.1시간** |
- \* A는 노드가 하나뿐이라 마지막 lease 시간이 곧 꼬리다.
- 분배 효율 = (전체 토큰 ÷ (완료 − 시작)) ÷ 노드별 lease 처리율 중앙값의 합.
- 전체 코퍼스 = V1 M4 51,276,554토큰 ÷ 시작 후 처리율 + 시작 시간.
- Marek을 뺀 2노드 Ray(C2)도 비교했다. Marek을 더하면 B · C 모두 12–14% 빨라진다(B2 → B3 −12.2%, C2 → C3 −12.0%).

### 4.3 비용 분리 [실측]
| 항목 | 결과 |
|---|---|
| 초기 전송 | M4 스냅샷 Parrot → Darek 628MB 58.0초(10.8MB/s) + 해시 검증 2.7초. 입력 표본 3.7MB → Darek 0.7초, → Marek 1.2초(sha 일치). Marek은 기존 model-cache를 쓰고 해시 검증만 3.1초 |
| 모델 로딩(워커 시작 → 준비) | 가중치 해시 검증 2.3–2.8초 + 로딩 3.1–3.7초 = 6.5–7.8초. Ray actor 생성 → 준비 6.6–7.9초, ray.init 0.1초 |
| 정상 상태 처리량 | 노드별 lease 중앙값: Parrot 736–744, Darek 380–391, Marek 154–155 토큰/초. 노드 사용률 0.991–1.000 |
| 결과 수집(네트워크) | Darek 3,420입력 → 10.6MB, rsync 합계 7.2초, 최대 지연 0.41초(B2). Ray object 전송 합계 2.2–4.3초, 최대 지연 1.1초. 노드 송신 Darek 26–31MB, Marek 18–20MB(구성당, ssh · Ray 제어 포함). Parrot 수신 43–49MB에는 배경 트래픽이 포함된다(A 단독도 49MB) |
| 체크포인트 | lease마다 원자적 쓰기 + sha256 0.05–0.16초(구성 합계), 재개 스캔 12ms |
| 꼬리 | 8–15초(다노드) |
- 결론: 계산이 전체 시간의 99% 이상을 차지한다. 전송 · 로딩 · 체크포인트 비용은 1% 미만이다.

### 4.4 노드 자원 [실측]
| 노드 | peak RSS(워커) | 최고 온도 | 평균 · 최저 클럭 | throttle 카운터 증가(구성당) |
|---|---|---|---|---|
| Parrot | 2.2–2.25GB | 87–89 °C | 2.05–2.10GHz · 1.46–1.68GHz | core 100만–180만, package 280만–470만(지속적인 발열 스로틀링) |
| Darek | 2.1–2.26GB | 71–76 °C | 2.06–2.13GHz · 1.45–1.77GHz | 0 |
| Marek | 2.1–2.2GB | 79–80 °C | 2.86–2.99GHz · 2.15GHz | 0 |
- Parrot은 E1과 마찬가지로 계속 스로틀링 상태다. 그래도 lease 처리율은 740 토큰/초로 E1 실측과 같다(지속 처리량).
- Darek lease 중 일부가 270–280 토큰/초로 느렸다(B2 · B3 · C2에서 최소값). Docker · ollama 등 공존 서비스 영향으로 추정하지만 원인은 확인하지 않았다.
- Marek은 E1(배치 8, 167)보다 7% 낮은 155 토큰/초였다.

### 4.5 수치 일관성 [실측] (같은 입력, 구성 · 노드 대 A)
- B2 · B3 · C2 · C3 · FB · FC의 모든 노드 결과 대 A: cos 최소 ≥ 0.99999999989, 최대 절대오차 ≤ 1.95e-6.
- 노드별: Darek(AVX2 · FMA) cos 최소 0.99999999994, Marek(AVX) 0.99999999996.
- A 대 E1 P-M4-torch main(배치 1, 2,000입력): cos 최소 0.99999999996.
- 계획 기준(같은 백엔드 노드 간 ≥ 0.99999)을 크게 넘는다. **3노드 어느 것을 E4에 써도 된다.**

### 4.6 장애 복구 [실측] (S2000, 545,955토큰)
| 시험 | 내용 | 결과 |
|---|---|---|
| FB 독립 워커 | 진행 30%에서 Marek 워커 SIGKILL | ssh EOF로 0.24초 만에 감지했다. lease 1개(18,659토큰)를 재배정하고, 재시작 워커는 kill 후 8.2초 뒤 준비됐다(로딩 3.6초) |
| FB 코디네이터 | 진행 61%에서 코디네이터 비정상 종료(rc 3) → 재개(--resume) | 남은 워커는 진행 중이던 lease를 끝내고 85.7초 안에 종료했다. 재개 실행이 LEASE.json · MANIFEST를 검증해 lease 6개(61단위)를 12ms 만에 재사용했고, 나머지를 185.5초에 완료했다. 중복 · 누락 0 |
| FC Ray | 진행 30%에서 Marek actor + 워커 SIGKILL | RayActorError로 0.22초 만에 감지했다. lease 1개를 재배정하고, 새 actor는 8.7초 뒤 준비됐다. 전체 449.1초(무장애 예상 약 440초 = 545,955토큰 ÷ 노드 처리율 합 1,265 + 시작 9초, 대비 약 +9초) |
- 손실 계산량은 kill 시점에 lease가 막 시작돼 0.4초였다. 최악의 경우는 lease 하나(목표 120초)다. lease 목표 시간이 최대 손실을 정한다.

### 4.7 Ray 대 독립 워커
- 처리량 · 효율은 같다(차이 0.5–0.7%로 측정 변동 범위).
- Ray: 배치 · 장애 감지 · 결과 전송을 기본으로 제공한다. 대신 actor 준비가 약 1초 더 걸리고, 클러스터 상태에 의존하며, 드라이버 재시작 뒤 재개는 시험하지 않았다.
- 독립 워커: Ray와 무관하게 ssh · rsync · rsm만으로 동작하고, 코디네이터 재개를 시험했다.
- **권장: E3 · E4 실행에는 독립 워커(B3)를 기본으로 쓴다.** Ray는 같은 성능의 대안으로 남겨 둔다.

### 4.8 전체 코퍼스 예상(갱신) **[추정, E1 모델 비율 × E2 3노드 가속 1.71배]**
| 모델 | Parrot 단독(E1) | 3노드 |
|---|---|---|
| M4 gte-base | 19.1시간 | **11.1–11.2시간 [실측 기반]** |
| M3 e5-large(512) | 49.9시간 | 약 29시간 |
| M1 BGE-M3 · M2 KURE-v1(8,192) | 약 52–55시간 | 약 30–32시간 |
| M5 Qwen3-0.6B | 109.4시간 | 약 64시간 |
- 모델마다 Darek · Marek의 상대 속도가 M4와 같다고 가정했다(E1에서 Marek 비율이 M3 0.229, M4 0.225로 비슷했다). E4 전에 모델별 lease 처리율로 확정한다.

## 5. E3 평가 데이터 초안 (완료 · 사용자 검토 대기)
- 산출: rsm run `k-drug-atlas-20261129-e3-data-draft-01`(Parrot, FINAL 원천에서 재생성) · 코드 `tools/e3/`(e3-v1) · 검토표 `docs/data-audit/2026-11-29/E3_GOLD_REVIEW.md`.
- 원천: N-5 `n5-chunks-02`(chunk set `8c40818decf3`), H4 `h4-tokens-01`(V1 입력 규칙 · 토큰), N-4 `n4-kg-01`(제품 · 성분), N-3 `n3-dur-recall-01`(DUR 쌍 · 회수). 모두 FINAL run이며, 해시는 `PROVENANCE.json`에 있다. V1 입력 188,680개를 다시 만들었고 H4 id와의 불일치는 0이다.
- 문서 단위: 서로 다른 V1 입력(docid = V1 input id).
- 질의 600개

  | 구분 | gold(Claude 초안, 사용자 검토) | silver(템플릿 자동) |
  |---|---|---|
  | 수 | 150(dev 89 / test 61) | 450(dev 273 / test 177) |
  | 영어 | 32(21%) | 79(18%) |
  | 답 없는 질의 | 15 | 45(성분명 부재 확인 6개 포함) |
  | 유형 | 효능 15, 용법 15, 부작용 15, 금기 8 · 임부 6 · 소아 3 · 고령자 3, 상호작용 15, 성분 12, DUR 병용 12, 회수 12, 쉬운 말 19, 답 없음 15 | 효능 50, 용법 50, 부작용 50, 금기 20 · 임부 15 · 소아 8 · 고령자 7, 상호작용 40, 성분 40, DUR 병용 40, 회수 40, 쉬운 말 45, 답 없음 45 |
  - 전체 영어 비율 18.5%(111/600), 답 없는 질의 10%(60/600). (2026-11-29 정정: 처음에는 gold 영어 36개, 19.2%로 잘못 적었다)
- 정답 등급
  - text-level: 2 = 대상 제품의 해당 조항(DUR · 회수는 연결된 규칙 · 사유 텍스트, 성분 질의는 그 성분 단일 제품 전체), 1 = 같은 주성분 조합인 다른 제품의 같은 조항.
  - product-level: 대상 제품 2, 같은 성분의 다른 제품 1.
  - `qrels_full_*`(전체 코퍼스 기준)과 `qrels_*`(부분 코퍼스 기준)를 따로 낸다.
- gold 근거: 질의마다 답이 들어 있는 근거 docid를 지정했다(`evidence`, 그중 하나면 충분). 근거가 grade 2에 속하는지 자동으로 검사한다.
- 부분 코퍼스 10,000개(M4 2,800,264토큰). 포함 사유(문서당 여러 개 가능): 근거 162, 기타 grade 2 853, 같은 성분 다른 제품 1,007, BM25 상위 4,800, 비슷한 경고 719, 비슷한 제품명 211, 적용 조건 충돌 202, 무작위 4,236(문서 그룹 비율대로 층화).
- 어려운 음성: `hard_negatives.jsonl`에 질의마다 유형별 목록이 있다(BM25 상위 50, 같은 성분, 비슷한 이름, 비슷한 경고, 조건 충돌). 무작위 음성과 구분해 기록한다.
- 분할: 대상 제품 · 주성분 조합 · 양성 텍스트를 공유하는 질의끼리 묶은 연결 요소 374개(최대 41질의)를 dev 60 / test 40으로 나눴다. 검사 결과 dev와 test가 공유하는 제품 · 성분 · 양성 텍스트는 0개다. test 파일의 sha256은 `split.json`에 기록했다. **gold 검토를 확정한 뒤 다시 생성해 잠근다.**
- 형식: `queries_{gold,silver}.jsonl`, TREC qrels `qid 0 docid grade`, 제품 qrels `qid item_seq grade`, `corpus.jsonl.gz`(문서 · 토큰 수 · 포함 사유), `PROVENANCE.json`, `CHECKS.json`, `STATS.json`.
- Adaptive/Agentic IR 재사용
  - gold `evidence_sets`(충분 근거 목록), `answerable`, `sufficiency`(gold는 검토 대상, silver는 근사치로 표시)를 둔다.
  - DUR 병용 질의는 두 제품을 대상으로 한다.
  - 답 없는 질의는 abstention과 검색 중단 평가에 쓴다.
- 자동 검사(`CHECKS.json`, 모두 통과)
  - 근거가 코퍼스에 있다.
  - 답이 있는 질의마다 grade 2가 코퍼스에 있다.
  - BM25 음성에 양성이 없다.
  - dev · test가 분리돼 있다.
  - 부재 성분명(영문 · 한글)이 코퍼스와 제품명 어디에도 없다.
- 알려진 한계(초안)
  - silver 템플릿은 제형을 보지 않는다. 그래서 크림 · 외용제에 "먹기 전에" 같은 어색한 문장이 섞인다(평가 비중은 gold가 대표).
  - silver의 충분 근거는 "아무 grade 2 텍스트"라는 근사치다.
  - 비슷한 제품명 · 조건 충돌 음성은 질의당 평균 0.4 · 0.3개로 적다.
  - 성분 질의는 grade 2가 최대 55개로 넓다.

## 6. 계획과 달라진 점 · 기록
1. E2 입력은 E3 부분 코퍼스가 아니라 S10K(E1 S2000 포함)를 썼다. E3 코퍼스는 gold 질의가 확정돼야 고정되므로 E2와 분리했다. 그래서 E2 벡터를 E3에 다시 쓰지 않는다.
2. 초기 전송(transfer.json)은 smoke 시험에 필요해서 본 job 시작 전에 따로 측정했다(본 job은 이 결과를 재사용).
3. smoke 시험 3개(S100 · S300: 워커 kill, 코디네이터 중단 · 재개, Ray actor kill)를 먼저 실행했다. 결과는 shard에 `smoke/`로 보관했다.
4. 투기 재실행은 구현했지만 꼬리가 짧아 한 번도 발생하지 않았다.
5. Darek prior는 smoke 측정으로 250 → 360 토큰/초로 바꿨다(첫 lease 뒤 실측값으로 대체됨).
6. E3 kda job은 단계마다 별도 프로세스에서 API를 호출해 진행률이 0/None으로 표시됐다(완료 · 실패 기록은 정상).
7. D2 다운로드 중 `pytorch_model.bin`의 전체 sha256을 기억에 의존해 적었다가 API 값과 대조해 확인했다(값 일치).

## 7. 다음 승인 항목
| # | 항목 | 내용 | 비용 **[추정]** |
|---|---|---|---|
| F1 | **gold 150 검토** | `E3_GOLD_REVIEW.md`에서 승인 · 수정 · 제외를 표시해 주면 `gold_drafts_v2`로 반영해 다시 생성하고, test sha256을 잠근다 | 사용자 검토 |
| F2 | E3 실제 평가 | 부분 코퍼스 1만(280만 토큰)을 5모델로 임베딩(독립 워커 3노드, torch FP32)하고, 질의 600 × 5를 임베딩한다. BM25 기준선, text · product 지표, dev/test 분리, FP32 대 FP16 저장 비교 | 임베딩 약 9시간(M4 0.6, XLM-R large 3종 각 1.6–1.7, M5 약 3.5) |
| F3 | M3 512 truncation 비교 · 재청킹(B6) | E3 초기 결과 뒤 결정 | – |
| F4 | BGE-M3 ONNX 비트 비교 | 계속 보류(2.27GB) | – |
| F5 | E4 · 인덱스 · RAG | E3 결과 뒤 | – |
| F6 | 임시 파일 정리 | 아래 목록 | – |

### 정리 후보 (삭제하지 않음. 승인 뒤 전체 manifest 대조를 거쳐 정리)
| 노드 | 경로 | 크기 | 내용 | 보존본 |
|---|---|---|---|---|
| Parrot | `~/.cache/research-staging/k-drug-atlas-20261129-e2-bench-01/.work` | 209MB | E2 작업본(node-parrot Ray 사본 42MB 포함) | shard-0001 · 0002(Ray 사본은 수집본과 같은 내용) |
| Parrot | `~/.cache/research-staging/k-drug-atlas-20261129-e3-data-draft-01/.work` | 7.1MB | E3 작업본 | shard-0001 |
| Darek | `~/.cache/research-staging/k-drug-atlas-20261129-e2-bench-01` | 47MB | Darek lease 원본 · 표본 | 수집 · 검증된 shard 사본 |
| Marek | `~/research-scratch/temporary/k-drug-atlas-20261129-e2-bench-01` | 13MB | Marek lease 원본 · 표본 | 동일 |
| Marek | `temporary/d2-sources.json`, `d2-fetch.{json,err}`, `d2-verify.err`, `D2_VERIFY.json` | 32KB | D2 기록 | git `machine/d2/`(fetch · verify · manifest) |
- 유지: Darek `~/.cache/kda-models`(M4 599MB, E3 실행 때 필요), 모든 venv, Marek model-cache(D1 · D2 가중치).

## 8. 운영 · 보안
- GitHub 인증은 바꾸지 않았다(토큰 변경 · 폐기 · 출력 없음).
- 기존 Ray 클러스터 · venv · 시작 스크립트와 Darek Docker 서비스는 변경 · 중단하지 않았다.
- 장시간 작업은 kda job으로 기록했다(진행률 · heartbeat · 실패). 산출물은 rsm으로 저장했고, Darek 백업을 검증했다.
- 저우선 읽기 전용 점검: Parrot btrfs에서 삭제량과 여유 증가량의 차이가 H4 · E1 정리 모두에서 나타났다(E1 정리 15.7GB 삭제 → 9.98GB 증가). 점검할 때 sudo 명령(`btrfs filesystem usage /`, `btrfs subvolume list /`)을 안내한다.

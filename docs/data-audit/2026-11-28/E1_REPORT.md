# E1 임베딩 모델 · 백엔드 소규모 벤치마크 결과 (run `k-drug-atlas-20261128-e1-bench-01`, **COMPLETE**)

- 승인 범위(2026-11-28): 1차 모델 다운로드(D1, M3 · M4 · M5), Parrot · Marek 추론 venv 설치, E1 소규모 벤치마크. **E2 실행, Darek 설치, 2차 다운로드(D2), E3 실제 평가, 전체 코퍼스 임베딩, 영구 인덱스, RAG는 승인 범위 밖이며 하지 않았다.**
- 실행: Parrot 2026-11-28 22:22:51 – 11-29 04:44:42(6시간 22분, 재실행 포함), Marek 2026-11-28 21:45:46 – 약 23:50. kda job 3개(`…-e1-bench-01`, `…-e1-bench-01-marek`, `…-e1-bench-01-retry`).
- 보관: rsm run COMPLETE. shard-0001(표본 벡터 130파일, 77.0MB), shard-0002(결과 · 로그 · 증거 · 코드 125파일, 3.2MB). Darek full 백업 VERIFIED. 분석 결과는 `shard-0002/reports/e1_report.json`.
- 코드: `tools/e1/`(e1-v1, commit 0a305a5 + 이 보고의 commit). 노드 배포본은 `~/.local/lib/kda-e1`.
- 표기: **[실측]** 이번 측정값, **[추정]** 계산값(근거 명시).

## 0. 요약
1. **모든 모델에서 기본 백엔드는 PyTorch FP32다.** ORT FP32는 torch보다 8–15% 느리고 메모리를 2–3배 쓴다. ORT INT8(동적 양자화)은 세 모델 모두 품질 기준을 넘지 못했다. M3는 cosine 0.991로 통과했지만 top-10 겹침이 0.857이다. M4와 M5는 cosine에서 탈락했다. 이 CPU들에는 VNNI가 없어 INT8 가속도 1.17–1.36배에 그쳤다.
2. **전체 코퍼스(V1 188,680입력) Parrot 단독 FP32 [실측 기반]:** M4(gte-base) 19.2시간, M3(e5-large, 512 truncation) 49.9시간, M5(Qwen3-0.6B) 109.4시간. 3노드 동적 분배 이론값 **[추정]**은 M4 약 11–13시간, XLM-R large 약 30–36시간, M5 약 65–72시간이다.
3. **수치 일관성:** 배치 · 스레드 · 백엔드(torch ↔ ORT FP32) · 노드(AVX 전용 Marek ↔ AVX2 Parrot)를 바꿔도 cosine ≥ 0.99999999996, 최대 절대오차 ≤ 9.6e-7이었다. FP16 **저장**은 cosine ≥ 0.99999997, top-10 겹침 평균 0.999 이상으로 사실상 무손실이다. BF16 **연산**은 FP32보다 약 9배 느렸다(가속 없음).
4. **노드 제약:**
   - Parrot은 계속 86–90 °C에서 돌았다(평균 2.0–2.3GHz). 따라서 측정값이 곧 지속 처리량이다.
   - Marek은 Parrot의 0.22–0.23배다. AVX만 쓰는 torch 경로가 정상 동작했고 벡터도 동일했다. 다만 메모리 때문에 ONNX 변환이 실패했다.
   - ORT FP32는 메모리가 큰 노드에서도 위험했다. Parrot 15.5GB에서 M5 배치 32가 OOM으로 종료됐다.
5. **권장 다음 단계(§8):**
   - E2를 M4 + torch FP32로 실행하고, 그 전에 Darek venv를 설치한다.
   - D2(BGE-M3 · KURE-v1, 4.54GB)를 받는다. BGE-M3는 safetensors 변환본 + 자체 ONNX 변환으로 한다(§7).
   - E3 부분 코퍼스는 1만 입력으로 한다. 5모델 V1 임베딩에 Parrot 약 15시간, 3노드 약 9–10시간이 걸린다 **[추정]**.

## 1. 실행 환경 [실측]
| 항목 | 내용 |
|---|---|
| venv | `~/Venvs/kda-embed`(Parrot · Marek, 각 1.3GB), wheel 43개 sha256 고정(`tools/e1/requirements-kda-embed.txt`), `pip check` 통과. Ray venv · H4 venv는 바꾸지 않았다 |
| 주요 패키지 | torch 2.15.0+cpu, transformers 5.23.0, onnxruntime 1.32.0, onnx 1.23.2, tokenizers 0.23.3, safetensors 0.8.0, numpy 2.5.4 |
| 설치하지 않은 것 | sentence-transformers(scipy · scikit-learn을 끌어옴), optimum, OpenVINO. pooling은 고정된 `1_Pooling/config.json` · `modules.json`대로 직접 구현하고 대조했다 |
| 가중치 | D1 3개 `model.safetensors` 2,922,165,434B + 설정 파일. Marek에서 받아(23파일, 해시 불일치 0) Parrot `~/.cache/kda-models`로 복사(해시 재대조). pickle · `*.py` 0개 |
| 로딩 | `AutoModel.from_pretrained(trust_remote_code=False, use_safetensors=True, local_files_only=True)`. M3 `XLMRobertaModel`, M4 `GteModel`(transformers 기본 구현, remote code 없음), M5 `Qwen3Model`. missing · mismatched key 0. M4는 사용하지 않는 `classifier.weight/bias`만 unexpected |
| pooling | M3 mean, M4 CLS, M5 last token(오른쪽 padding 기준). 모두 L2 정규화. max_len M3 512, M4 8192, M5 32768 |
| 격리 | 벤치 프로세스는 audit hook으로 소켓을 막고(`HF_HUB_OFFLINE=1`), 실행 전 가중치 · ONNX 해시를 대조했다 |
| 표본 | H4 V1 188,680입력에서 M3 토큰 길이 4구간 층화 2,000개(S2000), 그 안의 S300 · S100(seed 20261128). 세 모델 모두 토큰 수가 H4와 일치(불일치 0) |

## 2. 모델별 성능 비교 (Parrot, 4스레드) [실측]
| 모델 · 백엔드 | 최적 배치 | 토큰/초 | 입력/초 | 전체 코퍼스(시간) | cold load → 첫 벡터 | peak RSS | 품질 기준 |
|---|---|---|---|---|---|---|---|
| **M4 torch FP32** | 1–8 | **742**(S2000) | 2.72 | **19.2** | 8.4초 | 3.1GB | 기준 |
| M4 ORT FP32 | 8 | 631 | 2.31 | 22.5 | 2.6초 | 9.6GB | 동일(cos 1.0) |
| M4 ORT INT8rr | 16 | 831 | 3.05 | 16.9 | 1.1초 | 3.6GB | **탈락**(cos min 0.891, top-10 0.73) |
| M4 torch BF16 | 8 | 83(8입력) | 0.21 | – | 9.7초 | 2.0GB | cos 0.99987, 약 9배 느림 |
| **M3 torch FP32** | 4 | **276**(S2000) | 1.04 | **49.9** | 10.1초 | 4.6GB | 기준 |
| M3 ORT FP32 | 8 | 250 | 0.95 | 54.9 | 4.0초 | 7.9GB | 동일 |
| M3 ORT INT8rr | 8 | 374(S2000) | 1.42 | 36.8 | 2.1초 | 5.7GB | **탈락**(cos min 0.991 통과, top-10 0.857) |
| M3 ORT INT8u8 | 16 | 311 | 1.18 | 44.2 | 2.1초 | 2.5GB | (속도만 측정) |
| **M5 torch FP32** | 4 | **170**(S2000) | 0.48 | **109.4** | 10.4초 | 4.6GB | 기준 |
| M5 ORT FP32 | 8 | 156 | 0.44 | 118.8 | 6.3초 | 6.7GB(bs ≤ 8) | 동일. **bs 32 OOM** |
| M5 ORT INT8rr | 16 | 205 | 0.57 | 90.4 | 3.6초 | 5.6GB | **탈락**(cos min 0.567) |

- 전체 코퍼스 시간: 길이 구간별 초/토큰 × H4 V1 모집단 구간별 토큰 수(truncation 반영)로 계산했다. 모집단 토큰 수는 M3 49,501,715(512에서 자름), M4 51,276,554, M5 67,117,892다. 평균 처리율로 계산한 값과 1% 안에서 같다.
- 모델 로딩은 cold 기준 10초 이하다. 전체 작업 시간에 비하면 무시할 수 있지만, E2 재시작 비용에는 넣는다(§5). torch cold load가 ORT보다 긴 것은 F16 · BF16 배포본을 FP32로 바꾸기 때문이다.
- 토크나이저 처리량은 46만–114만 토큰/초로 병목이 아니다(전체 코퍼스 약 1–2분).

### 2.1 입력 길이별 토큰/초 (Parrot)
| 구성 | 0–127 | 128–255 | 256–511 | 512–1,023 |
|---|---|---|---|---|
| M4 torch bs 1(S2000) | 634 | 760 | 760 | 743 |
| M4 ORT FP32 bs 8(S300) | 762 | 713 | 620 | 602 |
| M3 torch bs 4(S2000) | 284 | 296 | 274 | 268(512에서 자름) |
| M3 ORT INT8rr bs 8(S2000) | 471 | 429 | 368 | 346 |
| M5 torch bs 4(S2000) | 191 | 192 | 179 | 165 |
- torch는 길이에 거의 무관하다. 128토큰 미만에서 배치 1이 느린 것은 호출당 고정비 때문이다. ORT와 INT8은 길이가 길수록 느려진다(-20–26%). 1,024토큰 이상 입력은 M5에만 있고 토큰 2,059개뿐이라 외삽했다.

### 2.2 배치 크기별 토큰/초 (Parrot, 4스레드, S300. 배치 1만 S100)
| 구성 | 1 | 4 | 8 | 16 | 32 |
|---|---|---|---|---|---|
| M4 torch | 753 | 744 | 738 | 709 | 644 |
| M3 torch | 276 | 281 | 278 | 269 | 253 |
| M5 torch | 170 | 170 | 167 | 153 | 138 |
| M4 / M3 / M5 ORT FP32 | – | – | 631 / 250 / 156 | 604 / 243 / 147 | 554 / 234 / **OOM** |
- 길이순으로 묶어도 배치 32에서는 padding이 9–16% 늘고 attention 비용도 커진다. **배치 1–8이 최적**이다. 배치를 키워서 얻는 이득은 없다.

### 2.3 CPU 스레드 수별 토큰/초 [실측]
| 구성 | 1 | 2 | 4 | 8(HT) |
|---|---|---|---|---|
| Parrot M4 torch | 294 | 498 | **734** | 682 |
| Parrot M3 torch | 111 | 182 | **268** | 247 |
| Parrot M5 torch | 70 | 114 | **168** | 149 |
| Parrot ORT FP32 M4 / M3 / M5 | – | – | **608 / 238 / 147** | 581 / 223 / 138 |
| Marek M4 torch | 92 | **160** | 150(HT) | – |
| Marek M3 torch | 34 | **61** | 58(HT) | – |
- **물리 코어 수(Parrot 4, Marek 2)가 최적**이다. 하이퍼스레딩을 쓰면 4–12% 느려진다. 1 → 4스레드 확장은 2.4–2.5배다.

### 2.4 지속 처리량 · 발열 (10분 연속) [실측]
| 구성 | 반복 | 처음 → 끝 | 온도 | 클럭 |
|---|---|---|---|---|
| Parrot M3 torch | 7 | 270.2 → 269.3(-0.3%) | 86–87 °C | 2.1–2.4GHz |
| Parrot M3 INT8rr | 8 | 348.9 → 347.0(-0.5%) | 86–87 °C | 1.75–2.2GHz |
| Marek M4 torch | 4 | 160.3 → 160.3(0.0%) | 75–77 °C | 2.6–3.1GHz |
- Parrot은 모든 그룹에서 최고 87–90 °C, 평균 클럭 2.0–2.3GHz였다(i5-8250U 기본 1.6, 최대 3.4GHz). 순간적으로 1.0GHz까지 떨어지기도 했다. 이미 발열 한계에서 안정된 상태라 10분 동안 처리량 변화가 1% 미만이다. 따라서 위 수치를 장시간 작업의 처리량으로 써도 된다.

## 3. 수치 일관성 [실측] (cosine은 float64로 계산)
| 비교 | cos 최소 | 최대 절대오차 | top-10 겹침(평균 / 0.9 이상 비율) |
|---|---|---|---|
| torch 배치 4 · 8 · 16 · 32 vs 1(M3 · M4 · M5) | ≥ 0.99999999998 | ≤ 5.7e-7 | – |
| torch 스레드 1 · 2 · 8 vs 4(M3 · M4 · M5) | ≥ 0.99999999989 | ≤ 5.4e-7 | – |
| ORT FP32 vs torch FP32(S300, M3 · M4 · M5) | ≥ 0.99999999996 | ≤ 9.6e-7 | 0.9997–1.0 / 100% |
| Marek(AVX) vs Parrot(AVX2 · FMA) torch(M3 · M4) | ≥ 0.99999999998 | ≤ 8.5e-7 | 0.9997 · 1.0 / 100% |
| FP16 저장 vs FP32(S2000, M3 · M4 · M5) | ≥ 0.99999997 | ≤ 6.1e-5 | 0.9991–0.9998 / 100% |
| torch BF16 연산 vs FP32(M4, 8입력) | 0.99987 | 2.4e-3 | – |
| ORT INT8rr vs FP32: M3 | 0.991(평균 0.994) | 0.020 | 0.857 / 57% |
| ORT INT8rr vs FP32: M4 | 0.891(평균 0.931) | 0.075 | 0.732 / 22% |
| ORT INT8rr vs FP32: M5 | 0.567(평균 0.758) | 0.184 | 0.577 / 7% |
- top-10 겹침은 표본 문서 각각을 질의로 삼아 같은 표본 안의 이웃 10개를 비교한 값이다. 비슷한 첨부문서가 많아 순위가 바뀌기 쉬우므로 실제 질의보다 엄격하다. 그래도 계획의 INT8 기준(cos ≥ 0.99이고 top-10 ≥ 0.9)으로는 **세 모델 모두 탈락**이다.
- **FP16: 연산과 저장을 구분한다.** 이 CPU들에는 FP16 · BF16 연산 가속이 없다(F16C는 변환만 한다). 그래서 BF16 연산은 FP32보다 약 9배 느렸다. 반면 FP32로 계산한 벡터를 FP16으로 **저장**할 때의 손실은 위 표처럼 무시할 수 있다. 결론: **연산은 FP32, 저장은 FP16 후보**로 하고, 최종 결정은 E3 실제 질의로 한다.
- INT8 민감도(S100, `SENSITIVITY.json`, MatMul 범주를 빼고 양자화했을 때 cos 최소 / 속도 배율):
  - M3: 전부 양자화 0.9918 / 1.43, FFN 출력 제외 0.9933 / 1.25, FFN 제외 0.996 / 1.10.
  - M4: 0.889 / 1.27, 0.975 / 1.17, 0.985 / 1.0.
  - M5: 0.559 / 1.35, 0.946 / 1.28, 0.978 / 1.12.
  - 오차를 기준 안으로 줄이면 속도 이득이 거의 사라진다. reduce_range를 쓰지 않은 QInt8은 M4 0.38, M5 0.0–0.1로 무너졌다. VNNI가 없는 AVX2에서 u8s8 int16 포화가 일어나기 때문으로 보인다.

## 4. 노드별 하드웨어 제약
| 노드 | CPU · 명령어 | 메모리 | E1 관찰 [실측] | 운영 제약 |
|---|---|---|---|---|
| Parrot | i5-8250U 4C/8T, AVX2 · FMA, AVX-512 · VNNI 없음. torch matmul 211 GFLOPS(4스레드) | 15.5GB, **스왑 없음**, 평상시 가용 약 10.7GB | 86–90 °C 지속, 평균 2.0–2.3GHz. ORT FP32 peak RSS가 M4 9.6GB, M3 7.9GB. **M5 ORT FP32 배치 32는 OOM으로 종료**(`oom_kill` 1, rc -9). torch peak 3.1–4.6GB | torch FP32, 배치 ≤ 8, 4스레드. ORT를 쓴다면 배치 ≤ 8. 모델은 한 번에 하나만 올린다 |
| Darek | i7-4600U 2C/4T, AVX2 · FMA | 7.6GB | **측정 안 함**(venv 미설치, E2 승인 사항). 루트 여유 34GB(백업 노드) | 처리량은 Parrot의 약 0.30–0.45배로 **[추정]**: Parrot 2스레드(M4 498)와 코어 수 · 세대 비교. E2 warm-up에서 실측한다. torch만 쓴다(ORT FP32 메모리 초과 위험) |
| Marek | i5-3360M 2C/4T, **AVX만, AVX2 · FMA 없음**. torch matmul 47.7 GFLOPS(2스레드) | 7.7GB + 스왑 6.2GB | Parrot의 0.225(M4) · 0.229(M3)배. torch cpu capability DEFAULT(AVX) 경로가 정상 동작하고 벡터도 Parrot과 같다. peak RSS M4 2.7GB, M3 4.7GB. 75–82 °C, 2.6–3.1GHz로 안정적. **ONNX 변환은 OOM**(rc 137, M4 변환 + 양자화에 7GB 초과 필요). OOM 직후 1회 SIGILL(rc 132)이 있었고, 같은 코드가 이후 4,200초 정상 실행되어 재현되지 않았다. 원인은 확인하지 못했다(커널 로그 권한 없음, 로그는 shard-0002 `marek-exporttest/`). | torch FP32, 배치 ≤ 8, 2스레드. ONNX · 양자화 변환은 Parrot에서만 한다. ata3 이력이 있으므로 출력은 묶음마다 Parrot로 수집한다(단독 사본 금지) |
- 지원하지 않는 명령어 경로: 사용한 wheel은 모두 x86-64 기본 빌드이며, 실행 시 CPU를 감지해 경로를 고른다(torch ATen DEFAULT/AVX2, numpy baseline x86-64-v2, ORT MLAS). AVX2 전용 빌드나 OpenVINO는 쓰지 않았다. Marek의 결과 벡터가 Parrot과 같으므로(§3) 잘못된 경로는 없다.

## 5. 전체 코퍼스 예상 처리 시간 (V1, torch FP32)
| 모델 | Parrot 단독 [실측 기반] | Parrot + Marek **[추정]** | 3노드 **[추정]** | 비고 |
|---|---|---|---|---|
| M4 gte-multilingual-base | **19.2시간** | 15.7시간 | 11.4–12.5시간 | Marek 단독 85.2시간 [실측 기반] |
| M3 e5-large-instruct(512에서 자름) | **49.9시간** | 40.7시간 | 29.7–32.6시간 | Marek 단독 218.2시간 [실측 기반] |
| M1 BGE-M3 · M2 KURE-v1(XLM-R large, 8,192) | 약 52–55시간 **[추정]** | 약 42–45시간 | 약 31–36시간 | M3 처리율 × 자르지 않은 토큰 51.28M. 512 초과 구간 attention 증가는 M4의 하락 폭(-2%)을 적용했다. D2 뒤 실측한다 |
| M5 Qwen3-Embedding-0.6B | **109.4시간** | 89.3시간 | 65.1–71.5시간 | Marek M5는 측정하지 않았다(peak 4.6GB로 7.7GB에 들어감) |
| (참고) M3 ORT INT8rr | 36.8시간 | – | – | 품질 기준 탈락 |
- 노드 계수: Parrot 1.0, Marek 0.225 [실측], Darek 0.30–0.45 [추정]. 3노드 합 1.53–1.68배. 모델 로딩 · 전송 · 재시도 비용과 꼬리(마지막 묶음) 손실은 넣지 않은 이상값이다. E2에서 이 비용을 따로 잰다(§6).
- 결과 벡터 크기(V1 188,680 × 차원): FP32 0.58GB(768) / 0.77GB(1,024), FP16 0.29 / 0.39GB(E1_E4_PLAN §7과 같음).

## 6. E2 설계 보완 (실행은 별도 승인)
- 비교 구성(B5 승인 반영):
  - E2-A: Parrot 단독
  - E2-B: 노드별 독립 워커 + Parrot 임대(lease) 큐
  - E2-C: Ray(`runtime_env.py_executable` = 노드별 `kda-embed` python. 동작하지 않으면 제외)
  - 세 구성 모두 백엔드는 torch FP32, 스레드는 Parrot 4 · Darek 2 · Marek 2, 배치는 8 이하.
- 첫 대상: M4(가장 빠르다). 입력은 E3 부분 코퍼스 1만 개(약 2.72M 토큰), Parrot 단독 약 61분 **[추정]**. 이 벡터를 E3에 그대로 다시 쓴다.
- **처리량 기반 동적 분배**
  - 사전값: E1 노드 계수(Parrot 1.0, Marek 0.225, Darek 첫 묶음에서 실측).
  - 처리 중에는 묶음마다 토큰/초를 지수이동평균(EWMA)으로 갱신한다.
  - 묶음(lease) 크기는 "노드 처리율 × 목표 5–10분"으로 정한다(예: M4 Parrot 약 1,000–1,600입력, Marek 약 200–350입력). 큐는 길이 구간을 섞어 묶는다.
  - 꼬리 제어: 남은 작업에서 그 노드의 예상 완료 시각이 Parrot의 예상 완료 시각보다 늦으면, 느린 노드에는 더 작은 묶음을 주거나 주지 않는다. 마지막 묶음은 Parrot이 투기 재실행(speculative)할 수 있고, 먼저 끝난 결과 하나만 남긴다.
- **비용 분리 측정**(구성마다 기록)

  | 항목 | 정의 | E1 근거 · 예상 |
  |---|---|---|
  | 모델 로딩 | 프로세스 시작 → 첫 벡터 | cold 6–10초(M4 Marek 6.6초, Parrot 8.4초) |
  | 초기 전송 | 모델 사본을 노드로 복사 + 해시 대조, 입력 묶음 전송 | LAN 실측 약 1.5MB/s(D1 복사 2.97GB에 1,876초). M4 0.61GB ≈ 7분, XLM-R large 1.1–2.3GB ≈ 12–25분. 모델 사본이 이미 있으면 해시 대조만 한다 |
  | 정상 상태 처리량 | 로딩 · 꼬리를 뺀 구간의 노드별 · 합계 토큰/초, 효율 = 합계 ÷ 노드 계수 합 | 3노드 1.53–1.68배 **[추정]** |
  | 전체 시간 | 큐 생성 → 마지막 묶음 수집 · 검증 | 실측 |
  | 장애 복구 · 체크포인트 | 묶음마다 `vectors.npy` + `ids.txt` + `MANIFEST.sha256`을 원자적으로 쓰는 비용. 장애 시 = 임대 만료 감지 시간 + 잃은 묶음 재계산 + 모델 재로딩 | 시험: 실행 중 Marek 워커를 강제로 멈춤 → 감지 · 재배정 · 재개 시간과 중복 결과 처리 확인 |
  | 결과 수집 | 노드 staging → Parrot pull + 해시 대조 | 1만 × 768 × 4B ≈ 31MB, 약 20초 |
- 메모리: 워커 1개 peak는 torch 3.1–4.7GB **[실측]**이다. Darek · Marek(7.6–7.7GB)에서는 배치 ≤ 8, 모델 1개, ORT FP32는 쓰지 않는다. kda run_queue의 `min_mem_avail_mb` 검사를 워커에도 적용한다.
- 수치 기준(계획 §4 유지): 같은 백엔드 노드 간 cos ≥ 0.99999. E1 실측은 0.99999999998이므로 넉넉하다.
- 운영: 진행률과 실패 상태는 kda job으로 남기고(`e2-bench`, 진행 단위 = 묶음, stage = 노드 · 구성), PPR 알림은 기존 규칙을 따르며, 결과는 rsm에 저장한다. Darek 설치(L2, 약 1.3GB)와 E2 실행은 이 보고 뒤 승인받는다.

## 7. BGE-M3(M1) ONNX 사양 (**다운로드하지 않음**, 메타데이터만 확인)
HF API 메타데이터(파일 목록 · LFS sha256 · 파일별 마지막 commit · 토론 기록)와 작은 설정 파일 4개(`1_Pooling/config.json`, `modules.json`, `config.json`, `onnx/config.json`)만 읽었다. 가중치와 그래프는 받지 않았다.

- 고정 revision `5617a9f61b028005a4858fdac845db406aefb181`(main). `pytorch_model.bin`(pickle, sha256 `b5e0ce3470abf5ef…`)은 2024-01-28 commit `29fbe26b`에서 올린 뒤 바뀌지 않았다.
- 출처 후보

  | 안 | 파일 | 크기 · sha256 | 원본 revision과의 관계 | 문제 |
  |---|---|---|---|---|
  | **(S) 권장** safetensors 변환본 | `refs/pr/130`(commit `9a0624b8`) `model.safetensors` | 2,271,064,456B · `993b2248881724788dcab8c644a91dfd63584b6e5604ff2037cb5541e1e38e7e` | 이 PR의 부모 commit이 고정 revision `5617a9f6`이다. HF SFconvertbot이 독립적으로 만든 PR 5개(#46 2024-04, #71, #103, #118, #130 2025-08)의 sha256이 **모두 같다**. 바뀌지 않은 pickle을 결정적으로 변환한 결과다 | 유지보수자가 병합하지 않은 PR(open)이다 |
  | (O) 저장소 ONNX | `onnx/model.onnx`(그래프) + `onnx/model.onnx_data` + `onnx/Constant_7_attr__value` | 724,923B `f8425123…` + 2,266,820,608B `1eebfb28…` + 65,552B | PR #44(2024-04-13, ONNX export bot으로 외부 사용자가 만들고 유지보수자가 병합). 가중치가 마지막으로 바뀐 뒤 만들어졌다 | 유지보수자가 토론 #50에서 이 ONNX가 `last_hidden_state`를 내지 않아 표준 feature-extraction으로 쓸 수 없다고 했다. 출력 이름 · pooling 포함 여부는 그래프를 봐야 안다. `onnx/tokenizer.json`(17,082,821B)이 루트 `tokenizer.json`(17,098,108B, H4 고정본)과 다르다 |
- **권장 방식: (S)를 원본으로 삼고, ONNX는 직접 만든다.**
  - M3와 같은 도구(`build_torch` → `export_onnx.py`)를 쓰므로 pooling과 정규화가 그래프 안에 들어가고, 이미 검증된 절차(M3 ORT FP32 vs torch cos 1.0)를 그대로 쓸 수 있다.
  - 받는 양은 2.27GB로 (O)와 같다. D2 합계 4.54GB(M1 2.27 + M2 2.27)도 계획과 같다.
  - 병합된 파일만 허용한다면 (O)를 쓰되, 725KB 그래프 파일을 먼저 받아 입출력을 검사하는 단계를 둔다(이것도 다운로드이므로 승인 사항).
- pooling · 정규화 **[확인]**
  - `1_Pooling/config.json`: `pooling_mode_cls_token: true`(나머지 false), 차원 1,024. `modules.json`: Transformer → Pooling → Normalize이므로 **CLS + L2 정규화**다.
  - `config.json`: `XLMRobertaModel`, 24층, `max_position_embeddings` 8,194 → max_len 8,192(H4 규칙).
  - dense 벡터만 쓴다(sparse · ColBERT 제외, `colbert_linear.pt` · `sparse_linear.pt`는 받지 않음). 질의 instruction은 없다(BGE-M3 권장).
- 변환 과정
  1. `fetch_tokenizers.py --manifest MANIFEST-d2.json`으로 받고 고정 sha256과 대조한다(불일치 시 사용 안 함).
  2. safetensors 헤더를 검사한다: 텐서 수 · 이름 · 형태 · dtype(F32)이 XLMRobertaModel 24층과 일치하는지 본다.
  3. `build_torch`(`trust_remote_code=False`, `use_safetensors=True`)로 불러온다. missing · unexpected · mismatched key는 0이어야 한다.
  4. `export_onnx.py`로 FP32 ONNX를 만든다(opset 17, 동적 축, external data, Parrot에서만).
  5. INT8은 만들지 않는다(XLM-R large 계열 M3가 top-10 기준에서 탈락).
- 수치 동등성 검증
  - (a) 변환 동등성: torch(safetensors) vs ORT(자체 ONNX), 3가지 형태 + S300에서 cos ≥ 0.9999. E1 기준으로는 1.0이 기대된다.
  - (b) 원본 대응
    - (i) 출처 사슬: PR 부모 commit = 고정 revision, pickle sha256 불변, 독립 변환 5개의 해시가 같다.
    - (ii) README에 게시된 dense 유사도 예시(소수 4자리)를 같은 문장으로 재현한다.
    - (iii) 선택 사항: (O) `model.onnx_data`의 initializer와 safetensors 텐서를 이름을 맞춰 **비트 단위로 비교**한다. 기대값은 최대 절대오차 0이다. 이 비교에는 2.27GB를 추가로 받아야 하므로 별도 승인이 필요하다.
  - (c) 토크나이저: H4에서 고정한 루트 `tokenizer.json`을 쓴다. 입력 ID는 H4 토큰 수와 대조한다.
  - pickle은 어떤 방식(`weights_only=True` 포함)으로도 읽지 않는다.

## 8. E3 설계 보완 (실제 평가는 별도 승인)
- **정답 근거가 부분 코퍼스 안에 있음을 보장한다.** 부분 코퍼스는 qrels(등급 ≥ 1의 모든 텍스트)를 먼저 넣고, 그다음 음성 문서를 채운다. 생성 스크립트는 "모든 qrel docid ∈ corpus"를 검사하고, 하나라도 빠지면 실패한다. 근거 텍스트의 V0 · V2 대응 입력도 함께 넣는다.
- **무작위 음성과 어려운 음성을 분리한다.** 코퍼스 각 문서에 포함 사유를 기록한다(`qrel`, `hard:<유형>`, `random`). 평가 대상 시스템에는 노출하지 않고 분석에만 쓴다. 무작위 음성은 문서 유형 비율대로 층화한다.
- **어려운 음성 유형**
  1. 비슷한 제품명: 같은 브랜드의 다른 함량 · 제형, 한글 자모 · 편집 거리가 가까운 제품명
  2. 같은 성분의 다른 제품: text-level 등급 1 / product-level 0으로 구분
  3. 비슷한 경고문: 같은 `heading_norm`(경고, 금기, 이상반응)이지만 성분이 다른 텍스트
  4. 적용 조건이 충돌하는 텍스트: 같은 성분이지만 대상(소아 · 고령자 · 임부), 경로(경구 · 주사), 용량 조건이 다르거나 DUR 연령 · 임부 금기와 반대되는 텍스트
  5. BM25 상위 50 중 정답이 아닌 것
- **Gold와 자동 생성(silver)을 분리한다.**
  - 파일을 나눈다(`queries_gold.jsonl` / `queries_silver.jsonl`, qrels도 따로).
  - 지표도 따로 보고하고, 대표 수치는 gold로 한다.
  - Gold 150개는 Claude가 초안을 쓰고 사용자가 검토 · 확정한다(B4 승인). 검토 상태(`draft` · `reviewed` · `rejected`)와 검토자 · 날짜를 기록한다.
- **dev/test 분할은 제품 · 성분 단위로 한다.** 제품–성분 그래프의 연결 요소 단위로 나누므로, 같은 제품이나 같은 성분 그룹이 양쪽에 걸치지 않는다. test 파일은 sha256을 기록하고 잠근다.
- **text-level과 product-level 지표를 둘 다 낸다**(계획 §5.3). 모호성 비율(ambiguity rate)도 함께 낸다.
- **TREC 형식과 출처 정보**
  - `queries.jsonl`: qid, text, lang, type, source(gold · silver · 템플릿 id), target item_seq · 성분, split
  - `qrels.trec`: `qid 0 docid grade`
  - `corpus.jsonl`: docid → input_id, text_id, chunk_ids, item_seqs, 포함 사유
  - `PROVENANCE.json`: N-5 chunk set, H4 · E1 run id, 입력 규칙 버전, 코드 commit, 각 파일 sha256
- **이후 Adaptive/Agentic IR 재사용**
  - 질의마다 답에 충분한 최소 근거 집합(evidence sufficiency set)을 표시하고, 다중 근거 여부를 기록한다. 예를 들어 병용금기는 두 제품의 텍스트가 필요하다.
  - **답할 수 없는 질의**(코퍼스에 근거 없음, 약 10%)를 넣어 abstention을 평가한다.
  - 등급 qrels와 충분성 집합으로 "k단계에서 충분한 근거를 찾았는가"를 계산해, 검색 중단(retrieval stopping)을 평가한다.
  - 검색기 인터페이스는 `search(query, k, filters)` 하나로 유지한다(계획 §5.4).
- **규모 · 비용** **[추정]**: 1만 입력(입력당 평균 토큰 M3 262, M4 272, M5 356) 기준 Parrot torch FP32로 M4 약 1.0시간, M1 · M2 · M3 각 약 2.6–2.8시간, M5 약 5.8시간. 5모델 합계 약 15시간, 3노드 약 9–10시간.
- **재청킹(B6)**: E1에서 M3의 512 truncation은 V1 입력의 16.2%(30,647개)에 걸리고, 잘린 토큰은 약 1.77M(3.5%)이다. 재청킹 여부는 이 값과 E3 초기 결과(truncation vs 창 나누기)를 보고 결정한다(B6 보류 유지).

## 9. 계획과 달라진 점 · 실패 기록
1. sentence-transformers · optimum · OpenVINO는 설치하지 않았다(§1). ONNX는 `torch.onnx`(TorchScript exporter)로 직접 만들었다.
2. ONNX 변환은 Parrot에서만 했다(Marek OOM). Marek은 torch만 측정했다.
3. INT8 측정 범위를 줄였다. S100 cosine 기준을 통과한 M3만 전체를 측정했고(배치 · 스레드 · S2000 · 10분), M4 · M5는 S300 배치 16 한 번만 측정했다.
4. **P-M5-ort32 실패**(04:13:13, rc -9, `oom_kill` 1): 배치 8 · 16은 끝났고(156.5 · 147.5 토큰/초), 배치 32에서 커널 OOM으로 종료됐다. 배치 32는 다시 시도하지 않았다. 남은 측정(배치 8 · th-ref · th-8, 배치 8)은 `P-M5-ort32r`로 다시 실행했다(kda job `…-retry`, 1,214초, 정상). 실패 그룹의 로그와 벡터는 shard에 증거로 남겼다.
5. Marek 큐 1차 시도는 heartbeat가 없어 중단했다. `aborted-attempt-1/`로 보존하고 다시 시작했다.
6. Marek에서 OOM 직후 SIGILL이 1회 있었다(§4, 재현 안 됨).
7. 스윕의 "최적 배치" 선택에 편향이 있다: 배치 1은 S100, 나머지는 S300이다. 차이가 1–2%라 결론에는 영향이 없다.
8. 분석 코드 수정(e1-v1 유지): 실패 그룹의 재실행 그룹(`<gid>r`)을 비교에 대신 쓰고, ORT FP32 vs torch 비교에 배치 8을 추가했다.

## 10. 권장 다음 단계 (승인 요청)
| # | 항목 | 권장 | 비용 |
|---|---|---|---|
| C1 | 백엔드 결정: torch FP32로 연산하고, FP16 저장은 E3에서 확정한다. ORT INT8은 기본에서 제외한다 | 확정 | – |
| C2 | Darek `kda-embed` venv 설치(L2, Parrot · Marek과 같은 hash-pinned 요구사항) | 승인 요청 | 다운로드 약 0.3GB, 설치 1.3GB(Darek 여유 34GB) |
| C3 | E2 실행: M4 torch FP32, 1만 입력, E2-A · B · C, Marek 워커 강제 중단 시험 포함 | 승인 요청 | 구성당 약 0.6–1시간, 전체 약 3–4시간 **[추정]** |
| C4 | D2 다운로드: BGE-M3는 (S) safetensors(refs/pr/130), KURE-v1은 `model.safetensors` | 승인 요청 | 4.54GB(Marek model-cache → Parrot 사본) |
| C5 | (선택) BGE-M3 (O) ONNX와 비트 단위 비교(§7 b-iii) | 선택 | +2.27GB |
| C6 | E3: 부분 코퍼스 1만, 질의 600(gold 150, Claude 초안 → 사용자 검토), §8 설계 | 승인 요청(먼저 질의 · 정답 초안을 검토받는다) | 임베딩 약 15시간(Parrot) / 9–10시간(3노드) |
| C7 | M5(Qwen3)는 E3에서 품질이 분명히 앞설 때만 E4 후보로 남긴다(전체 코퍼스 65–110시간) | 권장 | – |
| C8 | 임시 파일 · 캐시 정리(아래 목록) | 승인 요청 | – |
- 전체 코퍼스 임베딩(E4), 영구 인덱스, RAG는 E2 · E3 결과 뒤 다시 승인을 받는다.

### 정리 후보 (삭제하지 않음. 승인 뒤 전체 manifest 대조를 거쳐 정리)
| 노드 | 경로 | 크기 | 내용 | 보존본 |
|---|---|---|---|---|
| Parrot | `~/.cache/research-staging/k-drug-atlas-20261128-e1-bench-01/.work` | 77MB | 작업 디렉터리(shard로 확정됨, tmp/ torch inductor 캐시 포함) | rsm shard-0001 · 0002 + Darek |
| Parrot | `~/.cache/kda-models/derived/{M3,M4,M5}` | 15GB | ONNX FP32 · INT8 변환본(다시 만들 수 있음, 해시는 EXPORT.json) | 없음(재생성). E2 · E3에서 ORT를 쓰지 않으면 전부 삭제 가능 |
| Parrot | `~/.cache/kda-models/hub` | 2.8GB | D1 가중치 사본(E2 · E3에서 필요하므로 **유지 권장**) | Marek model-cache |
| Marek | `~/research-scratch/temporary/e1-exporttest` | 5.6GB | 변환 시험(M4 ONNX 포함, OOM 로그) | 로그는 shard-0002 `marek-exporttest/` |
| Marek | `~/research-scratch/temporary/e1-smoke`, `e1-fetch.json`, `e1-fetch.err` | 32KB | smoke 결과, 다운로드 기록 | fetch 기록은 shard-0002 `evidence/marek/` |
| Marek | `~/research-scratch/temporary/k-drug-atlas-20261128-e1-bench-01-marek` | 7.3MB | Marek 작업 디렉터리 | Parrot pull(33파일, 해시 일치) → shard |
- 디스크(측정 2026-11-29 04:5x): Parrot 여유 100GB, Marek 85GB, Darek 34GB. 세 노드 모두 20GB 기준을 넘는다.

## 11. 운영 · 보안 메모
- GitHub 인증은 현재 상태를 유지했다. 토큰을 변경 · 폐기 · 출력하지 않았다. Mac Keychain 전환과 Parrot 기존 PAT 정리는 추후 별도로 진행한다.
- 저우선 읽기 전용 점검 항목: H4 `.work` 삭제 크기와 Parrot 실제 여유 공간 증가량의 차이(btrfs). 예상 원인은 btrfs 메타데이터 · 지연 해제 또는 다른 subvolume과 extent를 공유한 경우다. `btrfs filesystem usage`는 sudo가 필요하므로, 점검할 때 사용자에게 명령을 안내한다. 이번에는 점검하지 않았다.
- 장시간 작업은 kda job(`e1-bench`, `e1-bench-node`)으로 진행률 · heartbeat · 실패를 기록했다. 실패(P-M5-ort32)는 queue 로그, `error.json`, kda job 상태에 모두 남았다.

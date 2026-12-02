# N-5 Ray 벤치마크 결과 (2026-11-28, H5 승인 후 실행)

- 계획: `N-5_PLAN.md` §5. 코드: `tools/n5/bench_n5.py`, 작업 함수 `tools/n5/n5_core.py`(`process_permit_part`: 추출 + 기본 청킹 `struct-article-v1`)
- 입력: N-1 `n1-normalize-03` permit_detail part 8개(shard-0016의 part 5·16·27·38·49·60·71·82, 124MB gz, 문서 13,410, 문단 375,746, 청크 83,531)
- Ray 2.59.0 기존 클러스터(Parrot 4 · Darek 2 · Marek 2 CPU, object store 4GiB). temp-dir · spill · 시작 스크립트 · 클러스터 설정은 바꾸지 않았고, 설치도 하지 않았다(`runtime_env py_modules`로 n5_core만 전달)
- 결과는 임시 파일이라 rsm에 넣지 않았다: Parrot `~/.cache/kda-bench/n5-20261128/`, Marek `~/research-scratch/temporary/n5-bench-20261128/`(B4b용 사본)

## 1. 결과
| # | 구성 | 소요(작업 구간) | 작업 CPU 합 | 출력 | 노드 간 전송 |
|---|---|---:|---:|---|---|
| B1 | Parrot 단일 프로세스 | **9.7초** | 9.7초 | 기준 | 없음 |
| B2 | Parrot `multiprocessing` 4개 | **5.2초** | 13.0초 | 동일 | 없음 |
| B3 | Ray, Parrot만(4 CPU) | 8.5초(작업 6.6 + 결과 회수 1.7 + init 0.15) | 13.4초 | 동일 | 없음 |
| B4a | Ray 3노드, 입력을 object store로 전송 | **79초** | 16.3초 | 동일 | Parrot 수신 185MB · 송신 52MB |
| B4b | Ray 3노드, 노드별 로컬 사본(Darek 백업, Marek 사전 복사) | **242초**(+ Marek 사전 복사 40초) | 17.5초 | 동일 | Parrot 수신 467MB(Marek 352MB · Darek 124MB) |
- 출력 동일: 8개 part의 결과 digest가 다섯 구성 모두 B1과 같다.
- spill 0. object store 사용 최고 643MiB(16%).
- 작업 하나의 계산은 원격 노드에서도 1–4초다(Darek 2.5–3.4초, Marek 0.7–2.8초). 느린 이유는 **결과 전송**이다.
  - 추출 결과(문단 원문 · 정제 텍스트 · 청크)는 입력 gz보다 몇 배 크다(part당 수십 MB).
  - 실측 전송 속도는 Marek→Parrot 약 1.5MB/s, Darek→Parrot 약 6MB/s다.
- B4b가 B4a보다 느린 것은 원격 노드에 작업이 더 많이 배정되어 돌려받을 결과가 많았기 때문이다(B4a는 SPREAD로 Parrot 4 · Darek 2 · Marek 2, B4b는 Parrot 4 · 원격 4 고정).
- 시간 측정 기준: Ray 구성은 `ray.init`, 입력 `put`, 제출부터 마지막 완료까지(`ray.wait`가 결과를 Parrot로 가져오는 시간 포함), `ray.get`을 더했다. `ray memory` 통계 조회 시간(약 1.6초)은 뺐다.

## 2. 판단
- 기준(계획 §5): Ray를 N-5에 쓰려면 B4 ≤ B2 × 0.7 = 3.6초, 출력 동일, spill 0이어야 한다.
- 결과: B4a 79초, B4b 242초라 **기준을 충족하지 못했다.** Parrot 안에서도 Ray(B3 8.5초)가 multiprocessing(B2 5.2초)보다 느렸다.
- 결정: **N-5는 Parrot에서 `multiprocessing` 4개로 실행한다.** 전체 86 part 기준 추출 + 청킹 예상은 단일 약 90초, 4개 병렬 약 50초다.
- Ray 작업 인터페이스(`work(src) → 결과 + 측정값`, `py_modules` 전달, 노드 고정 · SPREAD)는 그대로 두고 **임베딩 단계에서 다시 평가**한다. 임베딩은 계산이 크고 결과(벡터)가 입력 텍스트보다 작아서, 이번처럼 전송이 시간을 좌우하지 않을 것으로 본다. 임베딩은 별도 승인 대상이다.
- 이번 결과는 지금의 노드 간 전송 속도(1.5–6MB/s)에 묶여 있다. 네트워크가 바뀌면 다시 측정한다.

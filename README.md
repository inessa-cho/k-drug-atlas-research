# K-Drug Atlas: research edition

Retrieval research on Korean public drug data: auditing and normalizing government datasets, benchmarking embedding backends on CPU-only hardware, and building a cost-controlled LLM-judge pipeline for relevance labels.

This repository is the public research edition of a private working repository. It contains the research code, tests and reports. Raw and derived data, operations tooling and infrastructure details are not included.

> Research tooling only. This is not a clinical system or medical advice, and the relevance labels are drafts pending human review.

## What is here

| Area | Path | What it does |
|---|---|---|
| Data profiling | `tools/p0c`, `tools/p1`, `tools/collect` | API probes, resumable collection, and schema/field profiling of 22 datasets (2,454 files, 1,253,151 records), with every file re-verified by SHA-256 before parsing |
| Normalization | `tools/n1`–`tools/n5` | Product and ingredient normalization, entity resolution, DUR (drug utilization review) rule tables, a product graph, and text extraction and chunking; each stage has a build, a verifier and tests |
| Tokenizers | `tools/h4` | Token-count profiling of candidate tokenizers on the corpus, offline (a `sys.audit` hook refuses network access) |
| E1 embedding benchmark | `tools/e1` | Throughput, memory and numerical-consistency benchmark of embedding models across backends (PyTorch, ONNX Runtime FP32/INT8), batch sizes, thread counts and nodes |
| E2 distributed embedding | `tools/e2` | Ray-based embedding coordinator, scheduler and workers for a small heterogeneous cluster |
| E3 evaluation | `tools/e3` | Query set and gold drafts, relevance tiers, a deterministic validator, an LLM-judge pipeline (`tools/e3/judge`), and a token-protected local review UI |
| Reports | `docs/data-audit/` | Plans and results for every stage, in Korean |
| Data licensing | `metadata/source_licenses.json` | Per-source license, verified on the public data portal |

About 14,000 lines of Python; 10 test modules.

## Selected results

All numbers come from the reports in `docs/data-audit/`, measured on consumer CPUs with no GPU.

**E3 LLM-judge, main run** ([report](docs/data-audit/2026-11-30/E3_C1_MAIN_JUDGING_REPORT.md))

- 1,060 query–document pairs judged by two primary judges from different model families, with a third model adjudicating disagreements.
- Agreement between the primary judges: Cohen's κ 0.914 (binary); 90.8% exact grade agreement. 64 pairs went to adjudication.
- Evidence-quote check: a judge's quoted evidence must appear verbatim in the document. Failure rates were 0.23–0.71% for the primary judges.
- Cost: $6.94 for the main run against a $9.16 plan; $13.63 for all of E3 against a fixed hard cap. Pass criteria and the cap were set before the pilot ran ([criteria](docs/data-audit/2026-11-29/E3_V1_PILOT_CRITERIA.md)).

**E1 embedding backends** ([report](docs/data-audit/2026-11-28/E1_REPORT.md))

- Changing batch size, thread count, backend (PyTorch ↔ ONNX Runtime FP32) or node (AVX-only ↔ AVX2) left vectors equal to cosine ≥ 0.99999999996.
- ONNX Runtime FP32 was 8–15% slower than PyTorch and used 2–3× the memory. Dynamic INT8 quantization failed the retrieval-quality gate (top-10 overlap) for all three models, so PyTorch FP32 was chosen.
- Full-corpus runtimes (188,680 inputs) were projected per model from sustained throughput measured under thermal load.

**N5: Ray vs. local processes** ([report](docs/data-audit/2026-11-28/N5_RAY_BENCHMARK.md))

- Text extraction and chunking took 5.2 s with four local processes and 79 s on a three-node Ray cluster, with identical output digests. Results were larger than inputs and the links ran at 1.5–6 MB/s, so transfers dominated.
- The stage runs with local multiprocessing. Ray will be re-evaluated for embedding, where outputs are smaller than inputs.

## Engineering practices

- **Measured, not assumed.** Every stage has a plan with pass criteria fixed before running, and a report that separates measured values from estimates.
- **Reproducible runs.** Run IDs, frozen configurations, SHA-256 manifests for inputs and outputs, and verifiers that rebuild and compare results.
- **Cost guards for paid APIs.** A preflight check refuses submission when the projected cost would exceed the approved cap or the preflight is stale. Keys are read from protected files and redacted from logs (tested).
- **Small hardware.** Everything runs on CPU-only consumer machines. Memory limits, thermal throttling and slow links are measured and recorded.

## Running the code

Python 3. Most tools use only the standard library. Embedding stages need the pinned packages in `tools/e1/requirements-kda-embed.txt`. Unit tests use small synthetic fixtures:

```sh
cd tools/e3/judge && python3 -m unittest test_judge
```

The pipelines expect the raw datasets, which are not distributed here. Collect them yourself from the public data portal ([data.go.kr](https://www.data.go.kr)) under each source's terms. Scripts that reach other machines read host names from environment variables (`KDA_HOST_PARROT`, `KDA_HOST_DAREK`, `KDA_HOST_MAREK`, `KDA_SSH_PARROT`, `KDA_SSH_MAREK`).

## Data and licensing

- Source data comes from the Ministry of Food and Drug Safety (MFDS) and the Health Insurance Review and Assessment Service (HIRA) through the Korean public data portal. Licenses and verification dates are recorded per source in `metadata/source_licenses.json`. Sources under KOGL Type 3 (no derivatives) are excluded from processing.
- No raw or derived drug data is included. `tools/e3/gold_drafts_v1.tsv` contains questions written for this project and evidence IDs only.
- Code and documentation: [MIT](LICENSE).

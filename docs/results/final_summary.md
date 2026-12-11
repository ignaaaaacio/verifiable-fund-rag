# Final results

Aggregate counts only. Official rows are tag `v1.0-eval` (2026-12-09, gpt-6-luna). Post-hoc rows were measured after that tag and do not replace it.

## Official objectives

| Objective | Target | Official (v1.0-eval) |
|---|---|---|
| Router accuracy | ≥ 90% | 99/104 (95.2%) |
| Recall@5, text/mixed | ≥ 80% | 29/35 (82.9%) |
| Exact numbers, 39 test questions | ≥ 95% | 38/39 (97.4%) |
| Exact numbers, FundQA-Auto | ≥ 95% | 368/430 (85.6%); post-hoc v1.1.2: 421/430 (97.9%) |
| Fabricated citations | 0 | 0 |
| Unanswerable declined | ≥ 90% | 19/20 (95.0%) |
| Answerable wrongly declined | ≤ 10% | 6/84 (7.1%) |
| Claims supported, manual audit | ≥ 90% | 48/50 (96.0%) |
| False premises corrected | ≥ 8/10 | 4/10 |
| Errors at 20 users | < 1% | 0/200 and 1/200 |
| Under 10 s at 20 users | ≥ 95% | 93.0% and 88.5% |

On the same official test run, the scorer also reported text hit@5 of 30/38 (78.9%) and numeric accuracy of 42/46 (91.3%). G1 dropped 0 claims. G2 dropped 7 claims. Fabricated citations: 0. Latency median 4398 ms, p95 6372 ms.

## Baselines

Same 104-question file, same model, one run each.

| Measure | Full | LLM-only | Naive RAG |
| --- | --- | --- | --- |
| Numbers | 42/46 (91.3%) | 9/46 (19.6%) | 2/46 (4.3%) |
| Wrong declines | 6/84 (7.1%) | 30/84 (35.7%) | 63/84 (75.0%) |
| Unanswerable declined | 19/20 (95.0%) | 15/20 (75.0%) | 20/20 (100.0%) |
| False premises corrected | 4/10 (40.0%) | 0/10 (0.0%) | 0/10 (0.0%) |
| Fabricated citations | 0 | n/a | 0 |
| Median latency | 4398 ms | 1458 ms | 1998 ms |
| p95 latency | 6372 ms | 2428 ms | 2925 ms |

## FundQA-Auto

430 number questions. Exact-number rate after each G2 fix:

| Version | Date | Exact numbers | G2 claims dropped |
| --- | --- | --- | --- |
| v1.0-eval | 2026-12-09 | 368/430 (85.6%) | 111 |
| v1.1.1, post-hoc | 2026-12-10 | 373/430 (86.7%) | 52 |
| v1.1.2, post-hoc | 2026-12-10 | 421/430 (97.9%) | 4 |

Router accuracy was 430/430 on all three. Fabricated citations were 0 on all three. Wrong declines were 57/430 (13.3%) on the first two runs and 9/430 (2.1%) at v1.1.2.

## Load tests

Both runs used `https://fundrag-api.onrender.com`, 20 users, 10 questions each, think time 1–3 seconds, on 2026-12-09. Questions came from the development file.

| | First run | Second run |
| --- | --- | --- |
| Requests | 200 | 200 |
| Errors | 0/200 (0.0%) | 1/200 (0.5%) |
| Under 10 s | 186/200 (93.0%) | 177/200 (88.5%) |
| p50 | 5637 ms | 5892 ms |
| p95 | 10321 ms | 13942 ms |
| p99 | 12047 ms | 24567 ms |
| Max | 14593 ms | 26244 ms |
| Throughput | 2.31 requests/s over 86.7 s | 2.02 requests/s over 98.9 s |

First run by route: number 114 (p50 4822 ms), text 53 (p50 6184 ms), mixed 33 (p50 7598 ms).

Second run by route: number 114 (p50 5021 ms), text 54 (p50 6557 ms), mixed 32 (p50 7794 ms).

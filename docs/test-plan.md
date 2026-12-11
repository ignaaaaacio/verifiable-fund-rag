# Test plan

Each success criterion from Objectives 1–5 maps to a test below. Official figures are the single run at tag `v1.0-eval` on 2026-12-09 (model gpt-6-luna), unless the row says post-hoc. The locked files are private; the commands below are how those runs were produced. Checksums in the repo are `eval/fundqa_test.sha256` and `eval/fundqa_auto.sha256`.

The proposal drafted 105 test questions, including 21 unanswerable. After expert review the locked file has 104 questions (2 corrected, 1 removed), and the official unanswerable count is 20.

## Objectives

| Objective | Criterion | Test | How to run | Latest result |
| --- | --- | --- | --- | --- |
| 1. Retrieval and routing | Router accuracy ≥ 90% | `eval/run_dev.py` on the locked test file | `backend/.venv/bin/python eval/run_dev.py --system full --questions data/fundqa_test.csv --final --checksum eval/fundqa_test.sha256` | 99/104 (95.2%) |
| 1. Retrieval and routing | Recall@5 on text and mixed questions ≥ 80% | Same official run | Same command | 29/35 (82.9%). The scorer's text hit@5 line on that run is 30/38 |
| 1. Retrieval and routing | Hybrid search beats keyword-only and embedding-only | `backend/tests/test_search.py` checks reciprocal rank fusion | `cd backend && pytest -q tests/test_search.py` | Fusion order is unit-tested. A keyword-only versus embedding-only Recall@5 on the locked file was not reported |
| 2. Numerical correctness | Exact numbers on 39 test questions ≥ 95% | Official full run | Same `--final` command as Objective 1 | 38/39 (97.4%). Numeric accuracy on the 46 scored rows of that run is 42/46 (91.3%) |
| 2. Numerical correctness | Exact numbers on FundQA-Auto ≥ 95% | `eval/run_dev.py --final` on the private auto file | `backend/.venv/bin/python eval/run_dev.py --system full --questions data/fundqa_auto.csv --final --checksum eval/fundqa_auto.sha256` | Official 368/430 (85.6%). Post-hoc: 373/430 (86.7%) at v1.1.1, then 421/430 (97.9%) at v1.1.2 |
| 2. Numerical correctness | Expense examples within $1 on ≥ 95% of share classes | `scripts/check_examples.py` | `python3 scripts/check_examples.py` | 196/213 (92.0%). Below the target. See [ADR 0003](decisions/0003-cost-example-convention.md) |
| 2. Numerical correctness | Full system above both baselines | `eval/run_dev.py` for `llm_only` and `naive_rag`, then `eval/compare_runs.py` | `eval/run_final.sh data/fundqa_test.csv eval/fundqa_test.sha256` | Numbers 91.3% / 19.6% / 4.3%. Wrong declines 7.1% / 35.7% / 75.0% |
| 3. Citation integrity and abstention | Fabricated citations = 0 | Official run, plus `backend/tests/test_security.py` (C3) and `backend/tests/test_ask.py` | Official command above; `cd backend && pytest -q tests/test_security.py tests/test_ask.py` | 0 fabricated citations on the official run |
| 3. Citation integrity and abstention | Manual audit, ≥ 90% of claims supported | `eval/sample_audit.py` draws 50 answered claims; support is marked by hand | `python3 eval/sample_audit.py --final-csv reports/final_full.csv --n 50 --seed 2026` | 48/50 (96.0%) |
| 3. Citation integrity and abstention | Unanswerable declined ≥ 90% | Official run | Same `--final` full command | 19/20 (95.0%) |
| 3. Citation integrity and abstention | Answerable wrongly declined ≤ 10% | Official run | Same command | 6/84 (7.1%) |
| 3. Citation integrity and abstention | False premises corrected ≥ 8/10 | Official run. Premise behavior is also in `backend/tests/test_ask.py` | Same command | 4/10. Below the target |
| 4. Expert quality and usability | ≥ 80% of full-system answers rated accurate and cited; 5 of 5 tasks | `eval/blind_review.py` builds the packet from the full and naive-RAG final CSVs | `python3 eval/blind_review.py reports/final_full.csv reports/final_naive_rag.csv` | Pending. The domain expert signed off on the question file before it was locked. The blind rating and the five acceptance tasks are not done |
| 5. Performance and resilience | Errors < 1% at 20 users | `scripts/load_test.py` | `python3 scripts/load_test.py --api https://fundrag-api.onrender.com --users 20 --per-user 10 --think 1-3` | Two runs on 2026-12-09: 0/200 and 1/200 |
| 5. Performance and resilience | ≥ 95% of answers under 10 s at 20 users | Same load test | Same command | 93.0% (186/200) and 88.5% (177/200). Below the target |
| 5. Performance and resilience | Number answers still served when the model is down; no unchecked text | `scripts/fallback_check.py` and `backend/tests/test_ask.py` | `python3 scripts/fallback_check.py` | 8/8 pass on 2026-12-09. Text rows returned insufficient evidence |
| 5. Performance and resilience | A down database returns 503 and hides the internal error | `backend/tests/test_errors.py` | `cd backend && pytest -q tests/test_errors.py` | Covered by the backend suite below |

Development repeats, which do not touch the locked files:

```bash
backend/.venv/bin/python eval/run_dev.py
backend/.venv/bin/python eval/run_dev.py --system llm_only
backend/.venv/bin/python eval/run_dev.py --system naive_rag
```

The latest full-system dev run (2026-12-10, `eval/fundqa_dev.csv`, 45 questions) scored router 43/45, cited numbers 21/21, text hit@5 15/15, unanswerable 9/9, wrong declines 0/36, premises 4/4, fabricated citations 0.

## Unit and integration suites

Run from a checkout of `v1.1.2`. This documentation pass re-ran them on 2026-12-10 and changed no application code.

| Suite | Command | Result |
| --- | --- | --- |
| Backend unit and integration (`backend/tests/`: health, search, templates and facts, ask pipeline, G3, baselines, security, errors, embeddings) | `cd backend && pytest -q` | 87 passed, 7 skipped |
| Scripts (`scripts/test_*.py`: spike, coverage, fund selection, loader, load-test plan, hosted smoke) | `pytest -q scripts` | 35 passed, 1 skipped (loader integration needs `TEST_DATABASE_URL`) |
| Frontend (`frontend/src/App.test.tsx`) | `cd frontend && npm test -- --run` | 13 passed |

The 7 backend skips are the tests that need `TEST_DATABASE_URL`: template and search integration, the live read-only write rejection (C1), and row-level security (C7). CI supplies that database. `.github/workflows/ci.yml` runs the backend suite, the scripts suite, and `npm test -- --run` plus `npm run build` on every push and pull request. The backend and scripts jobs use `pgvector/pgvector:pg16` and `TEST_DATABASE_URL`.

## Security (C1–C8)

`backend/tests/test_security.py`. Run with `cd backend && pytest -q tests/test_security.py`.

| Check | What it asserts |
| --- | --- |
| C1 | Retrieval SQL has no write statement, and a template starts with `SET TRANSACTION READ ONLY` |
| C2 | The question is bound as a parameter, so a dropped-table string cannot change the SQL |
| C3 | A passage id that was not retrieved is not cited |
| C4 | Input over the limit returns 422 |
| C5 | Error bodies omit exception text, key material, and connection strings |
| C6 | `http://localhost:5173` is allowed and another origin is not |
| C7 | Every public table has row-level security, when Postgres is up |
| C8 | Git does not track a secret |

## Accessibility

`frontend/src/App.test.tsx` runs axe (`vitest-axe`) on four states: empty, answered with Details open, insufficient evidence, and a 503 error. Each state had 0 violations. The jsdom run turns `color-contrast` off because jsdom has no canvas. Keyboard tests move focus to the question with Tab, submit with Enter, move focus to the Answer heading, and activate the first example button with Enter. The hosted Ask screen has a Lighthouse accessibility score of 96.

## Claim audit and expert review

The manual audit of 50 claims is 48/50 (96.0%). The expert review of answers is pending: `eval/blind_review.py` writes the shuffled packet, and the five acceptance tasks have not been scored.

## CI incident

The security tests landed on 2026-12-09 and expect row-level security on every public table. `db/migrations/004_enable_rls.sql` was not in the repository that day, so CI failed. Commit `61865e1` on 2026-12-10 added the migration and applied it from the tests and the loader. That commit is in tag `v1.1.2`.

# FundRAG

Verifiable Retrieval-Augmented Analysis of Mutual Fund Costs and Risks.
UPRM CIIC/INSO 4151 Capstone, Fall 2026.

FundRAG answers questions about mutual fund fees, returns and risks using SEC prospectus data.
Every answer cites the filing it came from, and four checks (gates) block answers that are
not supported by the evidence. G3 drops a text claim when its cited passages do not support it.

The code at tag `v1.1.2` is the version described here. `CHANGELOG.md` records each tag.

## Results

The Official column is the single run at tag `v1.0-eval`; the FundQA-Auto figure marked post-hoc was measured later at `v1.1.2` and does not replace that run.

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

Aggregate tables, including the baseline comparison and both load tests, are in [`docs/results/final_summary.md`](docs/results/final_summary.md).

## Versions

- `v1.0-eval`: official evaluation
- `v1.1`: premise check and share-class pinning
- `v1.1.1`: G2 ignores class labels
- `v1.1.2`: G2 accepts the expense example's assumptions

## Links

- Live demo: https://verifiable-fund-rag.vercel.app
- Project page: https://verifiable-fund-rag.vercel.app/project/
- API: https://fundrag-api.onrender.com
- Decision records: [ADR 0001](docs/decisions/0001-stack-and-hosting.md), [ADR 0002](docs/decisions/0002-fund-selection.md), [ADR 0003](docs/decisions/0003-cost-example-convention.md), [ADR 0004](docs/decisions/0004-g3-llm-judge.md)
- Architecture: [`docs/architecture.md`](docs/architecture.md). Test plan: [`docs/test-plan.md`](docs/test-plan.md).
- SEC Data Set: Mutual Fund Prospectus Risk/Return Summary Data Sets: https://www.sec.gov/data-research/sec-markets-data/mutual-fund-prospectus-riskreturn-summary-data-sets

## Reproduce the evaluation

The locked question files `data/fundqa_test.csv` and `data/fundqa_auto.csv` are private. They are not in this repository. Only their checksums are: `eval/fundqa_test.sha256` and `eval/fundqa_auto.sha256`. A `--final` run refuses to start unless the file's SHA-256 matches the checksum, and it refuses to overwrite an existing `reports/final_<system>.*`.

Development questions are in the repo. From the repository root, with `backend/.venv` installed and `DATABASE_URL` set:

```bash
backend/.venv/bin/python eval/run_dev.py
backend/.venv/bin/python eval/run_dev.py --system llm_only
backend/.venv/bin/python eval/run_dev.py --system naive_rag
backend/.venv/bin/python eval/compare_runs.py \
  reports/dev_results.csv reports/dev_llm_only.csv reports/dev_naive_rag.csv
```

Official and post-hoc runs, when you have the private files:

```bash
backend/.venv/bin/python eval/run_dev.py --system full \
  --questions data/fundqa_test.csv --final --checksum eval/fundqa_test.sha256
backend/.venv/bin/python eval/run_dev.py --system llm_only \
  --questions data/fundqa_test.csv --final --checksum eval/fundqa_test.sha256
backend/.venv/bin/python eval/run_dev.py --system naive_rag \
  --questions data/fundqa_test.csv --final --checksum eval/fundqa_test.sha256
backend/.venv/bin/python eval/compare_runs.py \
  reports/final_full.csv reports/final_llm_only.csv reports/final_naive_rag.csv \
  --out reports/compare_final.md

backend/.venv/bin/python eval/run_dev.py --system full \
  --questions data/fundqa_auto.csv --final --checksum eval/fundqa_auto.sha256
```

`eval/run_final.sh data/fundqa_test.csv eval/fundqa_test.sha256` runs the three systems and the comparison.

Load test and fallback check:

```bash
python3 scripts/load_test.py --api https://fundrag-api.onrender.com --users 20 --per-user 10 --think 1-3
python3 scripts/fallback_check.py
```

The load test draws questions from `eval/fundqa_dev.csv` only. The fallback check calls the pipeline in-process with an invalid API key and writes `reports/fallback_check.md`.

## Known limitations

- The premise check covers fee figures only.
- Questions about a past year are not declined.
- "Index 500" in a fund name is read as a number by G2.
- Compare, Record, and rate limiting were not built.

## Status

| Milestone | State |
| --- | --- |
| Scaffold (API, DB schema, CI) | done |
| M0 data check (SEC release inspected, OEF taxonomy confirmed) | done |
| M1 data loaded (100 funds, 213 share classes, 73 filings, 5,751 facts, 2,262 passages) | done |
| M2 FundQA-150 locked (45 dev, 104 test) | done |
| M3 MVP: hybrid search, 18 SQL templates, cost check, gates G1/G2/G4, `/v1/ask`, Ask screen | done |
| M4 G3, audit log, hosting, project page | done |
| Compare, Record, rate limiting | not built |
| M5 evaluation at `v1.0-eval`, post-hoc fixes through `v1.1.2` | done |
| Expert blind review | pending |

## Repository layout

```
backend/            FastAPI app (Python 3.12)
  app/              search, resolve, templates, costs, gates, llm, router, ask, prompts
  app/api/          REST routes under /v1
  tests/            pytest
db/migrations/      001_init.sql through 004_enable_rls.sql
scripts/            sec_spike, coverage, select_funds, load_funds, embed_passages, check_examples, smoke_hosted
eval/               fund universe CSVs, fundqa_dev.csv, run_dev.py
frontend/           React + Vite Ask screen
docs/               architecture, test plan, decision records, results
```

## Run the backend locally

```bash
cd backend
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp ../.env.example .env        # then fill in DATABASE_URL and OPENAI_API_KEY
uvicorn app.main:app --reload
```

Open http://localhost:8000/v1/health and http://localhost:8000/docs.
Without a `.env` the API still starts and uses a local SQLite file, so `/v1/health` reports
`database: true` but `llm_configured: false`.

Run the tests:

```bash
cd backend && pytest -q
cd .. && pytest -q scripts
```

## Run the web app

With the API running on port 8000:

```bash
cd frontend && npm install && npm run dev
```

Then open http://localhost:5173.

## Set up the database (Supabase)

1. Create a Supabase project.
2. In the SQL editor, run `db/migrations/001_init.sql`, `002_loader.sql`,
   `003_fact_precision.sql`, and `004_enable_rls.sql` in that order. The first script enables `vector`.
3. Copy the **Session pooler** connection string into `DATABASE_URL` in `backend/.env`.
   In Supabase choose Connect, then Session pooler: host `*.pooler.supabase.com`, port 5432,
   and the `postgresql+psycopg://` prefix. The direct host `db.<project>.supabase.co` is
   IPv6-only, so Render cannot reach it.

## Build the data and run the checks

SEC downloads have to run on your machine. A download needs your name and email in the
User-Agent. To inspect one Risk/Return zip first:
`python3 scripts/sec_spike.py --url <zip URL> --user-agent "Your Name your@email.com"`
(or `--zip <file>` if you already downloaded it). That writes `reports/spike_report.md`.

1. Select the funds. This needs the Risk/Return zips, an N-PORT zip for net assets, and
   `reports/candidates.csv` from `python3 scripts/coverage.py --zip <rr zip> [--zip <rr zip> ...]`:

```bash
python3 scripts/select_funds.py \
    --candidates reports/candidates.csv \
    --rr-zip <rr zip> --rr-zip <rr zip> \
    --nport-zip <nport zip>
```

2. Load the selected funds. `DATABASE_URL` is read through `backend/app/config.py`:

```bash
python3 scripts/load_funds.py --rr-zip <zip> --rr-zip <zip> \
    --universe eval/fund_universe.csv --classes eval/share_classes.csv
```

3. Embed the passages (rows that already have a vector are skipped; `--all` re-embeds them):

```bash
python3 scripts/embed_passages.py
```

4. Check the cost examples. No flags. It writes `reports/cost_check.md`:

```bash
python3 scripts/check_examples.py
```

5. Run the development questions from the repo root. No flags. It uses the same database and
   `OPENAI_API_KEY` as the API (it loads `backend/.env`) and writes `reports/dev_results.md`:

```bash
python3 eval/run_dev.py
```

## Hosted demo

- Ask screen: https://verifiable-fund-rag.vercel.app
- Project page: https://verifiable-fund-rag.vercel.app/project/
- API: https://fundrag-api.onrender.com

### Render (API)

`render.yaml` is the Blueprint for one web service.

- Root directory `backend`, Python 3.12, plan **Standard (2 GB)**. The free plan sleeps and is too small for the 20-user load test.
- Build: `pip install -r requirements.txt && python -c "from app.embed import warm_up; warm_up()"`. `warm_up()` downloads bge-small-en-v1.5 during the build.
- `FASTEMBED_CACHE_PATH` is `.cache/fastembed` inside the service, so those files are part of the deploy and are not fetched again on the first request.
- Start: `uvicorn app.main:app --host 0.0.0.0 --port $PORT`.
- Health check path: `/v1/health`.

Enter these in the Render dashboard. The blueprint marks them `sync: false`, so the values never go in the file: `DATABASE_URL`, `OPENAI_API_KEY`, `CORS_ORIGINS`, `LLM_MODEL`, `G4_MIN_SCORE`, `ENVIRONMENT`.

`DATABASE_URL` has to be the Supabase **Session pooler** string (Connect → Session pooler, port 5432, host `*.pooler.supabase.com`) with the `postgresql+psycopg://` prefix. Render cannot use the direct connection, which is IPv6-only.

### Vercel (Ask screen)

Create the project with root directory `frontend`. `frontend/vercel.json` sets the rest: framework Vite, build `npm run build`, output `dist`.

Set `VITE_API_URL` to the Render service origin, with no path. Vite reads it at build time, so change the variable and redeploy the site if the API URL changes.

After that deploy, set `CORS_ORIGINS` on Render to the Vercel origin (for example `https://<project>.vercel.app`) and redeploy the API. `http://localhost:5173` stays allowed.

### Check the hosted API

```bash
python3 scripts/smoke_hosted.py --api https://<render-url>
```

This calls `/v1/health`, then `/v1/ask` with the four example questions, and prints status, citation count, and time for each. It exits non-zero if health is not ok or any call fails. The recommendation question is expected to come back declined; that is still a successful call.

## Secrets

Never commit `.env`, a database URL, or an API key. Render and Vercel values stay in those dashboards. `.env` is in `.gitignore`. CI does not need any secrets yet.

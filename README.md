# FundRAG

Verifiable Retrieval-Augmented Analysis of Mutual Fund Costs and Risks.
UPRM CIIC/INSO 4151 Capstone, Fall 2026.

FundRAG answers questions about mutual fund fees, returns and risks using SEC prospectus data.
Every answer cites the filing it came from, and four checks (gates) block answers that are
not supported by the evidence.

## Status

| Milestone | State |
| --- | --- |
| Scaffold (API, DB schema, CI) | done |
| M0 data check (SEC release inspected, OEF taxonomy confirmed) | done |
| M1 data loaded (100 funds, 213 share classes, 73 filings, 5,751 facts, 2,262 passages) | done |
| M2 FundQA-150 drafted (45 dev, 105 test) | expert sign-off pending |
| M3 MVP: hybrid search, 18 SQL templates, cost check, gates G1/G2/G4, `/v1/ask`, Ask screen | done |
| M4 G3, Compare, Record, audit log, rate limiting, hosting, project web page | next |
| M5 evaluation on the locked test set | pending |
| M6 final report and demo | pending |

## Repository layout

```
backend/            FastAPI app (Python 3.12)
  app/              search, resolve, templates, costs, gates, llm, router, ask, prompts
  app/api/          REST routes under /v1
  tests/            pytest
db/migrations/      001_init.sql, 002_loader.sql, 003_fact_precision.sql
scripts/            sec_spike, coverage, select_funds, load_funds, embed_passages, check_examples
eval/               fund universe CSVs, fundqa_dev.csv, run_dev.py
frontend/           React + Vite Ask screen
docs/decisions/     architecture decision records (ADRs)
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
2. In the SQL editor, run `db/migrations/001_init.sql`, `002_loader.sql`, and
   `003_fact_precision.sql` in that order. The first script enables `vector`.
3. Copy the connection string (Settings → Database) into `DATABASE_URL` in `backend/.env`,
   using the `postgresql+psycopg://` prefix.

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

## Secrets

Never commit `.env`. It is in `.gitignore`. CI does not need any secrets yet.

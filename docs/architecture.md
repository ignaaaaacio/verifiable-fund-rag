# Architecture

FundRAG answers a question from SEC filings, then blocks anything the evidence does not support. `ask.py` owns that path. The diagrams match the code at tag `v1.1.2`.

## Question path

`ask.py` calls the router before the resolver. The router names the route and the fund mentions; the resolver turns those mentions into share classes.

```mermaid
flowchart TD
  question[Question] --> route["router.py"]
  route --> resolve["resolve.py"]
  resolve --> sql["templates.py: 18 SQL templates"]
  resolve --> hybrid["search.py: hybrid search"]
  sql --> currency[Currency filter]
  hybrid --> currency
  currency --> g4[G4]
  g4 -->|evidence| generator["Generator, prompts/answer.txt"]
  g4 -->|gap| insufficient[Insufficient evidence]
  generator --> g1[G1]
  g1 --> g2["G2, gates.py"]
  g2 --> g3[G3]
  g3 --> removal[Removal rule]
  removal -->|kept| answer[Answer]
  removal -->|blocked| insufficient
  generator -->|model down| fallback[Fallback]
  fallback -->|number or mixed| answer
  fallback -->|text| insufficient
```

## Deployment

The browser loads the React app from Vercel. The app calls the FastAPI service on Render. Render reads Supabase through the session pooler and calls the OpenAI API for routing, answers, and the G3 judge. Embeddings run on the API host.

```mermaid
flowchart LR
  browser[Browser] --> vercel["Vercel, React"]
  vercel --> render["Render, FastAPI"]
  render --> supabase["Supabase, Postgres + pgvector, session pooler pool 25"]
  render --> openai[OpenAI API]
```

The API process uses a SQLAlchemy pool of 10 connections plus 10 overflow (`db_pool_size` and `db_max_overflow`). Session mode holds one database connection per client, so the Supabase session pooler is set to 25.

## Components

`resolve.py` maps a question to share classes. A ticker in the question pins that class. A class label such as "Class A" or "R6" only filters a fund that is already named. A name that matches nothing is reported as uncovered, and the answer is insufficient evidence.

`router.py` labels the question number, text, or mixed, and lists the metrics and fund mentions. It uses `prompts/router.txt` when the model is up. When the model is down it uses keyword rules, so a number question can still reach the SQL templates.

`templates.py` holds 18 read-only SQL templates for fees, expense examples, loads, returns, and a cost computed from filed inputs. Each statement starts with `SET TRANSACTION READ ONLY` and joins `filings.is_current`, so a query cannot write and cannot read an older filing.

`search.py` answers text questions. Keyword search uses the passage `tsvector`. Embedding search uses bge-small-en-v1.5 (384 dimensions) and cosine distance. Reciprocal rank fusion merges the two lists. The same `filings.is_current` predicate is the currency filter: only each class's latest filing is searchable.

`gates.py` is G2. Every number in a fact-cited claim must equal a cited fact, or be recomputed from cited expense-example inputs. Share-class labels such as R-6, F-2, 529-A, and A1 are stripped before the check. A cited expense example may restate the form's $10,000 and 5% assumptions; those two figures are not treated as new claims.

`ask.py` runs the path in the diagram. G4 runs before generation and requires a fact for each requested metric, or a passage at or above `g4_min_score`. G1 drops a claim that cites an id that was not retrieved, or that cites nothing. G3 checks passage claims. The removal rule withholds the answer when the first claim fails or fewer than half the claims survive. A fee figure in the question that disagrees with the filing is replaced with the filed value. If the model is down, a number or mixed question returns a cited table from the templates, and a text question returns insufficient evidence.

`nli.py` is the local cross-encoder used when `G3_MODE=nli`. The default G3 is a separate model call in `ask.py` (`prompts/g3_judge.txt`). That call sees the claim and the cited passage, not the question. A failed or timed-out judge drops the claim. Template fallback answers skip G3.

`prompts/` stores the router, answer, G3 judge, and the two baseline prompts. `prompts/__init__.py` loads them by file name. The answer prompt receives only the retrieved facts and passages.

## Decision records

- [ADR 0001: Stack and hosting](decisions/0001-stack-and-hosting.md)
- [ADR 0002: Fund selection rule](decisions/0002-fund-selection.md)
- [ADR 0003: Cost-example convention](decisions/0003-cost-example-convention.md)
- [ADR 0004: G3 claim support uses an LLM judge](decisions/0004-g3-llm-judge.md)

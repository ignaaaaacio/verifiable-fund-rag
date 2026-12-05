# ADR 0002: Fund selection rule

- Status: accepted
- Date: 2026-12-01

## Context

The proposal fixes the universe at 100 open-end mutual funds but does not say how they are chosen.
A first pass that used one month of filings missed most large fund families, and a family cap based
on legal registrants let one family dominate. The rule must be repeatable and defensible.

## Decision

- Read twelve monthly and quarterly SEC Risk/Return releases (October 2025 to October 2026) and keep
  the latest filing of each share class.
- Hard filters: mutual funds only (no ETFs), sold to retail investors, risk text present, a complete
  Class A or no-load retail class (expense ratio, all four expense examples, 1/5/10-year returns,
  ticker), and at least $1 billion in net assets from SEC Form N-PORT.
- Rank by net assets and fill quotas by fund type: 25 active equity, 20 bond, 20 index, 15
  international, 15 target-date and balanced, 5 sector, 0 alternatives. At most 8 funds per family.
- The domain expert may swap up to 15 funds, each with a written reason. Funds the public cannot buy
  are excluded by name (`eval/restricted_funds.csv`).
- Load each fund's main class (Class A or no-load retail) plus its C, F-2, R-6 and 529-A classes
  where their data is complete.

## Consequences

- 15,663 series → 1,526 eligible → 100 selected from 37 families; 213 share classes loaded.
- The rule and its inputs are in `scripts/select_funds.py` and `eval/`, so anyone can rerun it.
- Smaller funds and alternatives are out of scope; results apply to large retail funds.

# ADR 0003: Cost-example convention

- Status: accepted
- Date: 2026-12-03

## Context

Objective 2 requires the calculator to reproduce each share class's filed 1/3/5/10-year expense
examples within $1. A simple compound-cost formula matched only 41.8% of classes.

## Decision

- Each year: `B_end = B_start × (1 + 0.05 − ratio)` and `cost = ratio × (B_start + B_end) / 2`.
- A front-end sales charge is deducted from the $10,000 before year 1 and added to the cost.
- A contingent deferred sales charge applies only in year 1 of the redemption column.
- Fee waivers use the net ratio until the filed termination date, then the gross ratio.
- Class C converts to Class A after 8 years (11 filings state it; the rest use it as an assumption).
- Six conventions were tested against filed values; this one reproduces Growth Fund of America
  Class A exactly ($631, $750, $880, $1,259).

## Consequences

- 196 of 213 share classes (92.0%, Wilson 95% CI 87.6% to 95.0%) match on every filed year.
- Remaining misses: 10 Class C conversion schedules, 4 Fidelity index funds rounded in the SEC data,
  2 waiver dates, 1 convention difference. We report 92.0% rather than tuning fund by fund.
- Costs at other amounts use the maximum front-end charge and are labeled "before breakpoint discounts."

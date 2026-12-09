# ADR 0004: G3 claim support uses an LLM judge

- Status: accepted
- Date: 2026-12-08

## Context

G3 checks that a text claim is supported by the passage it cites. G1 checks only that citation ids
exist, and G2 checks only numbers, so without G3 a text claim can cite a real passage that does not
say what the claim says. The proposal planned G3 as a local NLI model. On the 45-question dev set,
nothing else changed between runs, and G3 was tested four ways:

| G3 setting | Answerable declined | Text questions answered |
|---|---|---|
| Off | 2/36 (5.6%) | 10/11 |
| NLI, `nli-deberta-v3-xsmall` (ONNX) | 13/36 (36.1%) | 1/11 |
| NLI with fund-name context and 1–3 sentence windows | 10/36 (27.8%) | 3/11 |
| LLM judge | 3/36 (8.3%) | 9/11 |

A layer-by-layer debug (`eval/debug_g3.py`) found no code bug. The NLI model scored near-verbatim
claims as "neutral" when the passage said "the Fund" and the claim named the fund, and when claims
began with "Yes." or "No.".

## Decision

- G3 makes one structured call per answer to the same model, with a separate prompt
  (`prompts/g3_judge.txt`).
- The judge receives only the claims that cite passages and the full text of those passages,
  each labelled with its fund name. It never sees the question, the SEC facts or the generator's prompt.
- A claim is kept only if every statement in it, including numbers and limits, is stated in or
  directly implied by its passages. A claim that says the evidence is missing is not supported.
- Unsupported claims go through the same removal rule as G1 and G2.
- If the judge call fails or times out (8 s), the claims are treated as unsupported (fail closed).
- Template fallback answers skip G3. The NLI code stays available as `G3_MODE=nli` for comparison.

## Consequences

- Dev set: 3/36 wrong declines (target ≤10%), 21/21 numbers, 9/9 unanswerable declined,
  4/4 false premises corrected, 0 fabricated citations. The Dodge & Cox Income non-answer is blocked.
- Median latency rose from 3.3 s to 4.1 s and p95 from 6.4 s to 7.3 s, still under the 10 s target.
- The judge is the same model family as the generator. It is kept separate by input (claim and source only)
  and by failing closed. Citation and number checks (G1, G2) stay fully deterministic.
- Judge verdicts can vary between runs. The locked test run reports the results of a single pass.

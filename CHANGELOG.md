# Changelog

Tags from `v1.0-eval` through `v1.1.2`. Each entry is the commit the tag points at, plus any untagged commit that sits between tags.

## v1.0-eval — 2026-12-09

`582cadc` — fundqa-150: lock expert-reviewed test set (104 questions: 2 corrected, 1 removed).

The expert review changed two questions and removed one. This commit records the SHA-256 of the locked test file in `eval/fundqa_test.sha256`. The tag is the official evaluation. Later measurements are post-hoc and do not replace it.

## v1.1 — 2026-12-10

`7c6ebb0` — v1.1: expense-example assumptions are not false premises; ticker pins the share class.

The premise check was treating the $10,000 investment and the 5% return inside an expense-example question as figures the user had asserted, then "correcting" them in place of the real answer. Those assumption phrases are now ignored, and a real fee or cost figure is still corrected. A ticker written in the question now selects that share class. A class label on its own no longer loads every class of that type, which had mixed one class's fact with another class's value and failed the answer.

## v1.1.1 — 2026-12-10

`d076796` — g2: share-class labels such as R-6, F-2, 529-A and A1 are not numbers.

G2 was reading those labels as quantities (R-6 as −6) and dropping claims that were otherwise equal to the filed fact. `gates.py` strips the class label before it extracts numbers.

## v1.1.2 — 2026-12-10

`61865e1` — db: commit the row-level security migration and apply it in tests (fixes CI for #21).

The row-level security migration had been missing from the repository since the security tests were added on December 9, and CI failed. This commit adds `db/migrations/004_enable_rls.sql` and applies it in the tests and the loader.

`0502357` — g2: the expense example's $10,000 and 5% assumptions are not new figures. This is the tagged commit.

G2 still rejected a correct expense-example answer when the sentence restated the form's assumptions next to the cited cost. Those two values are the assumptions Form N-1A fixes for the example, so G2 accepts them when the claim cites an `ExpenseExample` fact. Any other figure still has to match a cited fact.

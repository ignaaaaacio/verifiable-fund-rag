"""Build the Objective 4 blind packet from the final full and naive-RAG CSVs.

Usage (from the repo root):
    python3 eval/blind_review.py reports/final_full.csv reports/final_naive_rag.csv
"""

from __future__ import annotations

import argparse
import csv
import random
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_CATEGORIES = {"number", "text", "mixed"}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Shuffle full-system and naive-RAG answers.")
    parser.add_argument("full_csv")
    parser.add_argument("naive_csv")
    parser.add_argument("--n", type=int, default=30)
    parser.add_argument("--seed", type=int, default=2026)
    parser.add_argument("--review", default="reports/blind_review.csv")
    parser.add_argument("--key", default="reports/blind_key.csv")
    args = parser.parse_args(argv)
    full = {row["question"]: row for row in _read(_path(args.full_csv))}
    naive = {row["question"]: row for row in _read(_path(args.naive_csv))}
    pool = [row for row in full.values() if (row.get("category") or "") in _CATEGORIES and row["question"] in naive]
    rng = random.Random(args.seed)
    chosen = pool if len(pool) <= args.n else rng.sample(pool, args.n)
    review_rows = []
    key_rows = []
    for row in chosen:
        question = row["question"]
        full_answer = row.get("answer") or ""
        naive_answer = naive[question].get("answer") or ""
        if rng.randrange(2) == 0:
            answer_a, answer_b = full_answer, naive_answer
            system_a, system_b = "full", "naive_rag"
        else:
            answer_a, answer_b = naive_answer, full_answer
            system_a, system_b = "naive_rag", "full"
        review_rows.append(
            {
                "question": question,
                "answer_a": answer_a,
                "answer_b": answer_b,
                "accurate": "",
                "cited": "",
            }
        )
        key_rows.append({"question": question, "A": system_a, "B": system_b})
    _write(_path(args.review), review_rows, ["question", "answer_a", "answer_b", "accurate", "cited"])
    _write(_path(args.key), key_rows, ["question", "A", "B"])
    print(f"wrote {len(review_rows)} pairs to {args.review} and {args.key}")
    return 0


def _path(value: str) -> Path:
    path = Path(value)
    if not path.is_absolute():
        path = ROOT / path
    return path


def _read(path: Path) -> list[dict]:
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def _write(path: Path, rows: list[dict], fields: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


if __name__ == "__main__":
    raise SystemExit(main())

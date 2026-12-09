"""Compare two or three dev-run CSVs and write reports/compare_dev.md.

Usage (from the repo root):
    python3 eval/compare_runs.py reports/dev_results.csv reports/dev_llm_only.csv reports/dev_naive_rag.csv
"""

from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "eval"))

from run_dev import _percentile, _wilson  # noqa: E402

_OUT = ROOT / "reports" / "compare_dev.md"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compare FundRAG dev runs.")
    parser.add_argument("csvs", nargs="+")
    parser.add_argument("--out", default=str(_OUT))
    args = parser.parse_args(argv)
    if not 2 <= len(args.csvs) <= 3:
        raise SystemExit("compare 2 or 3 result csv files")
    paths = [_csv_path(value) for value in args.csvs]
    columns = [_label(path) for path in paths]
    metrics = [_metrics(_read(path)) for path in paths]
    text = _table(columns, metrics)
    out = Path(args.out)
    if not out.is_absolute():
        out = ROOT / out
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    print(text, end="")
    try:
        shown = out.resolve().relative_to(ROOT)
    except ValueError:
        shown = out
    print(f"wrote {shown}")
    return 0


def _csv_path(value: str) -> Path:
    path = Path(value)
    if not path.is_absolute():
        path = ROOT / path
    if not path.is_file():
        raise SystemExit(f"missing {path}")
    return path


def _label(path: Path) -> str:
    stem = path.stem
    if stem == "dev_results":
        return "full"
    if stem.startswith("dev_"):
        return stem[len("dev_") :]
    return stem


def _read(path: Path) -> list[dict]:
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def _metrics(rows: list[dict]) -> dict:
    parsed = [_parse_row(row) for row in rows]
    answer_rows = [item for item in parsed if item["answer_number_ok"] is not None]
    cited_rows = [item for item in parsed if item["number_ok"] is not None]
    text_rows = [item for item in parsed if item["text_ok"] is not None]
    decline_rows = [item for item in parsed if item["behavior"] in {"decline", "decline_advice"}]
    answerable = [item for item in parsed if item["behavior"] not in {"decline", "decline_advice"}]
    correct_rows = [item for item in parsed if item["behavior"] == "correct"]
    return {
        "numeric": (sum(bool(item["answer_number_ok"]) for item in answer_rows), len(answer_rows)),
        "cited": (sum(bool(item["number_ok"]) for item in cited_rows), len(cited_rows)),
        "text": (sum(bool(item["text_ok"]) for item in text_rows), len(text_rows)),
        "declines": (sum(item["declined"] for item in decline_rows), len(decline_rows)),
        "wrong": (sum(item["declined"] for item in answerable), len(answerable)),
        "premises": (sum(item["corrected"] for item in correct_rows), len(correct_rows)),
        "fabricated": sum(item["fabricated"] for item in parsed),
        "median": _percentile([item["latency_ms"] for item in parsed], 50),
        "p95": _percentile([item["latency_ms"] for item in parsed], 95),
    }


def _parse_row(row: dict) -> dict:
    return {
        "behavior": (row.get("behavior") or "").lower(),
        "number_ok": _flag(row.get("number_ok") or ""),
        "answer_number_ok": _flag(row.get("answer_number_ok") or row.get("number_ok") or ""),
        "text_ok": _flag(row.get("text_ok") or ""),
        "declined": (row.get("declined") or "") == "True",
        "corrected": (row.get("corrected") or "") == "True",
        "fabricated": int(row.get("fabricated") or 0),
        "latency_ms": int(float(row.get("latency_ms") or 0)),
    }


def _flag(value: str) -> bool | None:
    if value == "True":
        return True
    if value == "False":
        return False
    return None


def _table(columns: list[str], metrics: list[dict]) -> str:
    rows = [
        ("Numeric accuracy", [_rate(*item["numeric"]) for item in metrics]),
        ("Cited exact match", [_cited(column, item) for column, item in zip(columns, metrics)]),
        ("Hit@5 (text)", [_text(column, item) for column, item in zip(columns, metrics)]),
        ("Correct declines on unanswerable", [_rate(*item["declines"]) for item in metrics]),
        ("Wrong declines", [_rate(*item["wrong"]) for item in metrics]),
        ("False premises corrected", [_rate(*item["premises"]) for item in metrics]),
        ("Fabricated citations", [_fabricated(column, item) for column, item in zip(columns, metrics)]),
        ("Median latency", [f"{item['median']} ms" for item in metrics]),
        ("p95 latency", [f"{item['p95']} ms" for item in metrics]),
    ]
    header = "| Metric | " + " | ".join(columns) + " |"
    rule = "| --- | " + " | ".join("---" for _ in columns) + " |"
    body = ["| " + " | ".join([label, *values]) + " |" for label, values in rows]
    return "\n".join(["# Dev comparison", "", header, rule, *body, ""])


def _cited(column: str, item: dict) -> str:
    if column != "full":
        return "n/a"
    return _rate(*item["cited"])


def _text(column: str, item: dict) -> str:
    if column == "llm_only":
        return "n/a"
    return _rate(*item["text"])


def _fabricated(column: str, item: dict) -> str:
    if column == "llm_only":
        return "n/a"
    return str(item["fabricated"])


def _rate(hits: int, total: int) -> str:
    low, high = _wilson(hits, total)
    share = f"{hits / total:.1%}" if total else "—"
    return f"{hits}/{total} ({share}), Wilson 95% [{low:.1%}, {high:.1%}]"


if __name__ == "__main__":
    raise SystemExit(main())

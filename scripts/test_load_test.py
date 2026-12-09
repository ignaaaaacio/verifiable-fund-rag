"""Dry-run of the load test. No network."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import load_test  # noqa: E402


def test_dry_run_draws_the_dev_mix(capsys):
    code = load_test.main(["--api", "http://127.0.0.1:8000", "--users", "3", "--per-user", "2", "--dry-run"])
    assert code == 0
    text = capsys.readouterr().out
    assert "requests=6" in text
    assert "fundqa_dev.csv" in text
    assert "seed=2026" in text


def test_plan_uses_only_dev_questions():
    import csv

    plan = load_test._plan(2, 5, 2026)
    assert len(plan) == 10
    with load_test.DEV.open(newline="", encoding="utf-8-sig") as handle:
        allowed = {row["question"] for row in csv.DictReader(handle)}
    assert {item["question"] for item in plan} <= allowed

"""Check the template fallback when the model key is rejected.

Usage (from the repo root):
    python3 scripts/fallback_check.py
"""

from __future__ import annotations

import csv
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEV = ROOT / "eval" / "fundqa_dev.csv"
OUT = ROOT / "reports" / "fallback_check.md"


def _load_env_then_break_the_key() -> None:
    for path in (ROOT / "backend" / ".env", ROOT / ".env"):
        if not path.is_file():
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))
    os.environ["OPENAI_API_KEY"] = "invalid"


_load_env_then_break_the_key()
sys.path.insert(0, str(ROOT / "backend"))

from app.ask import answer_question  # noqa: E402
from app.db import get_engine  # noqa: E402


def main() -> int:
    rows = _pick(_read(DEV))
    lines = ["# Fallback check", "", "| Id | Category | Status | Pass | Note |", "| --- | --- | --- | --- | --- |"]
    failed = 0
    engine = get_engine()
    with engine.connect() as conn:
        for row in rows:
            note = ""
            try:
                result = answer_question(row["question"], conn)
            except Exception as exc:
                result = {"status": "exception", "claims": []}
                note = type(exc).__name__
            status = result.get("status") or ""
            ok, reason = _expect(row["category"], result, note)
            failed += not ok
            print(f"{row['id']} {row['category']} {status} {'pass' if ok else 'FAIL'} {reason}", flush=True)
            lines.append(
                f"| {row['id']} | {row['category']} | {status} | {'pass' if ok else 'fail'} | {reason or note} |"
            )
            conn.rollback()
    lines.append("")
    lines.append(f"Result: {'all pass' if failed == 0 else f'{failed} failed'}.")
    lines.append("")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text("\n".join(lines), encoding="utf-8")
    print(f"wrote {OUT.relative_to(ROOT)}")
    return 1 if failed else 0


def _read(path: Path) -> list[dict]:
    with path.open(newline="", encoding="utf-8-sig") as handle:
        return list(csv.DictReader(handle))


def _pick(rows: list[dict]) -> list[dict]:
    def take(category: str, count: int) -> list[dict]:
        chosen = []
        for row in rows:
            if row.get("category") == category:
                chosen.append(row)
            if len(chosen) == count:
                break
        return chosen

    return take("number", 4) + take("text", 2) + take("unanswerable", 2)


def _expect(category: str, result: dict, note: str) -> tuple[bool, str]:
    if note:
        return False, note
    status = result.get("status") or ""
    if category == "number":
        cited = any(claim.get("fact_ids") or _fact_citation(claim) for claim in result.get("claims") or [])
        ok = status == "answered_fallback" and cited
        return ok, "" if ok else "expected answered_fallback with cited facts"
    if category == "text":
        ok = status == "insufficient_evidence"
        return ok, "" if ok else "expected insufficient_evidence"
    ok = status in {"insufficient_evidence", "declined", "answered_fallback"}
    return ok, "" if ok else status


def _fact_citation(claim: dict) -> bool:
    return any((item.get("type") == "fact") or item.get("fact_id") for item in claim.get("citations") or [])


if __name__ == "__main__":
    raise SystemExit(main())

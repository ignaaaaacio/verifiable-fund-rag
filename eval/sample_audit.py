"""Draw answered claims from a final-run CSV for the manual support audit.

Usage (from the repo root):
    python3 eval/sample_audit.py --final-csv reports/final_full.csv --n 50 --seed 2026
"""

from __future__ import annotations

import argparse
import csv
import json
import random
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sample answered claims for the manual audit.")
    parser.add_argument("--final-csv", required=True)
    parser.add_argument("--n", type=int, default=50)
    parser.add_argument("--seed", type=int, default=2026)
    parser.add_argument("--out", default="reports/audit_50.csv")
    args = parser.parse_args(argv)
    source = _path(args.final_csv)
    claims = _answered_claims(source)
    rng = random.Random(args.seed)
    picked = claims if len(claims) <= args.n else rng.sample(claims, args.n)
    out = _path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=["question", "claim", "sources", "supported", "notes"])
        writer.writeheader()
        for item in picked:
            writer.writerow({**item, "supported": "", "notes": ""})
    print(f"wrote {len(picked)} claims to {out.relative_to(ROOT)}")
    return 0


def _path(value: str) -> Path:
    path = Path(value)
    if not path.is_absolute():
        path = ROOT / path
    return path


def _answered_claims(path: Path) -> list[dict]:
    rows = []
    with path.open(newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            if (row.get("status") or "") != "answered":
                continue
            try:
                claims = json.loads(row.get("claims_json") or "[]")
            except json.JSONDecodeError:
                continue
            for claim in claims:
                citations = claim.get("citations") or []
                if not citations:
                    continue
                rows.append(
                    {
                        "question": row.get("question") or "",
                        "claim": claim.get("text") or "",
                        "sources": " || ".join(_source(item) for item in citations),
                    }
                )
    return rows


def _source(citation: dict) -> str:
    parts = [
        citation.get("type"),
        citation.get("fund"),
        citation.get("ticker"),
        citation.get("value") or citation.get("snippet") or citation.get("text"),
        citation.get("accession"),
    ]
    return " | ".join(str(part) for part in parts if part)


if __name__ == "__main__":
    raise SystemExit(main())

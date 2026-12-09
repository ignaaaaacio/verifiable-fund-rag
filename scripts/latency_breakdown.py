"""Time 12 dev questions against a running API, one at a time.

Usage (from the repo root):
    python3 scripts/latency_breakdown.py --api http://127.0.0.1:8000
"""

from __future__ import annotations

import argparse
import csv
import json
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEV = ROOT / "eval" / "fundqa_dev.csv"
OUT = ROOT / "reports" / "latency_breakdown.md"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Print per-stage latency for 12 dev questions.")
    parser.add_argument("--api", required=True)
    args = parser.parse_args(argv)
    questions = _pick(_read(DEV))
    lines = [
        "# Latency breakdown",
        "",
        f"API: {args.api}",
        "",
        "| Question | Route | Wall ms | route | resolve | evidence | generate | gates | g3 ms |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for row in questions:
        wall_started = time.perf_counter()
        body, error = _ask(args.api.rstrip("/"), row["question"])
        wall_ms = int((time.perf_counter() - wall_started) * 1000)
        timings = (body or {}).get("timings_ms") or {}
        g3 = ((body or {}).get("gates") or {}).get("g3") or {}
        route = (body or {}).get("route") or row["category"]
        record = {
            "id": row["id"],
            "question": row["question"],
            "route": route,
            "wall_ms": wall_ms,
            "route_ms": timings.get("route", ""),
            "resolve_ms": timings.get("resolve", ""),
            "evidence_ms": timings.get("evidence", ""),
            "generate_ms": timings.get("generate", ""),
            "gates_ms": timings.get("gates", ""),
            "g3_ms": g3.get("ms", ""),
            "error": error,
        }
        print(
            f"{record['id']} route={record['route']} wall={wall_ms} "
            f"route={record['route_ms']} resolve={record['resolve_ms']} evidence={record['evidence_ms']} "
            f"generate={record['generate_ms']} gates={record['gates_ms']} g3={record['g3_ms']} {error or ''}",
            flush=True,
        )
        lines.append(
            "| {question} | {route} | {wall_ms} | {route_ms} | {resolve_ms} | {evidence_ms} | "
            "{generate_ms} | {gates_ms} | {g3_ms} |".format(
                question=record["question"].replace("|", "/"),
                route=record["route"],
                wall_ms=record["wall_ms"],
                route_ms=record["route_ms"],
                resolve_ms=record["resolve_ms"],
                evidence_ms=record["evidence_ms"],
                generate_ms=record["generate_ms"],
                gates_ms=record["gates_ms"],
                g3_ms=record["g3_ms"],
            )
        )
    lines.append("")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text("\n".join(lines), encoding="utf-8")
    print(f"wrote {OUT.relative_to(ROOT)}")
    return 0


def _read(path: Path) -> list[dict]:
    with path.open(newline="", encoding="utf-8-sig") as handle:
        return list(csv.DictReader(handle))


def _pick(rows: list[dict]) -> list[dict]:
    def take(category: str, count: int, skip: set[str] | None = None) -> list[dict]:
        chosen = []
        for row in rows:
            if row.get("category") != category:
                continue
            if skip and row.get("id") in skip:
                continue
            chosen.append(row)
            if len(chosen) == count:
                break
        return chosen

    pimco = next(row for row in rows if "PIMCO Total Return" in (row.get("question") or ""))
    mixed = take("mixed", 1, skip={pimco.get("id") or ""})
    return take("number", 4) + take("text", 4) + mixed + [pimco] + take("unanswerable", 2)


def _ask(api: str, question: str) -> tuple[dict | None, str]:
    payload = json.dumps({"question": question}).encode()
    request = urllib.request.Request(
        f"{api}/v1/ask",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            return json.loads(response.read().decode()), ""
    except Exception as exc:
        return None, type(exc).__name__


if __name__ == "__main__":
    raise SystemExit(main())

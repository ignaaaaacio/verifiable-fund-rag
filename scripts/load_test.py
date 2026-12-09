"""Concurrent load against the Ask API. Questions come from the dev set only.

Usage (from the repo root):
    python3 scripts/load_test.py --api http://127.0.0.1:8000 --users 20 --per-user 10 --think 1-3
    python3 scripts/load_test.py --api http://127.0.0.1:8000 --dry-run
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import math
import random
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEV = ROOT / "eval" / "fundqa_dev.csv"
REPORT = ROOT / "reports" / "load_test.md"
TABLE = ROOT / "reports" / "load_test.csv"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Load-test POST /v1/ask.")
    parser.add_argument("--api", required=True)
    parser.add_argument("--users", type=int, default=20)
    parser.add_argument("--per-user", type=int, default=10)
    parser.add_argument("--think", default="1-3")
    parser.add_argument("--seed", type=int, default=2026)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    low, high = _think(args.think)
    plan = _plan(args.users, args.per_user, args.seed)
    if args.dry_run:
        print(f"dry-run users={args.users} per_user={args.per_user} requests={len(plan)} think={low}-{high}")
        print(f"questions from {DEV.relative_to(ROOT)} seed={args.seed}")
        return 0
    started = time.perf_counter()
    rows = asyncio.run(_run(args.api.rstrip("/"), plan, low, high))
    elapsed = time.perf_counter() - started
    text = _report(rows, elapsed, args)
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(text, encoding="utf-8")
    with TABLE.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0].keys()) if rows else ["user"])
        writer.writeheader()
        writer.writerows(rows)
    print(text, end="")
    print(f"wrote {REPORT.relative_to(ROOT)}")
    return 0


def _think(value: str) -> tuple[float, float]:
    if "-" not in value:
        number = float(value)
        return number, number
    left, right = value.split("-", 1)
    return float(left), float(right)


def _plan(users: int, per_user: int, seed: int) -> list[dict]:
    with DEV.open(newline="", encoding="utf-8-sig") as handle:
        pool = list(csv.DictReader(handle))
    rng = random.Random(seed)
    plan = []
    for user in range(users):
        for turn in range(per_user):
            row = rng.choice(pool)
            plan.append(
                {
                    "user": user,
                    "turn": turn,
                    "question": row["question"],
                    "category": row.get("category") or "",
                }
            )
    return plan


async def _run(api: str, plan: list[dict], low: float, high: float) -> list[dict]:
    import httpx

    by_user: dict[int, list[dict]] = {}
    for item in plan:
        by_user.setdefault(item["user"], []).append(item)
    timeout = httpx.Timeout(30.0)

    async def one_user(client: httpx.AsyncClient, items: list[dict]) -> list[dict]:
        rng = random.Random(items[0]["user"])
        done = []
        for index, item in enumerate(items):
            if index:
                await asyncio.sleep(rng.uniform(low, high))
            done.append(await _one(client, item))
        return done

    async with httpx.AsyncClient(base_url=api, timeout=timeout) as client:
        groups = await asyncio.gather(*(one_user(client, items) for items in by_user.values()))
    rows = [row for group in groups for row in group]
    rows.sort(key=lambda item: (item["user"], item["turn"]))
    return rows


async def _one(client, item: dict) -> dict:
    started = time.perf_counter()
    error = ""
    http_status = 0
    answer_status = ""
    route = ""
    try:
        response = await client.post("/v1/ask", json={"question": item["question"]})
        http_status = response.status_code
        if response.status_code != 200:
            error = f"HTTP {response.status_code}"
        else:
            body = response.json()
            answer_status = str(body.get("status") or "")
            route = str(body.get("route") or item["category"])
    except Exception as exc:
        name = type(exc).__name__
        error = "timeout" if "Timeout" in name else "connection failure"
    latency_ms = int((time.perf_counter() - started) * 1000)
    return {
        "user": item["user"],
        "turn": item["turn"],
        "question": item["question"],
        "category": item["category"],
        "route": route or item["category"],
        "http_status": http_status,
        "answer_status": answer_status,
        "latency_ms": latency_ms,
        "error": error,
    }


def _report(rows: list[dict], elapsed: float, args) -> str:
    latencies = [row["latency_ms"] for row in rows]
    errors = [row for row in rows if row["error"]]
    under = sum(row["latency_ms"] < 10000 and not row["error"] for row in rows)
    lines = [
        "# Load test",
        "",
        f"API: {args.api}. Users: {args.users}. Per user: {args.per_user}. Think: {args.think}.",
        "",
        _latency_line("Overall", latencies),
    ]
    routes = sorted({row["route"] for row in rows})
    for route in routes:
        group = [row["latency_ms"] for row in rows if row["route"] == route]
        lines.append(_latency_line(route or "unknown", group))
    lines.extend(
        [
            "",
            _wilson_line("Under 10 s", under, len(rows)),
            _wilson_line("Error rate", len(errors), len(rows)),
            f"Throughput: {len(rows) / elapsed:.2f} requests/s over {elapsed:.1f} s.",
            "",
        ]
    )
    return "\n".join(lines)


def _latency_line(label: str, values: list[int]) -> str:
    return (
        f"{label}: n={len(values)} p50={_percentile(values, 50)} ms "
        f"p95={_percentile(values, 95)} ms p99={_percentile(values, 99)} ms max={max(values) if values else 0} ms."
    )


def _wilson_line(label: str, hits: int, total: int) -> str:
    low, high = _wilson(hits, total)
    share = f"{hits / total:.1%}" if total else "—"
    return f"{label}: {hits}/{total} ({share}), Wilson 95% [{low:.1%}, {high:.1%}]."


def _percentile(values: list[int], percent: int) -> int:
    if not values:
        return 0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, math.ceil(percent / 100 * len(ordered)) - 1))
    return ordered[index]


def _wilson(hits: int, total: int, z: float = 1.96) -> tuple[float, float]:
    if total <= 0:
        return 0.0, 0.0
    portion = hits / total
    denom = 1 + z * z / total
    center = (portion + z * z / (2 * total)) / denom
    margin = z * math.sqrt(portion * (1 - portion) / total + z * z / (4 * total * total)) / denom
    return max(0.0, center - margin), min(1.0, center + margin)


if __name__ == "__main__":
    raise SystemExit(main())

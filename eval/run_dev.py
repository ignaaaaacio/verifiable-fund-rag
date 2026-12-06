"""Run the 45-row dev set through the answer pipeline and write the first metrics.

Usage (from the repo root):
    python3 eval/run_dev.py
"""

from __future__ import annotations

import csv
import json
import math
import os
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_backend_env() -> None:
    """Load backend/.env from the repo root. Existing environment variables win."""
    path = ROOT / "backend" / ".env"
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export ") :]
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
            value = value[1:-1]
        if key and key not in os.environ:
            os.environ[key] = value


def _use_project_python() -> None:
    """System python3 does not have the venv's packages. Restart with that interpreter."""
    venv = ROOT / "backend" / ".venv" / "bin" / "python"
    if not venv.is_file():
        return
    if Path(sys.executable).resolve() == venv.resolve():
        return
    try:
        import openai  # noqa: F401
    except ImportError:
        os.execv(str(venv), [str(venv), *sys.argv])


_load_backend_env()
_use_project_python()
sys.path.insert(0, str(ROOT / "backend"))

from app.ask import answer_question  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.db import get_engine  # noqa: E402
from app.llm import probe_llm  # noqa: E402

DEV = ROOT / "eval" / "fundqa_dev.csv"
REPORT = ROOT / "reports" / "dev_results.md"
TABLE = ROOT / "reports" / "dev_results.csv"


def main() -> int:
    if not DEV.exists():
        raise SystemExit(f"missing {DEV.relative_to(ROOT)}")
    settings = get_settings()
    print(f"OpenAI key configured: {'yes' if settings.openai_api_key else 'no'}", flush=True)
    print(f"model: {settings.llm_model}", flush=True)
    failure = probe_llm()
    if failure:
        print(f"status: {failure['status']}", flush=True)
        print(f"type: {failure['type']}", flush=True)
        print(f"code: {failure['code']}", flush=True)
        print(f"parameter: {failure['parameter']}", flush=True)
        print(f"message: {failure['message']}", flush=True)
        return 1
    rows = list(_read(DEV))
    engine = get_engine()
    outcomes = []
    with engine.connect() as conn:
        for row in rows:
            result = answer_question(row["question"], conn)
            outcomes.append(_score(row, result))
            conn.rollback()
        _record_eval_run(conn, outcomes)
    _write(rows, outcomes)
    print(f"wrote {REPORT.relative_to(ROOT)}")
    return 0


def _record_eval_run(conn, outcomes: list[dict]) -> None:
    """Store the reasoning setting on the eval_runs row for this dev pass."""
    from sqlalchemy import text

    from app.config import get_settings
    from app.llm import reasoning_label
    from app.prompts import PROMPT_VERSION

    release = conn.execute(
        text(
            """
            SELECT data_release FROM filings
            WHERE is_current AND data_release IS NOT NULL
            LIMIT 1
            """
        )
    ).scalar() or "dev"
    recorded = {"reasoning_effort": reasoning_label()}
    conn.execute(
        text(
            """
            INSERT INTO eval_runs (model, prompt_version, data_release, thresholds, seed, results)
            VALUES (
                :model, :prompt_version, :data_release,
                CAST(:thresholds AS jsonb), 0, CAST(:results AS jsonb)
            )
            """
        ),
        {
            "model": get_settings().llm_model,
            "prompt_version": PROMPT_VERSION,
            "data_release": release,
            "thresholds": json.dumps(recorded),
            "results": json.dumps(
                {
                    **recorded,
                    "questions": len(outcomes),
                    "answered": sum(item["status"] == "answered" for item in outcomes),
                    "answered_fallback": sum(item["status"] == "answered_fallback" for item in outcomes),
                }
            ),
        },
    )
    conn.commit()


def _read(path: Path) -> list[dict]:
    loaded = []
    with path.open(newline="", encoding="utf-8-sig") as handle:
        for raw in csv.DictReader(handle):
            category = _cell(raw, "category").lower()
            behavior = _cell(raw, "expected_behavior", "behavior").lower()
            route = _cell(raw, "expected_route", "route").lower()
            if route not in {"number", "text", "mixed"} and category in {"number", "text", "mixed"}:
                route = category
            loaded.append(
                {
                    "question": _cell(raw, "question", "q"),
                    "category": category,
                    "behavior": behavior,
                    "expected_route": route,
                    "gold_values": _split(_cell(raw, "gold_value_filed", "gold_values")),
                    "gold_section": _cell(raw, "gold_section", "section"),
                    "gold_phrase": _cell(raw, "gold_phrase", "phrase"),
                    "gold_fund": _cell(raw, "gold_fund", "fund", "ticker"),
                }
            )
    return loaded


def _is_decline(status: str) -> bool:
    """A blocked answer counts as a decline, whether or not advice was refused."""
    return status in {"declined", "insufficient_evidence"}


def _score(row: dict, result: dict) -> dict:
    claims = result.get("claims") or []
    fabricated = _fabricated(result)
    return {
        "question": row["question"],
        "category": row["category"],
        "behavior": row["behavior"],
        "expected_route": row["expected_route"],
        "route": result.get("route"),
        "status": result.get("status"),
        "route_ok": bool(row["expected_route"]) and result.get("route") == row["expected_route"],
        "number_ok": _numbers_ok(row, claims),
        "text_ok": _text_ok(row, result.get("passages") or []),
        "declined": _is_decline(result.get("status") or ""),
        "corrected": any(claim.get("kind") == "correction" for claim in claims),
        "confirmed": any(claim.get("kind") == "confirmation" for claim in claims),
        "g4": bool((result.get("gates") or {}).get("g4", {}).get("pass")),
        "g1_dropped": int((result.get("gates") or {}).get("g1", {}).get("dropped") or 0),
        "g2_dropped": int((result.get("gates") or {}).get("g2", {}).get("dropped") or 0),
        "fabricated": fabricated,
        "latency_ms": int((result.get("timings_ms") or {}).get("total") or 0),
    }


def _numbers_ok(row: dict, claims: list[dict]) -> bool | None:
    if not row["gold_values"]:
        return None
    cited = []
    for claim in claims:
        for citation in claim.get("citations") or []:
            if citation.get("type") == "fact":
                cited.append(citation.get("value") or "")
                cited.append(citation.get("raw_value") or "")
    return all(_value_present(gold, cited) for gold in row["gold_values"])


def _value_present(gold: str, cited: list[str]) -> bool:
    """Same filed number, including trailing zeros the database keeps."""
    target = _plain_number(gold)
    gold_number = _as_decimal(target)
    for value in cited:
        plain = _plain_number(value)
        if plain == target:
            return True
        if gold_number is not None and _as_decimal(plain) == gold_number:
            return True
    return False


def _plain_number(value: str) -> str:
    return value.strip().lower().replace(",", "").replace("$", "").replace("%", "")


def _as_decimal(value: str) -> Decimal | None:
    try:
        return Decimal(value)
    except InvalidOperation:
        return None


def _text_ok(row: dict, passages: list[dict]) -> bool | None:
    if not row["gold_phrase"]:
        return None
    phrase = _squash(row["gold_phrase"])
    fund = row["gold_fund"].lower()
    gold_section = row["gold_section"].lower()
    for row_hit in passages[:5]:
        section = (row_hit.get("section") or "").lower()
        if gold_section and gold_section not in section and section not in gold_section:
            continue
        label = f"{row_hit.get('fund_name') or ''} {row_hit.get('ticker') or ''}".lower()
        if fund and fund not in label:
            continue
        if phrase in _squash(row_hit.get("content") or ""):
            return True
    return False


def _fabricated(result: dict) -> int:
    facts = set(result.get("evidence_fact_ids") or [])
    passages = set(result.get("evidence_passage_ids") or [])
    count = 0
    for claim in result.get("claims") or []:
        for citation in claim.get("citations") or []:
            if citation.get("type") == "fact" and citation.get("fact_id") not in facts:
                count += 1
            if citation.get("type") == "passage" and citation.get("passage_id") not in passages:
                count += 1
    return count


def _write(rows: list[dict], outcomes: list[dict]) -> None:
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    route_rows = [item for item in outcomes if item["expected_route"] in {"number", "text", "mixed"}]
    number_rows = [item for item in outcomes if item["number_ok"] is not None]
    text_rows = [item for item in outcomes if item["text_ok"] is not None]
    decline_rows = [item for item in outcomes if item["behavior"] in {"decline", "decline_advice"}]
    answerable = [item for item in outcomes if item["behavior"] not in {"decline", "decline_advice"}]
    correct_rows = [item for item in outcomes if item["behavior"] == "correct"]
    confirm_rows = [item for item in outcomes if item["behavior"] == "confirm"]
    answered = sum(item["status"] == "answered" for item in outcomes)
    fallback = sum(item["status"] == "answered_fallback" for item in outcomes)
    lines = [
        "# Dev set",
        "",
        f"{len(outcomes)} questions from `{DEV.relative_to(ROOT)}`.",
        "",
        _rate("Router accuracy", sum(item["route_ok"] for item in route_rows), len(route_rows)),
        _rate("Number exact match", sum(bool(item["number_ok"]) for item in number_rows), len(number_rows)),
        _rate("Text hit@5", sum(bool(item["text_ok"]) for item in text_rows), len(text_rows)),
        _rate("Declines caught", sum(item["declined"] for item in decline_rows), len(decline_rows)),
        _rate("Answerable rows declined", sum(item["declined"] for item in answerable), len(answerable)),
        _rate("False premise corrected", sum(item["corrected"] for item in correct_rows), len(correct_rows)),
        _rate("Matching premise confirmed", sum(item["confirmed"] for item in confirm_rows), len(confirm_rows)),
        _rate("G4 passed", sum(item["g4"] for item in outcomes), len(outcomes)),
        "",
        f"G1 dropped claims: {sum(item['g1_dropped'] for item in outcomes)}.",
        f"G2 dropped claims: {sum(item['g2_dropped'] for item in outcomes)}.",
        f"Fabricated citations: {sum(item['fabricated'] for item in outcomes)}.",
        f"Answers: {answered} answered, {fallback} answered_fallback.",
        f"Latency median {_percentile([item['latency_ms'] for item in outcomes], 50)} ms, "
        f"p95 {_percentile([item['latency_ms'] for item in outcomes], 95)} ms.",
        "",
    ]
    REPORT.write_text("\n".join(lines), encoding="utf-8")
    with TABLE.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(outcomes[0].keys()) if outcomes else ["question"])
        writer.writeheader()
        writer.writerows(outcomes)


def _rate(label: str, hits: int, total: int) -> str:
    low, high = _wilson(hits, total)
    share = f"{hits / total:.1%}" if total else "—"
    return f"- {label}: {hits}/{total} ({share}), Wilson 95% [{low:.1%}, {high:.1%}]."


def _wilson(hits: int, total: int, z: float = 1.96) -> tuple[float, float]:
    if total <= 0:
        return 0.0, 0.0
    portion = hits / total
    denom = 1 + z * z / total
    center = (portion + z * z / (2 * total)) / denom
    margin = z * math.sqrt(portion * (1 - portion) / total + z * z / (4 * total * total)) / denom
    return max(0.0, center - margin), min(1.0, center + margin)


def _percentile(values: list[int], percent: int) -> int:
    if not values:
        return 0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, math.ceil(percent / 100 * len(ordered)) - 1))
    return ordered[index]


def _cell(row: dict, *names: str) -> str:
    folded = {key.lower(): value for key, value in row.items() if key}
    for name in names:
        value = folded.get(name.lower())
        if value:
            return str(value).strip()
    return ""


def _split(value: str) -> list[str]:
    if not value:
        return []
    return [part.strip() for part in value.replace("|", ";").split(";") if part.strip()]


def _squash(value: str) -> str:
    return " ".join(value.split()).lower()


if __name__ == "__main__":
    raise SystemExit(main())

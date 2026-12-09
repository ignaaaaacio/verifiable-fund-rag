"""Print why listed dev questions failed. Does not change scores or the test set.

Usage (from the repo root):
    python3 eval/diagnose_dev.py
"""

from __future__ import annotations

import csv
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_backend_env() -> None:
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

from sqlalchemy import text  # noqa: E402

from app.ask import (  # noqa: E402
    _evidence_prompt,
    _facts,
    _g3,
    _mark_rounded,
    _passages,
    _resolve_all,
    _text_for_g2,
    g4_check,
)
from app.config import get_settings  # noqa: E402
from app.db import get_engine  # noqa: E402
from app.gates import g2_check  # noqa: E402
from app.llm import LLMUnavailable, OpenAIClient  # noqa: E402
from app.prompts import load_prompt  # noqa: E402
from app.router import route_question  # noqa: E402

DEV = ROOT / "eval" / "fundqa_dev.csv"
# Rows the last dev run got wrong. Diagnosed before any pipeline change.
FAILING_IDS = {
    "FQ001",
    "FQ003",
    "FQ004",
    "FQ008",
    "FQ012",
    "FQ013",
    "FQ016",
    "FQ024",
    "FQ030",
    "FQ042",
    "FQ043",
    "FQ044",
    "FQ045",
}

TAGS = (
    "ExpensesOverAssets",
    "NetExpensesOverAssets",
    "ManagementFeesOverAssets",
    "DistributionAndService12b1FeesOverAssets",
    "FeeWaiverOrReimbursementOverAssets",
    "MaximumSalesChargeImposedOnPurchasesOverOfferingPrice",
    "MaximumCumulativeSalesChargeOverOfferingPrice",
    "MaximumDeferredSalesChargeOverOfferingPrice",
    "MaximumDeferredSalesChargeOverOther",
    "ExpenseBreakpointMinimumInvestmentRequiredAmount",
    "ExpenseExampleYear01",
    "ExpenseExampleYear03",
    "ExpenseExampleYear05",
    "ExpenseExampleYear10",
)


def main() -> int:
    settings = get_settings()
    print(f"OpenAI key configured: {'yes' if settings.openai_api_key else 'no'}", flush=True)
    print(f"model: {settings.llm_model}", flush=True)
    client = OpenAIClient()
    rows = _rows()
    engine = get_engine()
    with engine.connect() as conn:
        for row in rows:
            _one(conn, client, row)
            conn.rollback()
    return 0


def _rows() -> list[dict]:
    wanted = set(sys.argv[1:]) or FAILING_IDS
    found = []
    with DEV.open(newline="", encoding="utf-8-sig") as handle:
        for raw in csv.DictReader(handle):
            if (raw.get("id") or "").strip() in wanted:
                found.append(raw)
    return found


def _one(conn, client, row: dict) -> None:
    question = (row.get("question") or "").strip()
    print("\n" + "=" * 78)
    print(f"{row.get('id')}  {row.get('tickers')}  gold {row.get('gold_value_filed') or row.get('gold_phrase')}")
    print(question)
    decision = route_question(question, client)
    print(
        f"route {decision.route} source {decision.source} "
        f"templates {[metric.template for metric in decision.metrics]}"
    )
    if decision.stated_numbers:
        print(f"stated {decision.stated_numbers}")
    refs, uncovered = _resolve_all(question, decision, conn)
    print(
        "classes "
        + ", ".join(f"{ref.ticker} {ref.class_name} {ref.class_id}" for ref in refs)
        + (f" uncovered {uncovered}" if uncovered else "")
    )
    facts = _facts(conn, refs, decision) if refs else []
    passages = _passages(question, decision, refs, conn) if refs and decision.route in {"text", "mixed"} else []
    print("facts returned:")
    if not facts:
        print("  (none)")
    for fact in facts:
        print(
            f"  {fact.get('fact_id')} {fact.get('tag')} value={fact.get('value')} "
            f"dcml={fact.get('dcml')} class={fact.get('class_id')} "
            f"ticker={fact.get('ticker')} metrics={fact.get('metrics')} dims={fact.get('dims')}"
        )
    if passages:
        print("passages:")
        for hit in passages:
            print(
                f"  {hit.get('passage_id')} score={hit.get('score')} "
                f"section={hit.get('section')} fund={hit.get('fund_name')}"
            )
    print("filed rows for the resolved series:")
    for filed in _filed(conn, [ref.class_id for ref in refs]):
        print(
            f"  {filed['ticker']} {filed['class_name']} class={filed['class_id']} "
            f"{filed['tag']} value={filed['value']} dcml={filed['dcml']} dims={filed['dims']}"
        )
    passed, reason = g4_check(decision, facts, passages, get_settings().g4_min_score)
    print(f"g4 {'pass' if passed else 'fail'}: {reason}")
    if not passed:
        return
    try:
        generated = client.complete(
            name="answer",
            schema=_schema(),
            system=load_prompt("answer.txt"),
            user=_evidence_prompt(question, decision, facts, passages),
        )
    except LLMUnavailable as exc:
        print(f"model unavailable: {exc}")
        return
    claims = _mark_rounded(list(generated.data.get("claims") or []), facts)
    print(f"premise_check {generated.data.get('premise_check')}")
    print(f"declined_part {generated.data.get('declined_part')}")
    _gates(claims, facts, passages)


def _gates(claims: list[dict], facts: list[dict], passages: list[dict]) -> None:
    fact_ids = {int(fact["fact_id"]) for fact in facts if fact.get("fact_id") is not None}
    passage_ids = {int(row["passage_id"]) for row in passages if row.get("passage_id") is not None}
    by_id = {fact["fact_id"]: fact for fact in facts if fact.get("fact_id") is not None}
    rows = []
    eligible = []
    for index, claim in enumerate(claims):
        cited = [int(item) for item in claim.get("fact_ids") or []]
        passages_cited = [int(item) for item in claim.get("passage_ids") or []]
        g1 = "kept"
        if not cited and not passages_cited:
            g1 = "dropped: cites nothing"
        elif any(item not in fact_ids for item in cited) or any(item not in passage_ids for item in passages_cited):
            missing = [item for item in cited if item not in fact_ids]
            g1 = f"dropped: unknown ids {missing}"
        if g1 != "kept":
            g2 = "skipped"
        elif passages_cited and not cited:
            g2 = "skipped"
            eligible.append(claim)
        else:
            probe = {**claim, "cited_fact_ids": cited, "text": _text_for_g2(claim, passages)}
            ok, failed = g2_check([probe], list(by_id.values()))
            g2 = "kept" if ok else failed[0]["reasons"]
            if ok:
                eligible.append(claim)
        rows.append((index, claim, cited, g1, g2))
    kept, g3 = _g3(eligible, passages, OpenAIClient())
    kept_ids = {id(claim) for claim in kept}
    eligible_ids = {id(claim) for claim in eligible}
    reasons = {item.get("text"): item for item in g3.get("drops") or []}
    for index, claim, cited, g1, g2 in rows:
        if id(claim) in kept_ids:
            verdict, reason = "kept", ""
        elif id(claim) in eligible_ids:
            drop = reasons.get(claim.get("text") or "") or {}
            verdict = "dropped"
            reason = drop.get("reason") or drop.get("entailment") or ""
        else:
            verdict, reason = "skipped", ""
        print(f"claim {index} kind={claim.get('kind')} g1={g1} g2={g2} g3={verdict} reason={reason}")
        print(f"  text: {claim.get('text')}")
        print(f"  fact_ids: {cited}")


def _filed(conn, class_ids: list[str]) -> list[dict]:
    if not class_ids:
        return []
    rows = conn.execute(
        text(
            """
            SELECT sc.ticker, sc.name AS class_name, f.class_id, f.tag, f.value, f.dcml, f.dims
            FROM facts f
            JOIN filings fi ON fi.id = f.filing_id AND fi.is_current
            JOIN share_classes sc ON sc.series_id = f.series_id
            WHERE sc.class_id = ANY(:class_ids)
              AND (f.class_id = sc.class_id OR f.class_id IS NULL)
              AND f.tag = ANY(:tags)
            ORDER BY sc.ticker, f.class_id NULLS FIRST, f.tag, f.value
            """
        ),
        {"class_ids": class_ids, "tags": list(TAGS)},
    ).mappings()
    return [dict(row) for row in rows]


def _schema() -> dict:
    from app.ask import ANSWER_SCHEMA

    return ANSWER_SCHEMA


if __name__ == "__main__":
    raise SystemExit(main())

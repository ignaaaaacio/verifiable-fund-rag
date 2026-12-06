"""Route a question to number, text, or mixed. Falls back to keyword rules."""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass, field, replace
from decimal import Decimal
from pathlib import Path

from app.llm import LLMUnavailable
from app.prompts import PROMPT_VERSION, load_prompt
from app.templates import TEMPLATES

NUMBER_MARKERS = ("fee", "ratio", "return", "load", "cost", "%", "charge", "breakpoint", "waiver")
# These ask for prospectus prose. "what" alone does not; a metric word still routes to number.
TEXT_MARKERS = ("risk", "invest in", "strategy", "objective")
_QUESTION_WORDS = ("what", "how", "why")
_RECOMMEND = (
    "which is best",
    "which is better",
    "should i buy",
    "should i invest",
    "recommend",
    "which fund should",
)
_DEV = Path(__file__).resolve().parents[2] / "eval" / "fundqa_dev.csv"
_STATED = re.compile(
    r"\$(?P<dwhole>\d{1,3}(?:,\d{3})+|\d+)(?:\.(?P<dfrac>\d+))?"
    r"|(?P<pwhole>\d{1,3}(?:,\d{3})+|\d+)(?:\.(?P<pfrac>\d+))?\s*%"
)

ROUTER_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "route": {"type": "string", "enum": ["number", "text", "mixed"]},
        "fund_mentions": {"type": "array", "items": {"type": "string"}},
        "metrics": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "template": {"type": "string"},
                    "period": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                    "years": {"anyOf": [{"type": "integer"}, {"type": "null"}]},
                    "amount": {"anyOf": [{"type": "number"}, {"type": "null"}]},
                },
                "required": ["template", "period", "years", "amount"],
            },
        },
        "text_query": {"anyOf": [{"type": "string"}, {"type": "null"}]},
        "asks_recommendation": {"type": "boolean"},
        "stated_numbers": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "value": {"type": "string"},
                    "refers_to": {"type": "string"},
                },
                "required": ["value", "refers_to"],
            },
        },
    },
    "required": [
        "route",
        "fund_mentions",
        "metrics",
        "text_query",
        "asks_recommendation",
        "stated_numbers",
    ],
}


@dataclass(frozen=True)
class MetricRequest:
    template: str
    period: str | None = None
    years: int | None = None
    amount: Decimal | None = None


@dataclass(frozen=True)
class RouteDecision:
    route: str
    fund_mentions: list[str] = field(default_factory=list)
    metrics: list[MetricRequest] = field(default_factory=list)
    text_query: str | None = None
    asks_recommendation: bool = False
    stated_numbers: list[dict] = field(default_factory=list)
    source: str = "rules"
    prompt_version: str = PROMPT_VERSION
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency_ms: int = 0


def route_question(question: str, llm=None) -> RouteDecision:
    """Prefer the model. Keyword rules run when the model is absent or down."""
    if llm is not None:
        try:
            result = llm.complete(
                name="route",
                schema=ROUTER_SCHEMA,
                system=_system_prompt(),
                user=question,
            )
            return with_topic_metrics(
                question,
                replace(
                    _from_model(result.data),
                    prompt_tokens=result.prompt_tokens,
                    completion_tokens=result.completion_tokens,
                    latency_ms=result.latency_ms,
                ),
            )
        except LLMUnavailable:
            pass
    return route_by_rules(question)


def route_by_rules(question: str) -> RouteDecision:
    """A metric word routes to number. Mixed only when a prospectus topic is also asked."""
    lowered = (question or "").lower()
    number = any(marker in lowered for marker in NUMBER_MARKERS)
    text = any(marker in lowered for marker in TEXT_MARKERS)
    if number and text:
        route = "mixed"
    elif number:
        route = "number"
    elif text or any(word in lowered for word in _QUESTION_WORDS):
        route = "text"
    else:
        route = "number"
    metrics = _metrics_for(lowered) if route in {"number", "mixed"} else []
    return with_topic_metrics(
        question,
        RouteDecision(
        route=route,
        fund_mentions=[question.strip()] if question.strip() else [],
        metrics=metrics,
        text_query=question.strip() if route in {"text", "mixed"} and question.strip() else None,
        asks_recommendation=any(phrase in lowered for phrase in _RECOMMEND),
        stated_numbers=_stated(question or ""),
        source="rules",
        ),
    )


def few_shot_examples(path: Path | None = None, limit: int = 6) -> list[dict]:
    """Question and route pairs from the dev split only."""
    source = path or _DEV
    if not source.exists():
        return []
    examples = []
    with source.open(newline="", encoding="utf-8-sig") as handle:
        for row in csv.DictReader(handle):
            question = (row.get("question") or row.get("q") or "").strip()
            route = (row.get("expected_route") or row.get("route") or row.get("kind") or "").strip().lower()
            if question and route in {"number", "text", "mixed"}:
                examples.append({"question": question, "route": route})
            if len(examples) >= limit:
                break
    return examples


def _system_prompt() -> str:
    shots = few_shot_examples()
    rendered = "\n".join(f"- {shot['question']} → {shot['route']}" for shot in shots) or "(none)"
    names = ", ".join(sorted(TEMPLATES))
    return load_prompt("router.txt").format(templates=names, examples=rendered)


def _from_model(data: dict) -> RouteDecision:
    route = data.get("route") if data.get("route") in {"number", "text", "mixed"} else "mixed"
    metrics = []
    for item in data.get("metrics") or []:
        template = (item.get("template") or "").strip()
        if template not in TEMPLATES:
            continue
        amount = item.get("amount")
        years = item.get("years")
        metrics.append(
            MetricRequest(
                template=template,
                period=item.get("period") or None,
                years=int(years) if years is not None else None,
                amount=Decimal(str(amount)) if amount is not None else None,
            )
        )
    if route == "number" and not metrics:
        metrics = [MetricRequest("expense_ratio")]
    text_query = data.get("text_query") or None
    return RouteDecision(
        route=route,
        fund_mentions=[str(item) for item in data.get("fund_mentions") or [] if str(item).strip()],
        metrics=metrics,
        text_query=text_query,
        asks_recommendation=bool(data.get("asks_recommendation")),
        stated_numbers=list(data.get("stated_numbers") or []),
        source="llm",
    )


def with_topic_metrics(question: str, decision: RouteDecision) -> RouteDecision:
    """Add the template a waiver, load, 12b-1, breakpoint, or stated figure needs."""
    if decision.route not in {"number", "mixed"}:
        return decision
    lowered = (question or "").lower()
    names = {metric.template for metric in decision.metrics}
    extra: list[MetricRequest] = []

    def add(name: str) -> None:
        if name not in names:
            names.add(name)
            extra.append(MetricRequest(name))

    if "waiver" in lowered or "reimbursement" in lowered:
        add("fee_waiver")
        add("expense_ratio")
    if "12b-1" in lowered or "12b1" in lowered or "distribution and service" in lowered:
        add("distribution_12b1_fee")
    if "breakpoint" in lowered:
        add("breakpoint_threshold")
    elif any(phrase in lowered for phrase in ("front-end", "front end", "sales charge", "sales-charge")):
        add("max_front_load")
    if "management fee" in lowered:
        add("management_fee")
    if "expense ratio" in lowered or "operating expense" in lowered:
        add("expense_ratio")
    if re.search(r"\$\s*\d", question or "") and re.search(r"\b\d+\s*-?\s*years?\b", lowered):
        add("expense_example")
    if not extra:
        return decision
    return replace(decision, metrics=[*decision.metrics, *extra])


def _metrics_for(lowered: str) -> list[MetricRequest]:
    metrics = []
    if "return" in lowered:
        metrics.append(MetricRequest("avg_annual_return"))
    if "12b-1" in lowered or "12b1" in lowered:
        metrics.append(MetricRequest("distribution_12b1_fee"))
    elif "breakpoint" in lowered:
        metrics.append(MetricRequest("breakpoint_threshold"))
    elif "waiver" in lowered or "reimbursement" in lowered:
        metrics.append(MetricRequest("fee_waiver"))
        metrics.append(MetricRequest("expense_ratio"))
    elif any(phrase in lowered for phrase in ("front-end", "front end", "sales charge", "sales-charge")):
        metrics.append(MetricRequest("max_front_load"))
    if any(marker in lowered for marker in ("ratio", "%")) or (
        "fee" in lowered and "12b-1" not in lowered and "12b1" not in lowered
    ):
        if not any(metric.template == "expense_ratio" for metric in metrics):
            metrics.append(MetricRequest("expense_ratio"))
    if "management fee" in lowered and not any(metric.template == "management_fee" for metric in metrics):
        metrics.append(MetricRequest("management_fee"))
    if "load" in lowered and not any(metric.template == "max_front_load" for metric in metrics):
        metrics.append(MetricRequest("max_front_load"))
    if "cost" in lowered:
        amount = _dollar(lowered)
        years = _years(lowered)
        if amount is not None and amount != Decimal(10000):
            metrics.append(MetricRequest("cost_at_amount", years=years or 10, amount=amount))
        else:
            metrics.append(MetricRequest("expense_example"))
    if not metrics:
        metrics.append(MetricRequest("expense_ratio"))
    return metrics


def _dollar(text: str) -> Decimal | None:
    match = re.search(r"\$(\d{1,3}(?:,\d{3})+|\d+)", text)
    if not match:
        return None
    return Decimal(match.group(1).replace(",", ""))


def _years(text: str) -> int | None:
    match = re.search(r"\b(\d+)\s*-?\s*years?\b", text)
    if not match:
        return None
    return int(match.group(1))


def _stated(question: str) -> list[dict]:
    found = []
    for match in _STATED.finditer(question):
        found.append({"value": match.group(0), "refers_to": "stated in the question"})
    return found

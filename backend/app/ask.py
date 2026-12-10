"""Answer one question: route, evidence, G4, generation, then gates G1, G2, and G3."""

from __future__ import annotations

import json
import re
import time
from dataclasses import replace
from decimal import Decimal, ROUND_HALF_UP

from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import SQLAlchemyError

from app.config import get_settings
from app.costs import dcml_is_finer_than_four
from app.gates import extract_numbers, g2_check
from app.nli import clean_hypothesis, entailment_batch, prefix_premise, premise_windows, sentences
from app.llm import LLMUnavailable, OpenAIClient, reasoning_label
from app.prompts import PROMPT_VERSION, load_prompt
from app.resolve import STOP, ShareClassRef, _class_kinds, named_tickers, resolve
from app.router import MetricRequest, RouteDecision, route_question
from app.search import hybrid_search
from app.templates import execute_template

ANSWER_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "claims": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "text": {"type": "string"},
                    "fact_ids": {"type": "array", "items": {"type": "integer"}},
                    "passage_ids": {"type": "array", "items": {"type": "integer"}},
                    "kind": {
                        "type": "string",
                        "enum": ["fact", "text", "computed", "correction", "confirmation"],
                    },
                },
                "required": ["text", "fact_ids", "passage_ids", "kind"],
            },
        },
        "premise_check": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "false_premise": {"type": "boolean"},
                "stated": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                "correct_fact_id": {"anyOf": [{"type": "integer"}, {"type": "null"}]},
            },
            "required": ["false_premise", "stated", "correct_fact_id"],
        },
        "declined_part": {"anyOf": [{"type": "string"}, {"type": "null"}]},
    },
    "required": ["claims", "premise_check", "declined_part"],
}


G3_JUDGE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "verdicts": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "claim_index": {"type": "integer"},
                    "supported": {"type": "boolean"},
                    "reason": {"type": "string"},
                },
                "required": ["claim_index", "supported", "reason"],
            },
        }
    },
    "required": ["verdicts"],
}


def answer_question(question: str, conn: Connection | None = None, llm=None) -> dict:
    """Run the pipeline. A missing client uses OpenAI, which falls back when it is down."""
    started = time.perf_counter()
    client = llm if llm is not None else OpenAIClient()
    own_connection = conn is None
    if own_connection:
        from app.db import get_engine

        conn = get_engine().connect()
    try:
        result = _run(question, conn, client, started)
        _persist(conn, question, result)
        conn.commit()
        return result
    finally:
        if own_connection:
            conn.close()


def finish(
    question: str,
    decision: RouteDecision,
    facts: list[dict],
    passages: list[dict],
    llm=None,
    min_score: float | None = None,
    uncovered: list[str] | None = None,
) -> dict:
    """Gates and generation once evidence has already been fetched. Tests call this directly."""
    threshold = get_settings().g4_min_score if min_score is None else min_score
    timings = {"route": 0, "resolve": 0, "evidence": 0, "g4": 0, "generate": 0, "gates": 0}
    if uncovered:
        return _insufficient(decision, "fund not covered", facts, passages, timings, threshold)
    passed, reason = g4_check(decision, facts, passages, threshold)
    timings["g4"] = 0
    if not passed:
        return _insufficient(decision, reason, facts, passages, timings, threshold)
    model = "fallback"
    tokens = {"prompt": 0, "completion": 0}
    declined = None
    try:
        if llm is None:
            raise LLMUnavailable("no client")
        started = time.perf_counter()
        generated = llm.complete(
            name="answer",
            schema=ANSWER_SCHEMA,
            system=load_prompt("answer.txt"),
            user=_evidence_prompt(question, decision, facts, passages),
        )
        timings["generate"] = int((time.perf_counter() - started) * 1000)
        claims = list(generated.data.get("claims") or [])
        declined = generated.data.get("declined_part")
        model = generated.model
        tokens = {"prompt": generated.prompt_tokens, "completion": generated.completion_tokens}
        status = "answered"
    except LLMUnavailable:
        timings["generate"] = 0
        if decision.route == "text":
            return _insufficient(decision, "model unavailable", facts, passages, timings, threshold)
        claims = fallback_claims(decision.route, facts, passages)
        declined = "This does not recommend a fund." if decision.asks_recommendation else None
        status = "answered_fallback"
    claims = _mark_rounded(claims, facts)
    claims = premise_claims(question, facts) + _waiver_claim(question, facts) + claims
    if decision.route == "mixed" and reason != "pass" and not declined:
        declined = _gap_note(reason)
    gate_started = time.perf_counter()
    gated = apply_gates(claims, facts, passages, llm) if status == "answered" else _accept_fallback(claims)
    timings["gates"] = int((time.perf_counter() - gate_started) * 1000)
    if status == "answered" and gated["removed"]:
        blocked = _insufficient(decision, gated["removed"], facts, passages, timings, threshold, model=model)
        blocked["gates"]["g1"] = gated["gates"]["g1"]
        blocked["gates"]["g2"] = gated["gates"]["g2"]
        blocked["gates"]["g3"] = gated["gates"]["g3"]
        blocked["gates"]["g4"] = {"pass": True, "reason": "pass"}
        return blocked
    answer_claims = gated["claims"]
    if decision.asks_recommendation:
        status = "declined"
    return _pack(
        status=status,
        decision=decision,
        claims=answer_claims,
        facts=facts,
        passages=passages,
        gates=gated["gates"],
        timings=timings,
        model=model,
        declined=declined,
        tokens=tokens,
        g4_reason=reason,
    )


def g4_check(decision: RouteDecision, facts: list[dict], passages: list[dict], min_score: float) -> tuple[bool, str]:
    """Number routes need a fact for every metric. Text routes need a strong passage.

    A mixed question passes when either side has evidence. The missing side is
    named in the reason and later put in declined_part.
    """
    number_gap = _number_gap(decision, facts)
    text_gap = _text_gap(decision, passages, min_score)
    if decision.route == "mixed":
        if number_gap and text_gap:
            return False, number_gap
        if number_gap or text_gap:
            return True, number_gap or text_gap or "pass"
        return True, "pass"
    if decision.route == "number":
        return (number_gap is None, number_gap or "pass")
    return (text_gap is None, text_gap or "pass")


def _number_gap(decision: RouteDecision, facts: list[dict]) -> str | None:
    if decision.route not in {"number", "mixed"}:
        return None
    if not decision.metrics:
        return "no metric requested"
    covered = set()
    for fact in facts:
        covered.update(fact.get("metrics") or [])
    for metric in decision.metrics:
        if metric.template not in covered:
            return f"no fact for {metric.template}"
    return None


def _text_gap(decision: RouteDecision, passages: list[dict], min_score: float) -> str | None:
    if decision.route not in {"text", "mixed"}:
        return None
    if not passages or float(passages[0].get("score") or 0) < min_score:
        return f"no passage scored at least {min_score}"
    return None


def _gap_note(reason: str) -> str:
    if "passage" in reason:
        return "Not answered from the prospectus text."
    return "Not answered from a filed figure."


def citation_lock(claims: list[dict], fact_ids: set[int], passage_ids: set[int]) -> tuple[list[dict], int]:
    """Drop a claim that cites anything outside the evidence, or cites nothing."""
    kept = []
    dropped = 0
    for claim in claims:
        facts = [int(item) for item in claim.get("fact_ids") or []]
        passages = [int(item) for item in claim.get("passage_ids") or []]
        if not facts and not passages:
            dropped += 1
            continue
        if any(item not in fact_ids for item in facts) or any(item not in passage_ids for item in passages):
            dropped += 1
            continue
        kept.append(claim)
    return kept, dropped


def apply_gates(claims: list[dict], facts: list[dict], passages: list[dict], llm=None) -> dict:
    """G1, then G2, then G3. The removal rule can void the whole answer."""
    fact_ids = {int(fact["fact_id"]) for fact in facts if fact.get("fact_id") is not None}
    passage_ids = {int(row["passage_id"]) for row in passages if row.get("passage_id") is not None}
    after_g1, g1_dropped = citation_lock(claims, fact_ids, passage_ids)
    g2_dropped = 0
    after_g2 = []
    missing = []
    by_id = {fact["fact_id"]: fact for fact in facts if fact.get("fact_id") is not None}
    for claim in after_g1:
        # "The evidence does not state X" is not an answer, even when it cites a fact.
        if _says_evidence_is_missing(claim.get("text") or ""):
            missing.append(claim)
            continue
        # Passage-only claims are checked by G3. A number in that prose is not a filed fact.
        if claim.get("passage_ids") and not claim.get("fact_ids"):
            after_g2.append(claim)
            continue
        probe = {**claim, "cited_fact_ids": [int(item) for item in claim.get("fact_ids") or []]}
        probe["text"] = _text_for_g2(claim, passages)
        passed, _failed = g2_check([probe], list(by_id.values()))
        if passed:
            after_g2.append(claim)
        else:
            g2_dropped += 1
    kept, g3 = _g3(after_g2, passages, llm)
    if missing:
        g3 = {
            **g3,
            "dropped": int(g3.get("dropped") or 0) + len(missing),
            "drops": [
                *(g3.get("drops") or []),
                *[
                    {"text": claim.get("text") or "", "reason": "the claim says the evidence is missing"}
                    for claim in missing
                ],
            ],
        }
    removed = removal_reason(claims, kept)
    return {
        "claims": [] if removed else kept,
        "removed": removed,
        "gates": {
            "g1": {"kept": len(after_g1), "dropped": g1_dropped},
            "g2": {"kept": len(after_g2), "dropped": g2_dropped},
            "g3": g3,
            "g4": {"pass": True, "reason": "pass"},
        },
    }


_MAX_G3_PAIRS = 60
_G3_JUDGE_TIMEOUT = 8.0


def _says_evidence_is_missing(text: str) -> bool:
    """A claim that says the filing does not contain the answer is not support."""
    return re.search(
        r"\b(?:does not|doesn't|do not|don't|cannot|can't)\s+"
        r"(?:state|say|show|include|provide|contain|disclose)\b"
        r"|\bnot (?:stated|shown|disclosed)\b"
        r"|\binsufficient evidence\b",
        text or "",
        flags=re.IGNORECASE,
    ) is not None


def _g3_mode(settings) -> str:
    """G3_ENABLED=false is off. Otherwise the mode is llm, nli, or off."""
    if not getattr(settings, "g3_enabled", True):
        return "off"
    mode = getattr(settings, "g3_mode", "llm")
    if mode not in {"llm", "nli", "off"}:
        return "off"
    return mode


def _g3(claims: list[dict], passages: list[dict], llm=None) -> tuple[list[dict], dict]:
    """Drop a passage claim the selected G3 mode does not support. Fact claims are skipped."""
    mode = _g3_mode(get_settings())
    if mode == "off":
        return claims, _g3_idle(len(claims))
    if mode == "nli":
        return _g3_nli(claims, passages)
    return _g3_llm(claims, passages, llm)


def _g3_nli(claims: list[dict], passages: list[dict]) -> tuple[list[dict], dict]:
    """Drop a passage claim the cited windows do not entail."""
    by_id = {int(row["passage_id"]): row for row in passages if row.get("passage_id") is not None}
    whole_jobs: list[tuple] = []
    sentence_jobs: list[tuple] = []
    sentence_count: dict[int, int] = {}
    cited_indexes: set[int] = set()
    for index, claim in enumerate(claims):
        cited = [int(item) for item in claim.get("passage_ids") or []]
        if not cited:
            continue
        cited_indexes.add(index)
        hypothesis = clean_hypothesis(claim.get("text") or "")
        windows = _premise_windows(cited, by_id)
        for window in windows:
            whole_jobs.append((index, "whole", window, hypothesis))
        parts = sentences(hypothesis)
        if len(parts) > 1:
            sentence_count[index] = len(parts)
            for part_index, part in enumerate(parts):
                for window in windows:
                    sentence_jobs.append((index, part_index, window, part))
    jobs = (whole_jobs + sentence_jobs)[:_MAX_G3_PAIRS]
    started = time.perf_counter()
    scores = entailment_batch([(window, hypothesis) for _index, _kind, window, hypothesis in jobs]) if jobs else []
    elapsed = int((time.perf_counter() - started) * 1000)
    whole_best: dict[int, float] = {}
    part_best: dict[tuple[int, int], float] = {}
    for (index, kind, _window, _hypothesis), score in zip(jobs, scores):
        if kind == "whole":
            whole_best[index] = max(score, whole_best.get(index, 0.0))
        else:
            part_best[(index, kind)] = max(score, part_best.get((index, kind), 0.0))
    threshold = float(get_settings().g3_min_entailment)
    kept = []
    drops = []
    for index, claim in enumerate(claims):
        if index not in cited_indexes:
            kept.append(claim)
            continue
        whole = whole_best.get(index, 0.0)
        if whole >= threshold or _sentences_entailed(index, sentence_count.get(index, 0), part_best, threshold):
            kept.append(claim)
            continue
        drops.append({"text": claim.get("text") or "", "entailment": whole})
    return kept, {
        "kept": len(kept),
        "dropped": len(drops),
        "pass": not drops,
        "drops": drops,
        "ms": elapsed,
    }


def _g3_llm(claims: list[dict], passages: list[dict], llm) -> tuple[list[dict], dict]:
    """One judge call. A passage claim without a supported verdict is dropped."""
    cited = [(index, claim) for index, claim in enumerate(claims) if claim.get("passage_ids")]
    if not cited:
        return claims, _g3_idle(len(claims))
    started = time.perf_counter()
    verdicts = None
    try:
        if llm is None:
            raise LLMUnavailable("no client")
        result = llm.complete(
            name="g3_judge",
            schema=G3_JUDGE_SCHEMA,
            system=load_prompt("g3_judge.txt"),
            user=_judge_user(cited, passages),
            timeout=_G3_JUDGE_TIMEOUT,
            attempts=1,
        )
        raw = result.data.get("verdicts") if isinstance(result.data, dict) else None
        if not isinstance(raw, list):
            raise LLMUnavailable("bad verdicts")
        verdicts = raw
    except Exception:
        verdicts = None
    elapsed = int((time.perf_counter() - started) * 1000)
    reasons = _judge_reasons(cited, verdicts)
    kept = []
    drops = []
    for index, claim in enumerate(claims):
        if index not in reasons:
            kept.append(claim)
            continue
        drops.append({"text": claim.get("text") or "", "reason": reasons[index]})
    return kept, {
        "kept": len(kept),
        "dropped": len(drops),
        "pass": not drops,
        "drops": drops,
        "ms": elapsed,
    }


def _judge_user(cited: list[tuple[int, dict]], passages: list[dict]) -> str:
    """The claim and its cited passages. No question, facts, or answer prompt."""
    by_id = {int(row["passage_id"]): row for row in passages if row.get("passage_id") is not None}
    blocks = []
    for index, claim in cited:
        lines = [f"Claim {index}:", claim.get("text") or ""]
        for passage_id in claim.get("passage_ids") or []:
            row = by_id.get(int(passage_id)) or {}
            name = " ".join(str(row.get("fund_name") or "").split())
            ticker = " ".join(str(row.get("ticker") or "").split())
            lines.append(f"This passage is from the prospectus of {name}{f' ({ticker})' if ticker else ''}.")
            lines.append(row.get("content") or "")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def _judge_reasons(cited: list[tuple[int, dict]], verdicts: list | None) -> dict[int, str]:
    """Reasons for the passage claims the judge did not support. Empty when a call failed."""
    if verdicts is None:
        return {index: "judge unavailable" for index, _claim in cited}
    grouped: dict[int, list[dict]] = {}
    for item in verdicts:
        if not isinstance(item, dict):
            continue
        try:
            index = int(item.get("claim_index"))
        except (TypeError, ValueError):
            continue
        grouped.setdefault(index, []).append(item)
    reasons = {}
    for index, _claim in cited:
        items = grouped.get(index) or []
        if items and all(item.get("supported") is True for item in items):
            continue
        reason = ""
        for item in items:
            if item.get("supported") is not True and item.get("reason"):
                reason = str(item["reason"])
                break
        reasons[index] = reason or "unsupported"
    return reasons


def _premise_windows(cited: list[int], by_id: dict[int, dict]) -> list[str]:
    windows = []
    for passage_id in cited:
        row = by_id.get(passage_id) or {}
        for window in premise_windows(row.get("content") or ""):
            windows.append(prefix_premise(window, row.get("fund_name")))
    return windows


def _sentences_entailed(index: int, count: int, part_best: dict[tuple[int, int], float], threshold: float) -> bool:
    """True when every sentence of a multi-sentence claim is entailed on its own."""
    if count < 2:
        return False
    scores = []
    for part_index in range(count):
        if (index, part_index) not in part_best:
            return False
        scores.append(part_best[(index, part_index)])
    return all(score >= threshold for score in scores)


def _g3_idle(kept: int) -> dict:
    return {"kept": kept, "dropped": 0, "pass": True, "drops": []}


def removal_reason(original: list[dict], kept: list[dict]) -> str | None:
    """The first claim failing, or fewer than half the claims surviving, blocks the answer."""
    if not original:
        return "no claims"
    kept_ids = {id(claim) for claim in kept}
    if id(original[0]) not in kept_ids:
        return "the first claim failed"
    if len(kept) * 2 < len(original):
        return "fewer than half the claims passed"
    return None


def fallback_claims(route: str, facts: list[dict], passages: list[dict]) -> list[dict]:
    """Number routes become a cited table. Text routes become the top three excerpts."""
    claims = []
    if route in {"number", "mixed"}:
        seen_cost: set[tuple] = set()
        for fact in facts:
            if fact.get("fact_id") is None:
                continue
            computation = fact.get("computation")
            if computation:
                key = tuple(int(item) for item in computation["fact_ids"])
                if key not in seen_cost:
                    seen_cost.add(key)
                    claims.append(
                        {
                            "text": computation["text"],
                            "fact_ids": list(key),
                            "passage_ids": [],
                            "kind": "computed",
                        }
                    )
            if fact.get("metrics") == ["cost_at_amount"]:
                continue
            claims.append(
                {
                    "text": _fact_line(fact),
                    "fact_ids": [int(fact["fact_id"])],
                    "passage_ids": [],
                    "kind": "fact",
                }
            )
    if route in {"text", "mixed"}:
        for row in passages[:3]:
            claims.append(
                {
                    "text": f"{row.get('section')}: {_snippet(row.get('content') or '')}",
                    "fact_ids": [],
                    "passage_ids": [int(row["passage_id"])],
                    "kind": "text",
                }
            )
    return claims


def class_over_series(facts: list[dict]) -> list[dict]:
    """Drop a series-level row when the same tag is filed on the share class."""
    class_tags = {fact.get("tag") for fact in facts if fact.get("class_id")}
    return [fact for fact in facts if fact.get("class_id") or fact.get("tag") not in class_tags]


def premise_claims(question: str, facts: list[dict]) -> list[dict]:
    """Correct or confirm each figure the user stated, from the filed fact of that kind."""
    claims = []
    for figure in _stated_figures(question):
        fact = _fact_for_figure(figure, facts)
        if fact is None:
            continue
        shown = format_value(fact)
        if _matches_filed(figure.value, fact):
            text = f"The filing confirms {figure.label} of {shown}."
            kind = "confirmation"
        else:
            text = f"The filing shows {figure.label} of {shown}, not {figure.raw}."
            kind = "correction"
        claims.append(
            {
                "text": text,
                "fact_ids": [int(fact["fact_id"])],
                "passage_ids": [],
                "kind": kind,
            }
        )
    return claims


def _waiver_claim(question: str, facts: list[dict]) -> list[dict]:
    """Cite the filed waiver and the net and gross ratios. The model must not invent the difference."""
    lowered = (question or "").lower()
    if "waiver" not in lowered and "reimbursement" not in lowered:
        return []
    by_tag: dict[str, dict] = {}
    for fact in facts:
        tag = fact.get("tag")
        if tag and fact.get("fact_id") is not None and tag not in by_tag:
            by_tag[tag] = fact
    waiver = by_tag.get("FeeWaiverOrReimbursementOverAssets")
    if waiver is None:
        return []
    parts = []
    fact_ids = []
    net = by_tag.get("NetExpensesOverAssets")
    gross = by_tag.get("ExpensesOverAssets")
    if net is not None:
        parts.append(f"the net expense ratio is {format_value(net)}")
        fact_ids.append(int(net["fact_id"]))
    parts.append(f"the waiver is {format_value(waiver)}")
    fact_ids.append(int(waiver["fact_id"]))
    if gross is not None:
        parts.append(f"the gross expense ratio is {format_value(gross)}")
        fact_ids.append(int(gross["fact_id"]))
    return [
        {
            "text": "The filing shows " + ", ".join(parts) + ".",
            "fact_ids": fact_ids,
            "passage_ids": [],
            "kind": "fact",
        }
    ]


class _Stated:
    def __init__(self, raw: str, value: Decimal, tag: str, label: str) -> None:
        self.raw = raw
        self.value = value
        self.tag = tag
        self.label = label


_DOLLAR = re.compile(r"\$(?P<whole>\d{1,3}(?:,\d{3})+|\d+)(?:\.(?P<frac>\d+))?")
_PERCENT = re.compile(r"(?P<whole>\d{1,3}(?:,\d{3})+|\d+)(?:\.(?P<frac>\d+))?\s*%")
_EXAMPLE_TAG = {
    1: "ExpenseExampleYear01",
    3: "ExpenseExampleYear03",
    5: "ExpenseExampleYear05",
    10: "ExpenseExampleYear10",
}


_ASSUMPTION = re.compile(r"\b(investments?|invested|invest|hypothetical|assuming)\b", re.IGNORECASE)
_RETURN = re.compile(r"\breturns?\b", re.IGNORECASE)


def _near(text: str, match: re.Match, pattern: re.Pattern) -> bool:
    window = text[max(0, match.start() - 24) : match.end() + 24]
    return pattern.search(window) is not None


def _assumed_amount(question: str, match: re.Match) -> bool:
    """$10,000 in "a $10,000 investment" is the example's assumption, not a claimed cost."""
    return _near(question, match, _ASSUMPTION)


def _assumed_return(question: str, match: re.Match) -> bool:
    """5% in an expense-example question is the example's return assumption."""
    lowered = (question or "").lower()
    if "expense example" not in lowered and "prospectus example" not in lowered:
        return False
    if "assum" not in lowered and "annual return" not in lowered:
        return False
    return _near(question, match, _RETURN)


def _stated_figures(question: str) -> list[_Stated]:
    figures = []
    for match in _DOLLAR.finditer(question or ""):
        if _assumed_amount(question, match):
            continue
        sentence = _sentence(question, match.start(), match.end())
        years = _horizon(sentence)
        tag = _EXAMPLE_TAG.get(years or 10, "ExpenseExampleYear10")
        label = f"{years or 10}-year expense example"
        figures.append(_Stated(match.group(0), _amount(match), tag, label))
    for match in _PERCENT.finditer(question or ""):
        if _assumed_return(question, match):
            continue
        sentence = _sentence(question, match.start(), match.end())
        tag, label = _percent_kind(sentence)
        if not tag:
            continue
        figures.append(_Stated(match.group(0).strip(), _amount(match) / Decimal(100), tag, label))
    return figures


def _sentence(text: str, start_at: int, end_at: int) -> str:
    start = max(text.rfind(mark, 0, start_at) for mark in ".?!")
    end = len(text)
    for mark in ".?!":
        found = text.find(mark, end_at)
        if found != -1:
            end = min(end, found)
    return text[start + 1 : end]


def _horizon(sentence: str) -> int | None:
    match = re.search(r"\b(1|3|5|10)\s*-?\s*years?\b", sentence.lower())
    if not match:
        return None
    return int(match.group(1))


def _percent_kind(sentence: str) -> tuple[str, str]:
    text = sentence.lower()
    if "management fee" in text:
        return "ManagementFeesOverAssets", "management fee"
    if "12b-1" in text or "12b1" in text or "distribution and service" in text:
        return "DistributionAndService12b1FeesOverAssets", "12b-1 fee"
    if "front-end" in text or "front end" in text or "sales charge" in text:
        return "MaximumSalesChargeImposedOnPurchasesOverOfferingPrice", "front-end sales charge"
    if "net expense" in text:
        return "NetExpensesOverAssets", "net expense ratio"
    if "expense" in text or "operating" in text:
        return "ExpensesOverAssets", "expense ratio"
    return "", ""


def _amount(match: re.Match) -> Decimal:
    whole = match.group("whole").replace(",", "")
    frac = match.group("frac")
    if frac:
        return Decimal(f"{whole}.{frac}")
    return Decimal(whole)


def _fact_for_figure(figure: _Stated, facts: list[dict]) -> dict | None:
    rows = [fact for fact in facts if fact.get("tag") == figure.tag and fact.get("fact_id") is not None]
    classed = [fact for fact in rows if fact.get("class_id")]
    chosen = classed or rows
    return chosen[0] if chosen else None


def _matches_filed(stated: Decimal, fact: dict) -> bool:
    filed = Decimal(fact["value"])
    dcml = fact.get("dcml")
    if dcml is None:
        return stated == filed
    places = int(dcml)
    if places < 0 or places >= 32767:
        return stated == filed
    quant = Decimal(1).scaleb(-places)
    return filed.quantize(quant, rounding=ROUND_HALF_UP) == stated.quantize(quant, rounding=ROUND_HALF_UP)


def format_value(fact: dict) -> str:
    """Show a fact the way the filing presents it, such as 0.58% or $1,259."""
    value = Decimal(fact["value"])
    unit = (fact.get("unit") or "").lower()
    tag = fact.get("tag") or ""
    if tag == "cost_at_amount" or unit == "usd" or "example" in tag.lower():
        rendered = f"${int(value):,}" if value == value.to_integral_value() else f"${value:,.2f}"
    elif unit in {"pure", ""} and abs(value) <= 1:
        places = max(0, _scale(value) - 2)
        shown = (value * 100).quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)
        rendered = f"{format(shown, 'f')}%"
    else:
        rendered = format(value, "f")
    if dcml_is_finer_than_four(fact.get("dcml")):
        return f"{rendered}{_ROUNDED}"
    return rendered


_ROUNDED = " (rounded in the SEC data)"


def _mark_rounded(claims: list[dict], facts: list[dict]) -> list[dict]:
    """Keep the rounding note on a cited value the model wrote without it."""
    by_id = {int(fact["fact_id"]): fact for fact in facts if fact.get("fact_id") is not None}
    marked = []
    for claim in claims:
        text = claim.get("text") or ""
        for fact_id in claim.get("fact_ids") or []:
            fact = by_id.get(int(fact_id))
            if fact is None or not dcml_is_finer_than_four(fact.get("dcml")):
                continue
            shown = format_value(fact)
            bare = shown.removesuffix(_ROUNDED)
            if bare and f"{bare}{_ROUNDED}" not in text and bare in text:
                text = text.replace(bare, shown, 1)
        marked.append({**claim, "text": text})
    return marked


def _run(question: str, conn: Connection, llm, started: float) -> dict:
    route_started = time.perf_counter()
    decision = route_question(question, llm)
    route_ms = int((time.perf_counter() - route_started) * 1000)
    resolve_started = time.perf_counter()
    refs, uncovered = _resolve_all(question, decision, conn)
    resolve_ms = int((time.perf_counter() - resolve_started) * 1000)
    evidence_started = time.perf_counter()
    facts: list[dict] = []
    passages: list[dict] = []
    if refs and not uncovered:
        if decision.route in {"number", "mixed"} or decision.asks_recommendation:
            facts = _facts(conn, refs, _with_recommendation_metrics(decision))
        if decision.route in {"text", "mixed"}:
            passages = _passages(question, decision, refs, conn)
    evidence_ms = int((time.perf_counter() - evidence_started) * 1000)
    result = finish(
        question,
        decision,
        facts,
        passages,
        llm,
        uncovered=uncovered or ([] if refs else ["fund not covered"]),
    )
    result["tokens"]["prompt"] += decision.prompt_tokens
    result["tokens"]["completion"] += decision.completion_tokens
    result["timings_ms"]["route"] = route_ms
    result["timings_ms"]["resolve"] = resolve_ms
    result["timings_ms"]["evidence"] = evidence_ms
    result["timings_ms"]["total"] = int((time.perf_counter() - started) * 1000)
    result["reasoning_effort"] = reasoning_label()
    return result


def _resolve_all(question: str, decision: RouteDecision, conn: Connection) -> tuple[list[ShareClassRef], list[str]]:
    # A ticker pins the share class. "Class R6" must not add every R6 fund beside it.
    pinned = named_tickers(question, conn)
    if pinned:
        return pinned, []
    mentions = decision.fund_mentions or [question]
    # "Class A" or "Class R6" alone is not a fund. Keep mentions that name one.
    named = [mention for mention in mentions if _names_a_fund(mention)]
    if not named and question.strip():
        named = [question]
    kinds = _class_kinds(question)
    refs: list[ShareClassRef] = []
    uncovered = []
    seen: set[str] = set()
    for mention in named:
        probe = mention
        if kinds and not _class_kinds(mention):
            probe = f"{mention} {' '.join(sorted(kinds))}"
        found = resolve(probe, conn)
        if not found:
            if _names_a_fund(mention):
                uncovered.append(mention)
            continue
        for ref in found:
            if ref.class_id not in seen:
                seen.add(ref.class_id)
                refs.append(ref)
    if not refs and not uncovered:
        return [], [question]
    return refs, uncovered


def _with_recommendation_metrics(decision: RouteDecision) -> RouteDecision:
    """A recommendation still shows the named funds' expense ratios."""
    if decision.metrics or not decision.asks_recommendation:
        return decision
    return replace(decision, metrics=[MetricRequest("expense_ratio")])


def _text_for_g2(claim: dict, passages: list[dict]) -> str:
    """Drop passage quotes, and the user's contradicted figure, before G2."""
    text = _without_passage_numbers(claim, passages)
    if claim.get("kind") == "correction" and ", not " in text:
        text = text.rsplit(", not ", 1)[0].rstrip() + "."
    return text


def _without_passage_numbers(claim: dict, passages: list[dict]) -> str:
    """Numbers copied from a cited passage are not checked against the fact table."""
    text = claim.get("text") or ""
    cited = {int(item) for item in claim.get("passage_ids") or []}
    source = " ".join(
        row.get("content") or ""
        for row in passages
        if row.get("passage_id") is not None and int(row["passage_id"]) in cited
    )
    if not source:
        return text
    flat = " ".join(source.split()).lower()
    numbers, _years = extract_numbers(text)
    for number in numbers:
        raw = number.raw.lower()
        if raw in flat or raw.replace(" ", "") in flat.replace(" ", ""):
            text = text.replace(number.raw, " ")
    return text


def _objective_only(text: str) -> bool:
    """An objective question should not be answered from the risk or strategy text."""
    lowered = (text or "").lower()
    if not re.search(r"\bobjectives?\b", lowered):
        return False
    return not re.search(r"\b(risks?|invest|invests|investing|strategy|strategies)\b", lowered)


_CLASS_TOKEN = {"r6", "f2", "f3", "529", "529a", "admiral", "investor", "institutional"}


def _names_a_fund(mention: str) -> bool:
    for word in re.findall(r"[A-Za-z0-9]+", mention or ""):
        token = word.lower()
        if token in STOP or token.isdigit() or token in _CLASS_TOKEN or len(token) == 1:
            continue
        return True
    return False


def _facts(conn: Connection, refs: list[ShareClassRef], decision: RouteDecision) -> list[dict]:
    by_class = {ref.class_id: ref for ref in refs}
    collected: dict[int, dict] = {}
    class_ids = list(by_class)
    for metric in decision.metrics:
        targets = [class_ids] if metric.template == "compare_classes_metric" else [[class_id] for class_id in class_ids]
        for group in targets:
            try:
                rows = execute_template(
                    conn,
                    metric.template,
                    class_id=group[0],
                    class_ids=group,
                    period=metric.period,
                    amount=metric.amount,
                    years=metric.years,
                )
            except (ValueError, KeyError, SQLAlchemyError):
                rows = []
            for row in rows:
                ref = by_class.get(row.get("class_id") or group[0])
                if row.get("tag") == "cost_at_amount":
                    _absorb_cost(collected, row, metric.template, ref)
                    continue
                _keep_fact(collected, row, metric.template, ref)
    return class_over_series(list(collected.values()))


def _keep_fact(collected: dict, row: dict, template: str, ref: ShareClassRef | None) -> None:
    fact_id = row.get("fact_id")
    if fact_id is None or row.get("value") is None:
        return
    fact_id = int(fact_id)
    existing = collected.get(fact_id)
    if existing is None:
        fact = dict(row)
        fact["fact_id"] = fact_id
        fact["metrics"] = [template]
        if ref is not None:
            fact["class_name"] = ref.class_name
            fact["ticker"] = ref.ticker
            fact["fund_name"] = ref.fund_name
        collected[fact_id] = fact
        return
    if template not in existing["metrics"]:
        existing["metrics"].append(template)


def _absorb_cost(collected: dict, row: dict, template: str, ref: ShareClassRef | None) -> None:
    """Keep each formula input as its own fact and record the computed dollar beside them."""
    if row.get("value") is None or not row.get("inputs"):
        return
    ids = []
    for item in row["inputs"]:
        fact_id = int(item["fact_id"])
        ids.append(fact_id)
        if fact_id not in collected:
            collected[fact_id] = {
                "fact_id": fact_id,
                "tag": item["tag"],
                "value": item["value"],
                "unit": "pure",
                "class_id": row.get("class_id"),
                "period": None,
                "accession_number": row.get("accession_number"),
                "filed_at": row.get("filed_at"),
                "cik": row.get("cik"),
                "metrics": [],
                "class_name": ref.class_name if ref else None,
                "ticker": ref.ticker if ref else None,
                "fund_name": ref.fund_name if ref else None,
            }
        if template not in collected[fact_id]["metrics"]:
            collected[fact_id]["metrics"].append(template)
    primary = collected[int(row["fact_id"])]
    years = str(row.get("period") or "").removesuffix("y")
    primary["computation"] = {
        "text": (
            f"{primary.get('ticker') or ''} cost {format_value({'value': row['value'], 'unit': 'USD', 'tag': 'cost_at_amount'})} "
            f"for {years} years before breakpoint discounts"
        ).strip(),
        "fact_ids": ids,
    }


def _passages(question: str, decision: RouteDecision, refs: list[ShareClassRef], conn: Connection) -> list[dict]:
    conn.rollback()
    query = decision.text_query or question
    sections = ["objective"] if _objective_only(question) or _objective_only(query) else None
    if sections and "objective" not in (query or "").lower():
        query = question
    series_ids = [ref.series_id for ref in refs if ref.series_id]
    hits = hybrid_search(query, k=5, series_ids=series_ids or None, sections=sections, conn=conn)
    rows = []
    for hit in hits:
        tickers = sorted(
            {ref.ticker for ref in refs if ref.ticker and ref.series_id == hit.series_id}
        )
        rows.append(
            {
                "passage_id": hit.passage_id,
                "score": hit.score,
                "series_id": hit.series_id,
                "section": hit.section,
                "content": hit.content,
                "accession_number": hit.accession_number,
                "filed_at": hit.filed_at,
                "cik": hit.cik,
                "fund_name": hit.fund_name,
                "ticker": ", ".join(tickers),
            }
        )
    return rows


def _evidence_prompt(question: str, decision: RouteDecision, facts: list[dict], passages: list[dict]) -> str:
    lines = [f"Question: {question}", ""]
    if decision.stated_numbers:
        lines.append("Numbers the user stated:")
        for item in decision.stated_numbers:
            lines.append(f"- {item.get('value')} ({item.get('refers_to')})")
        lines.append("")
    lines.append("Facts:")
    for fact in facts:
        lines.append(
            f"fact {fact['fact_id']}: {fact.get('tag')} {format_value(fact)} "
            f"class {fact.get('class_name') or ''} ticker {fact.get('ticker') or ''} "
            f"period {fact.get('period') or ''} accession {fact.get('accession_number') or ''}"
        )
        if fact.get("computation"):
            lines.append(fact["computation"]["text"])
        if _return_after_load(fact, facts):
            lines.append("The return is after the maximum sales charge.")
    lines.append("")
    lines.append("Passages:")
    for row in passages:
        lines.append(
            f"passage {row['passage_id']} ({row.get('section')}): {_snippet(row.get('content') or '', 500)}"
        )
    return "\n".join(lines)


def _return_after_load(fact: dict, facts: list[dict]) -> bool:
    if fact.get("tag") != "AvgAnnlRtrPct":
        return False
    for other in facts:
        if other.get("class_id") != fact.get("class_id"):
            continue
        if other.get("tag") not in {
            "MaximumSalesChargeImposedOnPurchasesOverOfferingPrice",
            "MaximumCumulativeSalesChargeOverOfferingPrice",
        }:
            continue
        if Decimal(other["value"]) > 0:
            return True
    return False


def _fact_line(fact: dict) -> str:
    line = (
        f"{fact.get('ticker') or fact.get('class_name') or ''} {fact.get('tag')} "
        f"{fact.get('period') or ''} {format_value(fact)}"
    ).strip()
    if fact.get("tag") == "cost_at_amount":
        line = f"{line} before breakpoint discounts"
    if _return_after_load(fact, [fact]):
        line = f"{line}. The return is after the maximum sales charge."
    return " ".join(line.split())


def _snippet(content: str, limit: int = 400) -> str:
    collapsed = " ".join(content.split())
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[: limit - 1].rstrip() + "…"


def _accept_fallback(claims: list[dict]) -> dict:
    return {
        "claims": claims,
        "removed": None,
        "gates": {
            "g1": {"kept": len(claims), "dropped": 0},
            "g2": {"kept": len(claims), "dropped": 0},
            "g3": _g3_idle(len(claims)),
            "g4": {"pass": True, "reason": "pass"},
        },
    }


def _insufficient(decision, reason, facts, passages, timings, threshold, model: str = "fallback") -> dict:
    gates = {
        "g1": {"kept": 0, "dropped": 0},
        "g2": {"kept": 0, "dropped": 0},
        "g3": _g3_idle(0),
        "g4": {"pass": False, "reason": reason},
    }
    if reason not in {"fund not covered"} and reason.startswith("the first") or reason.startswith("fewer") or reason == "no claims":
        gates["g4"] = {"pass": True, "reason": "pass"}
    return _pack(
        status="insufficient_evidence",
        decision=decision,
        claims=[],
        facts=facts,
        passages=passages,
        gates=gates,
        timings=timings,
        model=model,
        declined=None,
        tokens={"prompt": 0, "completion": 0},
        g4_reason=gates["g4"]["reason"],
        note=reason,
    )


def _pack(status, decision, claims, facts, passages, gates, timings, model, declined, tokens, g4_reason, note: str = "") -> dict:
    rendered = [_present_claim(claim, facts, passages) for claim in claims]
    parts = [claim["text"] for claim in rendered if claim.get("text")]
    if declined:
        parts.append(str(declined))
    if status == "insufficient_evidence":
        body = "insufficient evidence" if not note or note == g4_reason else f"insufficient evidence: {note}"
    else:
        body = " ".join(parts).strip()
    timings = {**timings, "total": timings.get("total", 0)}
    return {
        "status": status,
        "route": decision.route,
        "answer": body,
        "claims": rendered,
        "gates": gates,
        "timings_ms": timings,
        "model": model,
        "prompt_version": PROMPT_VERSION,
        "asks_recommendation": decision.asks_recommendation,
        "evidence_fact_ids": [int(fact["fact_id"]) for fact in facts if fact.get("fact_id") is not None],
        "evidence_passage_ids": [int(row["passage_id"]) for row in passages if row.get("passage_id") is not None],
        "passages": passages,
        "tokens": tokens,
        "declined_part": declined,
    }


def _present_claim(claim: dict, facts: list[dict], passages: list[dict]) -> dict:
    by_fact = {int(fact["fact_id"]): fact for fact in facts if fact.get("fact_id") is not None}
    by_passage = {int(row["passage_id"]): row for row in passages if row.get("passage_id") is not None}
    citations = []
    for fact_id in claim.get("fact_ids") or []:
        fact = by_fact.get(int(fact_id))
        if fact is None:
            continue
        filed = fact.get("filed_at")
        citations.append(
            {
                "type": "fact",
                "fact_id": int(fact_id),
                "tag": fact.get("tag"),
                "value": format_value(fact),
                "raw_value": format(Decimal(fact["value"]), "f"),
                "fund": fact.get("fund_name"),
                "class_name": fact.get("class_name"),
                "ticker": fact.get("ticker"),
                "accession": fact.get("accession_number"),
                "filed": filed.isoformat() if hasattr(filed, "isoformat") else filed,
                "cik": fact.get("cik"),
            }
        )
    for passage_id in claim.get("passage_ids") or []:
        row = by_passage.get(int(passage_id))
        if row is None:
            continue
        filed = row.get("filed_at")
        citations.append(
            {
                "type": "passage",
                "passage_id": int(passage_id),
                "section": row.get("section"),
                "snippet": _snippet(row.get("content") or ""),
                "text": row.get("content") or "",
                "accession": row.get("accession_number"),
                "fund": row.get("fund_name"),
                "filed": filed.isoformat() if hasattr(filed, "isoformat") else filed,
                "cik": row.get("cik"),
            }
        )
    return {
        "text": claim.get("text") or "",
        "kind": claim.get("kind") or "fact",
        "citations": citations,
    }


def _scale(value: Decimal) -> int:
    exponent = Decimal(value).as_tuple().exponent
    if isinstance(exponent, str):
        return 0
    return max(0, -exponent)


def _persist(conn: Connection, question: str, result: dict) -> None:
    conn.rollback()
    question_id = conn.execute(
        text("INSERT INTO questions (text) VALUES (:text) RETURNING id"),
        {"text": question},
    ).scalar()
    body = {
        "answer": result["answer"],
        "claims": result["claims"],
        "gates": result["gates"],
        "model": result["model"],
        "prompt_version": result["prompt_version"],
        "declined_part": result.get("declined_part"),
        "tokens": result.get("tokens"),
    }
    answer_id = conn.execute(
        text(
            """
            INSERT INTO answers (question_id, route, status, body, latency_ms)
            VALUES (:question_id, :route, :status, CAST(:body AS jsonb), :latency_ms)
            RETURNING id
            """
        ),
        {
            "question_id": question_id,
            "route": result["route"],
            "status": result["status"],
            "body": json.dumps(body),
            "latency_ms": result["timings_ms"].get("total"),
        },
    ).scalar()
    for claim in result["claims"]:
        for citation in claim.get("citations") or []:
            fact_id = citation.get("fact_id")
            passage_id = citation.get("passage_id")
            if fact_id is None and passage_id is None:
                continue
            conn.execute(
                text(
                    """
                    INSERT INTO citations (answer_id, passage_id, fact_id)
                    VALUES (:answer_id, :passage_id, :fact_id)
                    """
                ),
                {"answer_id": answer_id, "passage_id": passage_id, "fact_id": fact_id},
            )
    audit = {
        **result["timings_ms"],
        "model": result["model"],
        "prompt_version": result["prompt_version"],
        "reasoning_effort": result.get("reasoning_effort"),
    }
    conn.execute(
        text(
            """
            INSERT INTO audit_log (endpoint, question_id, timings_ms)
            VALUES ('/v1/ask', :question_id, CAST(:timings AS jsonb))
            """
        ),
        {"question_id": question_id, "timings": json.dumps(audit)},
    )

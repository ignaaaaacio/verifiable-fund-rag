"""Gate G2: every number in a claim matches a cited fact, or a recomputed cost."""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP

from app.costs import (
    CUMULATIVE_LOAD,
    DEFERRED_LOAD,
    DEFERRED_OTHER,
    FRONT_LOAD,
    GROSS,
    INITIAL,
    NET,
    WAIVER,
    example_cost,
)

PERIOD = re.compile(r"\b(\d+(?:\.\d+)?)\s*-?\s*years?\b", re.IGNORECASE)
FEE_LABEL = re.compile(r"\b12b-?1\b", re.IGNORECASE)
# Share-class and form labels such as R-6, F-2, A1, N-1A or 529-A are names, not amounts.
CLASS_LABEL = re.compile(r"\b(?:529-?[A-Z]\b|[A-Z]{1,2}-?\d{1,2}[A-Z]?\b)", re.IGNORECASE)
NUMBER = re.compile(
    r"(?P<dsign>-)?\$(?P<dwhole>\d{1,3}(?:,\d{3})+|\d+)(?:\.(?P<dfrac>\d+))?"
    r"|(?P<psign>-)?(?P<pwhole>\d{1,3}(?:,\d{3})+|\d+)(?:\.(?P<pfrac>\d+))?\s*%"
    r"|(?P<osign>-)?(?P<owhole>\d{1,3}(?:,\d{3})+|\d+)(?:\.(?P<ofrac>\d+))?"
)
# "S&P 500" is a name, not a filed amount. The dollar or percent next to it still counts.
_INDEX_NAME = re.compile(r"(?:S&P|Russell|MSCI|CRSP|NASDAQ)\s+$", re.IGNORECASE)
_INDEX_FOLLOW = re.compile(r"^\s+Index\b", re.IGNORECASE)
RATIO_TAGS = (NET, GROSS)


@dataclass(frozen=True)
class FoundNumber:
    raw: str
    value: Decimal
    kind: str


def g2_check(claims: list[dict], facts: list[dict]) -> tuple[bool, list[dict]]:
    """Return (passed, failed). `failed` lists each claim that a number could not support."""
    by_id = {fact["fact_id"]: fact for fact in facts}
    failed = []
    for index, claim in enumerate(claims):
        reasons = _check_claim(claim, by_id)
        if reasons:
            failed.append({"claim": index, "text": claim.get("text", ""), "reasons": reasons})
    return (not failed, failed)


def _check_claim(claim: dict, by_id: dict) -> list[str]:
    reasons = []
    cited = []
    for fact_id in claim.get("cited_fact_ids") or []:
        fact = by_id.get(fact_id)
        if fact is None:
            reasons.append(f"cited fact {fact_id} is not in the evidence")
            continue
        cited.append(fact)
    numbers, years = extract_numbers(claim.get("text") or "")
    explained = _computed_indexes(numbers, years, cited)
    for index, number in enumerate(numbers):
        if index in explained:
            continue
        if _is_example_assumption(number, cited):
            continue
        if any(_matches(number, fact) for fact in cited):
            continue
        if _can_recompute(cited, years):
            reasons.append(
                f"{number.raw} does not equal a cited fact or the cost recomputed from the cited inputs"
            )
        else:
            reasons.append(f"{number.raw} does not equal a cited fact")
    return reasons


def _is_example_assumption(number: FoundNumber, cited: list[dict]) -> bool:
    """Form N-1A fixes the expense example at $10,000 invested and a 5% yearly return.
    Restating those assumptions next to a cited example cost is not a new figure."""
    if not any(str(fact.get("tag", "")).startswith("ExpenseExample") for fact in cited):
        return False
    if number.kind == "dollar" and number.value == 10000:
        return True
    return number.kind == "percent" and number.value == 5


def extract_numbers(text: str) -> tuple[list[FoundNumber], list[int]]:
    """Pull percents, dollars, and plain numbers. '10-year' is a period, not a claim."""
    years = []
    for match in PERIOD.finditer(text):
        value = Decimal(match.group(1))
        if value == value.to_integral_value():
            years.append(int(value))
    stripped = PERIOD.sub(" ", text)
    stripped = FEE_LABEL.sub(" ", stripped)
    stripped = CLASS_LABEL.sub(" ", stripped)
    found = []
    for match in NUMBER.finditer(stripped):
        if match.group("dwhole") is not None:
            found.append(FoundNumber(match.group(0), _signed(match.group("dsign"), _decimal(match.group("dwhole"), match.group("dfrac"))), "dollar"))
        elif match.group("pwhole") is not None:
            found.append(FoundNumber(match.group(0), _signed(match.group("psign"), _decimal(match.group("pwhole"), match.group("pfrac"))), "percent"))
        elif _INDEX_NAME.search(stripped[: match.start()]) or _INDEX_FOLLOW.match(stripped[match.end() :]):
            continue
        else:
            found.append(FoundNumber(match.group(0), _signed(match.group("osign"), _decimal(match.group("owhole"), match.group("ofrac"))), "plain"))
    return found, years


def _signed(sign: str | None, value: Decimal) -> Decimal:
    if sign == "-":
        return -value
    return value


def _decimal(whole: str, frac: str | None) -> Decimal:
    text = whole.replace(",", "")
    if frac:
        text = f"{text}.{frac}"
    return Decimal(text)


def _scale(value: Decimal) -> int:
    exponent = Decimal(value).normalize().as_tuple().exponent
    if isinstance(exponent, str):
        return 0
    return max(0, -exponent)


def _matches(number: FoundNumber, fact: dict) -> bool:
    fact_value = Decimal(fact["value"])
    shown = number.value / Decimal(100) if number.kind == "percent" else number.value
    # A waiver is filed as a negative ratio. "a waiver of 0.13%" is that magnitude.
    if fact.get("tag") == WAIVER:
        return _same(abs(shown), abs(fact_value))
    return _same(shown, fact_value)


def _same(shown: Decimal, fact: Decimal) -> bool:
    """Equal, or the fact rounded to the shown precision without dropping a filed digit."""
    shown = Decimal(shown)
    fact = Decimal(fact)
    if shown == fact:
        return True
    shown_scale = _scale(shown)
    fact_scale = _scale(fact)
    if shown_scale > fact_scale:
        return False
    quant = Decimal(1).scaleb(-shown_scale)
    if fact.quantize(quant, rounding=ROUND_HALF_UP) != shown:
        return False
    fact_quant = Decimal(1).scaleb(-fact_scale)
    return shown.quantize(fact_quant, rounding=ROUND_HALF_UP) == fact.quantize(fact_quant, rounding=ROUND_HALF_UP)


def _can_recompute(cited: list[dict], years: list[int]) -> bool:
    return bool(years) and _ratio(cited) is not None


def _ratio(cited: list[dict]) -> Decimal | None:
    by_tag = {fact.get("tag"): Decimal(fact["value"]) for fact in cited if fact.get("tag") in RATIO_TAGS}
    if NET in by_tag and GROSS not in by_tag:
        return by_tag[NET]
    if GROSS in by_tag:
        return by_tag[GROSS]
    return by_tag.get(NET)


def _values(cited: list[dict], tags: set[str]) -> list[Decimal]:
    return [Decimal(fact["value"]) for fact in cited if fact.get("tag") in tags]


def _front_value(cited: list[dict]) -> Decimal:
    purchases = _values(cited, {FRONT_LOAD})
    if purchases:
        return max(purchases)
    cumulative = _values(cited, {CUMULATIVE_LOAD})
    if cumulative:
        return max(cumulative)
    return Decimal(0)


def _deferred_value(cited: list[dict]) -> Decimal:
    values = _values(cited, {DEFERRED_LOAD, DEFERRED_OTHER})
    if not values:
        return Decimal(0)
    return max(values)


def _computed_indexes(numbers: list[FoundNumber], years: list[int], cited: list[dict]) -> set[int]:
    ratio = _ratio(cited)
    if ratio is None or not years:
        return set()
    horizon = years[0]
    front = _front_value(cited)
    deferred = _deferred_value(cited) if front == 0 else Decimal(0)
    amounts = [index for index, number in enumerate(numbers) if number.kind != "percent"]
    pairs = []
    for amount_index in amounts:
        cost = example_cost(horizon, ratio, front, deferred, numbers[amount_index].value)
        for result_index in amounts:
            if result_index == amount_index:
                continue
            if _same(numbers[result_index].value, cost):
                pairs.append((amount_index, result_index))
    if pairs:
        amount_index, result_index = max(
            pairs,
            key=lambda pair: (pair[1] > pair[0], numbers[pair[0]].value),
        )
        return {amount_index, result_index}
    if len(amounts) == 1:
        cost = example_cost(horizon, ratio, front, deferred, INITIAL)
        if _same(numbers[amounts[0]].value, cost):
            return {amounts[0]}
    return set()

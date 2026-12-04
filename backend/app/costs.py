"""SEC expense-example math and the check against filed examples.

One convention: each year the balance ends at start times (1 + 5% - ratio), and
the expense is the ratio times the average of the starting and ending balances.
The maximum front-end sales charge is taken off the initial investment and
counted in the cost. A deferred sales charge is added in year 1 of the
redemption column only when no front-end charge is filed.

A fee waiver uses the net ratio until FeeWaiverOrReimbursementOverAssetsDateOfTermination,
counted from the filing's effective date, and the gross ratio after that. With a
waiver and no date, the net ratio applies to year 1 only. A Class C share uses its own ratio until the conversion period the filing states,
then the same series' Class A ratio. A filing that says the shares do not convert
stays on the C ratio. When the filing states no period, the check assumes conversion
after 8 years and marks that assumption.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP

from sqlalchemy import text
from sqlalchemy.engine import Connection

INITIAL = Decimal("10000")
ANNUAL_RETURN = Decimal("0.05")
ROUNDED_RATIO = "ratio rounded to 4 decimals in the SEC data set"

GROSS = "ExpensesOverAssets"
NET = "NetExpensesOverAssets"
FRONT_LOAD = "MaximumSalesChargeImposedOnPurchasesOverOfferingPrice"
CUMULATIVE_LOAD = "MaximumCumulativeSalesChargeOverOfferingPrice"
DEFERRED_LOAD = "MaximumDeferredSalesChargeOverOfferingPrice"
DEFERRED_OTHER = "MaximumDeferredSalesChargeOverOther"
WAIVER = "FeeWaiverOrReimbursementOverAssets"
WAIVER_DATE = "FeeWaiverOrReimbursementOverAssetsDateOfTermination"
BREAKPOINT = "ExpenseBreakpointMinimumInvestmentRequiredAmount"
CONVERTS_TO_A = "converts to A after 8 years"
_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
    "eighteen": 18, "twenty-four": 24, "thirty-six": 36, "forty-eight": 48,
    "sixty": 60, "eighty-four": 84, "ninety-six": 96,
}
_NOT_CONVERT = re.compile(
    r"\b(?:do|does|did|will|would)\s+not\s+convert|\bnot\s+convert\b|\bnever\s+convert",
    re.IGNORECASE,
)
_CONVERT = re.compile(r"\bconvert(?:s|ed|ing|sion)?\b", re.IGNORECASE)
_CLASS_A = re.compile(r"class\s+a\b", re.IGNORECASE)
_PERIOD = re.compile(
    r"(?:after\s+)?(?P<num>\d+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|"
    r"eighteen|twenty-four|thirty-six|forty-eight|sixty|eighty-four|ninety-six)"
    r"\s*(?P<unit>years?|months?)(?:\s+after)?",
    re.IGNORECASE,
)
_TOTAL_GROSS = re.compile(
    r"total annual fund operating expenses(?!\s+after\b)\s*((?:(?:\d+\.\d+)\s*%?\s*)+)",
    re.IGNORECASE,
)
_TOTAL_NET = re.compile(
    r"total annual fund operating expenses after fee waiver(?:\s+and/or expense reimbursement)?"
    r"\s*((?:(?:\d+\.\d+)\s*%?\s*)+)",
    re.IGNORECASE,
)
_NUMBER_TOKEN = re.compile(r"\d+\.\d+\s*%?")
_CLASS_LABEL = re.compile(r"class\s+[A-Za-z0-9-]+", re.IGNORECASE)
EXAMPLE_TAGS = {
    1: "ExpenseExampleYear01",
    3: "ExpenseExampleYear03",
    5: "ExpenseExampleYear05",
    10: "ExpenseExampleYear10",
}
NO_REDEMPTION_TAGS = {
    1: "ExpenseExampleNoRedemptionYear01",
    3: "ExpenseExampleNoRedemptionYear03",
    5: "ExpenseExampleNoRedemptionYear05",
    10: "ExpenseExampleNoRedemptionYear10",
}
_ONE = Decimal(1)
_DOLLAR = Decimal(1)


def example_cost(
    years: int,
    expense_ratio: Decimal,
    front_load: Decimal = Decimal(0),
    deferred_load: Decimal = Decimal(0),
    amount: Decimal = INITIAL,
    ratios: list[Decimal] | None = None,
) -> Decimal:
    """Dollar cost of holding `amount` for `years`, rounded half-up to the nearest dollar.

    Each year the ending balance is the start times (1 + 5% - that year's ratio),
    and the expense is the ratio times the average of the two balances. `ratios`
    overrides `expense_ratio` one year at a time; a missing year repeats the last ratio.
    """
    load = Decimal(front_load)
    deferred = Decimal(deferred_load)
    start = Decimal(amount)
    if years < 1:
        raise ValueError("years must be at least 1")
    if start <= 0:
        raise ValueError("amount must be positive")
    schedule = _year_ratios(years, Decimal(expense_ratio), ratios)
    balance = start * (_ONE - load)
    cost = start * load
    for ratio in schedule:
        end = balance * (_ONE + ANNUAL_RETURN - ratio)
        cost += ratio * (balance + end) / 2
        balance = end
    if years == 1 and load == 0 and deferred > 0:
        cost += start * deferred
    return cost.quantize(_DOLLAR, rounding=ROUND_HALF_UP)


def _year_ratios(years: int, expense_ratio: Decimal, ratios: list[Decimal] | None) -> list[Decimal]:
    if not ratios:
        return [expense_ratio] * years
    schedule = [Decimal(ratio) for ratio in ratios]
    while len(schedule) < years:
        schedule.append(schedule[-1])
    return schedule[:years]


@dataclass(frozen=True)
class HorizonDiff:
    years: int
    kind: str
    filed: Decimal
    computed: Decimal
    difference: Decimal
    fact_id: int


@dataclass(frozen=True)
class ExampleCheck:
    class_id: str
    ticker: str | None
    fund_name: str | None
    class_name: str | None
    computable: bool
    within_one_dollar: bool
    assumption: str
    note: str
    horizons: tuple[HorizonDiff, ...]
    class_type: str | None = None
    cause: str = ""
    within_without_conversion: bool | None = None
    conversion_kind: str = ""
    source: str = ""
    ratios_used: tuple[Decimal, ...] = ()
    waiver_end: date | None = None
    effective_date: date | None = None
    effective_from_filing_date: bool = False

    @property
    def worst(self) -> Decimal | None:
        if not self.horizons:
            return None
        return max(abs(row.difference) for row in self.horizons)


def load_class_facts(conn: Connection, class_id: str) -> list[dict]:
    """Current-filing facts for one class, plus series-level rows (breakpoints)."""
    rows = conn.execute(
        text(
            """
            SELECT f.id AS fact_id, f.tag, f.value, f.unit, f.dcml, f.class_id, f.series_id,
                   fi.accession_number, fi.filed_at, fi.effective_date, fi.cik,
                   sc.ticker, sc.name AS class_name, sc.class_type, funds.name AS fund_name
            FROM share_classes sc
            JOIN funds ON funds.series_id = sc.series_id
            LEFT JOIN facts f
              ON f.series_id = sc.series_id
             AND (f.class_id = sc.class_id OR f.class_id IS NULL)
            LEFT JOIN filings fi ON fi.id = f.filing_id AND fi.is_current
            WHERE sc.class_id = :class_id
              AND (f.id IS NULL OR fi.id IS NOT NULL)
            ORDER BY f.id
            """
        ),
        {"class_id": class_id},
    ).mappings()
    return [dict(row) for row in rows if row["fact_id"] is not None]


def _first(rows: list[dict], tag: str) -> dict | None:
    chosen = [row for row in rows if row["tag"] == tag]
    if not chosen:
        return None
    return min(chosen, key=lambda row: row["fact_id"])


def _max_value(rows: list[dict], tag: str) -> dict | None:
    chosen = [row for row in rows if row["tag"] == tag]
    if not chosen:
        return None
    return max(chosen, key=lambda row: (row["value"], -row["fact_id"]))


def front_load_fact(rows: list[dict]) -> dict | None:
    """Purchases tag when filed; otherwise the cumulative sales charge."""
    purchases = _max_value(rows, FRONT_LOAD)
    if purchases is not None:
        return purchases
    return _max_value(rows, CUMULATIVE_LOAD)


def deferred_load_fact(rows: list[dict]) -> dict | None:
    """The deferred sales charge, whichever of the two filed tags holds it."""
    chosen = [row for row in rows if row["tag"] in {DEFERRED_LOAD, DEFERRED_OTHER}]
    if not chosen:
        return None
    return max(chosen, key=lambda row: (row["value"], -row["fact_id"]))


def _examples(rows: list[dict], tags: dict[int, str]) -> list[tuple[int, Decimal, int]]:
    found = []
    for years, tag in tags.items():
        row = _first(rows, tag)
        if row is not None:
            found.append((years, Decimal(row["value"]), int(row["fact_id"])))
    return found


def _diffs(
    examples: list[tuple[int, Decimal, int]],
    ratios: list[Decimal],
    front: Decimal,
    deferred: Decimal,
    kind: str,
    apply_deferred: bool,
) -> list[HorizonDiff]:
    diffs = []
    for years, filed, fact_id in examples:
        computed = example_cost(
            years,
            ratios[0],
            front,
            deferred if apply_deferred else Decimal(0),
            ratios=ratios[:years],
        )
        diffs.append(
            HorizonDiff(
                years=years,
                kind=kind,
                filed=filed,
                computed=computed,
                difference=computed - filed,
                fact_id=fact_id,
            )
        )
    return diffs


def add_years(day: date, years: int) -> date:
    try:
        return day.replace(year=day.year + years)
    except ValueError:
        return day.replace(year=day.year + years, month=2, day=28)


def net_fraction(year: int, effective: date, termination: date) -> Decimal:
    """Share of example year `year` (1-based) that the waiver still covers, including the end date."""
    start = add_years(effective, year - 1)
    end = add_years(effective, year)
    if termination <= start:
        return Decimal(0)
    if termination >= end:
        return Decimal(1)
    span = Decimal((end - start).days)
    covered = Decimal((termination - start).days + 1)
    if span <= 0 or covered >= span:
        return Decimal(1)
    return covered / span


def date_from_fact(value) -> date | None:
    try:
        text_value = f"{int(Decimal(value)):08d}"
    except (ArithmeticError, ValueError):
        return None
    if len(text_value) != 8:
        return None
    try:
        return datetime.strptime(text_value, "%Y%m%d").date()
    except ValueError:
        return None


def dcml_is_finer_than_four(dcml: int | None) -> bool:
    """True when the SEC file claims more than four decimal places.

    32767 is the data set's sentinel for an unspecified scale, not a finer ratio.
    """
    if dcml is None:
        return False
    number = int(dcml)
    return 4 < number < 32767


@dataclass(frozen=True)
class ConversionTerm:
    """A conversion period stated in one piece of filing text."""

    converts: bool
    after_years: Decimal | None = None


def parse_conversion(text: str) -> ConversionTerm | None:
    """Read a conversion period from one footnote or sentence.

    ``None`` means this text does not state a share-class conversion.
    ``converts`` is false when the filing says the shares do not convert.
    ``after_years`` is how long the Class C ratio applies before Class A.
    """
    if _NOT_CONVERT.search(text):
        return ConversionTerm(False, None)
    matches = list(_PERIOD.finditer(text))
    if not matches:
        return None
    anchors = [match.start() for match in _CONVERT.finditer(text)]
    if anchors:
        chosen = min(matches, key=lambda match: min(abs(match.start() - anchor) for anchor in anchors))
    else:
        chosen = matches[0]
    number = _WORDS.get(chosen.group("num").lower(), None)
    if number is None:
        number = int(chosen.group("num"))
    if chosen.group("unit").lower().startswith("month"):
        return ConversionTerm(True, Decimal(number) / Decimal(12))
    return ConversionTerm(True, Decimal(number))


def mentions_conversion_to_class_a(text: str) -> bool:
    """True when this text is about shares converting to Class A, not convertible securities."""
    return _CONVERT.search(text) is not None and _CLASS_A.search(text) is not None


def choose_conversion(texts: list[str]) -> ConversionTerm | None:
    """Footnotes first, then other sentences. An explicit refusal wins."""
    found: ConversionTerm | None = None
    for text in texts:
        term = parse_conversion(text)
        if term is None:
            continue
        if not term.converts:
            return term
        if found is None:
            found = term
    return found


def _decimal_places(value: Decimal) -> int:
    exponent = value.as_tuple().exponent
    if not isinstance(exponent, int):
        return 0
    return max(0, -exponent)


def rounds_to_stored(finer: Decimal, stored: Decimal) -> bool:
    """True when ``finer`` has more decimals than ``stored`` and rounds back to it."""
    places = _decimal_places(stored)
    if _decimal_places(finer) <= places:
        return False
    quantum = Decimal(1).scaleb(-places)
    return finer.quantize(quantum, rounding=ROUND_HALF_UP) == stored


def _percent_ratios(blob: str) -> list[Decimal]:
    """Percents on a fee-table row, kept precise enough that 0.580% is finer than 0.58%."""
    ratios = []
    for token in _NUMBER_TOKEN.findall(blob):
        raw = token.replace("%", "").strip()
        places = len(raw.split(".", 1)[1]) + 2
        ratio = (Decimal(raw) / Decimal(100)).quantize(Decimal(1).scaleb(-places))
        ratios.append(ratio)
    return ratios


def _column_index(header: str, class_name: str | None, count: int) -> int | None:
    if count == 1:
        return 0
    if not class_name or count == 0:
        return None
    labels = _CLASS_LABEL.findall(header)
    for index, label in enumerate(labels):
        if re.search(rf"\b{re.escape(label)}\b", class_name, re.IGNORECASE) and index < count:
            return index
    return None


def fee_table_ratios(text: str, class_name: str | None) -> tuple[Decimal | None, Decimal | None]:
    """Gross and net total-annual ratios for one class, from a fee-table text block."""
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text)
    gross_match = _TOTAL_GROSS.search(text)
    net_match = _TOTAL_NET.search(text)
    if gross_match is None and net_match is None:
        return None, None
    gross_values = _percent_ratios(gross_match.group(1)) if gross_match else []
    net_values = _percent_ratios(net_match.group(1)) if net_match else []
    header = text[: gross_match.start()] if gross_match else text[: net_match.start()]
    count = max(len(gross_values), len(net_values))
    index = _column_index(header, class_name, count if gross_values or net_values else 0)
    if index is None:
        return None, None
    gross = gross_values[index] if index < len(gross_values) else None
    net = net_values[index] if index < len(net_values) else None
    return gross, net


def ratio_schedule(
    gross: Decimal,
    net: Decimal | None,
    waiver: bool,
    effective: date | None,
    termination: date | None,
    convert_after: Decimal | None,
    class_a_ratio: Decimal | None,
    years: int = 10,
) -> list[Decimal]:
    """One expense ratio per example year. Class A starts once ``convert_after`` years have passed."""
    ratios = []
    for year in range(1, years + 1):
        if convert_after is not None and class_a_ratio is not None and Decimal(year) > convert_after:
            ratios.append(class_a_ratio)
            continue
        ratios.append(_ratio_for_year(year, gross, net, waiver, effective, termination))
    return ratios


def _ratio_for_year(
    year: int,
    gross: Decimal,
    net: Decimal | None,
    waiver: bool,
    effective: date | None,
    termination: date | None,
) -> Decimal:
    if not waiver or net is None:
        return gross
    if termination is None or effective is None:
        return net if year == 1 else gross
    fraction = net_fraction(year, effective, termination)
    if fraction >= 1:
        return net
    if fraction <= 0:
        return gross
    return net * fraction + gross * (1 - fraction)


def _within(diffs: list[HorizonDiff]) -> bool:
    return bool(diffs) and all(abs(row.difference) <= 1 for row in diffs)


def expense_example_check(
    class_id: str,
    conn: Connection,
    conversion_texts: list[str] | None = None,
    ratio_overrides: dict[str, tuple[Decimal | None, Decimal | None]] | None = None,
) -> ExampleCheck:
    """Recompute the filed 1/3/5/10-year example and report the dollar difference."""
    rows = load_class_facts(conn, class_id)
    identity = _identity(conn, class_id, rows)
    if identity is None:
        return _uncomputable(class_id, None, None, None, None, "class not found")
    ticker = identity["ticker"]
    fund_name = identity["fund_name"]
    class_name = identity["class_name"]
    class_type = identity["class_type"]
    gross = _first(rows, GROSS)
    if gross is None:
        return _uncomputable(class_id, ticker, fund_name, class_name, class_type, "no expense ratio is filed")
    filed = _examples(rows, EXAMPLE_TAGS)
    if not {1, 3, 5, 10}.issubset({years for years, _, _ in filed}):
        return _uncomputable(
            class_id, ticker, fund_name, class_name, class_type,
            "the 1/3/5/10-year example is not all filed",
        )
    plan = _plan(
        conn, class_id, rows, gross, class_type,
        conversion_texts=conversion_texts, ratio_overrides=ratio_overrides,
    )
    front = plan["front"]
    deferred = plan["deferred"]
    no_redemption_examples = _examples(rows, NO_REDEMPTION_TAGS)
    redemption = _diffs(filed, plan["ratios"], front, deferred, "redemption", True)
    no_redemption = _diffs(no_redemption_examples, plan["ratios"], front, deferred, "no_redemption", False)
    horizons = tuple(redemption + no_redemption)
    ok = _within(redemption) and all(abs(row.difference) <= 1 for row in no_redemption)
    without = None
    if plan["convert_after"] is not None:
        plain = ratio_schedule(
            plan["gross_ratio"],
            plan["net_ratio"],
            plan["waiver"],
            plan["effective"],
            plan["termination"],
            None,
            None,
        )
        plain_redemption = _diffs(filed, plain, front, deferred, "redemption", True)
        plain_hold = _diffs(no_redemption_examples, plain, front, deferred, "no_redemption", False)
        without = _within(plain_redemption) and all(abs(row.difference) <= 1 for row in plain_hold)
    cause = "" if ok else _cause(plan["assumption"], plan["note"], plan["rounded"])
    return ExampleCheck(
        class_id=class_id,
        ticker=ticker,
        fund_name=fund_name,
        class_name=class_name,
        computable=True,
        within_one_dollar=ok,
        assumption=plan["assumption"],
        note=plan["note"],
        horizons=horizons,
        class_type=class_type,
        cause=cause,
        within_without_conversion=without,
        conversion_kind=plan["conversion_kind"],
        source=plan["source"],
        ratios_used=tuple(plan["ratios"]),
        waiver_end=plan["termination"],
        effective_date=plan["effective"],
        effective_from_filing_date=plan["effective_from_filing_date"],
    )


def _identity(conn: Connection, class_id: str, rows: list[dict]) -> dict | None:
    if rows:
        return rows[0]
    located = conn.execute(
        text(
            """
            SELECT sc.ticker, sc.name AS class_name, sc.class_type, funds.name AS fund_name
            FROM share_classes sc
            JOIN funds ON funds.series_id = sc.series_id
            WHERE sc.class_id = :class_id
            """
        ),
        {"class_id": class_id},
    ).mappings().first()
    return dict(located) if located is not None else None


def _plan(
    conn: Connection,
    class_id: str,
    rows: list[dict],
    gross: dict,
    class_type: str | None,
    conversion_texts: list[str] | None = None,
    ratio_overrides: dict[str, tuple[Decimal | None, Decimal | None]] | None = None,
) -> dict:
    front_row = front_load_fact(rows)
    front = Decimal(front_row["value"]) if front_row else Decimal(0)
    deferred_row = deferred_load_fact(rows)
    deferred = Decimal(deferred_row["value"]) if deferred_row else Decimal(0)
    net_row = _first(rows, NET)
    waiver_row = _first(rows, WAIVER)
    stored_gross = Decimal(gross["value"])
    stored_net = Decimal(net_row["value"]) if net_row is not None else None
    overrides = ratio_overrides or {}
    waiver = _has_waiver(stored_gross, stored_net, waiver_row)
    gross_ratio, net_ratio, source = _apply_fee_table(class_id, stored_gross, stored_net, overrides)
    if waiver and net_ratio is None and waiver_row is not None:
        net_ratio = gross_ratio + Decimal(waiver_row["value"])
    termination = _termination(rows, class_id)
    filed_effective = _as_date(gross.get("effective_date"))
    effective = filed_effective or _as_date(gross.get("filed_at"))
    from_filing = filed_effective is None and effective is not None
    note = ""
    if waiver and termination is not None and from_filing:
        note = "The filing has no effective date, so the waiver is counted from the filing date."
    term = choose_conversion(conversion_texts or [])
    convert_after = None
    class_a_ratio = None
    class_a_dcml = None
    class_a_replaced = False
    kind = ""
    if (class_type or "").upper() == "C":
        found = _class_a_ratio(conn, gross["series_id"])
        if found is None:
            kind = "no"
            note = f"{note} This series has no expense ratio for Class A.".strip()
        elif term is not None and not term.converts:
            kind = "no"
        elif term is not None and term.after_years is not None:
            kind = "stated"
            convert_after = term.after_years
            class_a_ratio, class_a_dcml, class_a_replaced = _class_a_value(found, overrides)
        else:
            kind = "assumed"
            convert_after = Decimal(8)
            class_a_ratio, class_a_dcml, class_a_replaced = _class_a_value(found, overrides)
        if class_a_replaced:
            source = "fee table text"
    ratios = ratio_schedule(
        gross_ratio, net_ratio, waiver, effective, termination, convert_after, class_a_ratio
    )
    rounded = _still_rounded(gross, net_row, waiver, class_a_dcml, class_id, overrides, class_a_replaced, convert_after)
    if kind in {"stated", "assumed"}:
        assumption = _conversion_label(kind, convert_after)
    elif waiver and termination is not None and effective is not None:
        assumption = f"net until {termination.isoformat()}, gross after"
    elif waiver:
        assumption = "net for year 1 only"
    elif kind == "no" and term is not None and not term.converts:
        assumption = "does not convert"
    else:
        assumption = "gross expense ratio"
    return {
        "front": front,
        "deferred": deferred,
        "ratios": ratios,
        "assumption": assumption,
        "note": note,
        "net_row": net_row,
        "date_row": _date_row(rows, class_id),
        "waiver_row": waiver_row,
        "front_row": front_row,
        "deferred_row": deferred_row,
        "convert_after": convert_after,
        "conversion_kind": kind,
        "gross_ratio": gross_ratio,
        "net_ratio": net_ratio,
        "waiver": waiver,
        "effective": effective,
        "effective_from_filing_date": from_filing,
        "termination": termination,
        "rounded": rounded,
        "source": source,
    }


def _has_waiver(gross: Decimal, net: Decimal | None, waiver_row: dict | None) -> bool:
    if waiver_row is not None and Decimal(waiver_row["value"]) != 0:
        return True
    return net is not None and net != gross


def _date_row(rows: list[dict], class_id: str) -> dict | None:
    tagged = [row for row in rows if row["tag"] == WAIVER_DATE]
    own = [row for row in tagged if row["class_id"] == class_id]
    if own:
        return min(own, key=lambda row: row["fact_id"])
    if tagged:
        return min(tagged, key=lambda row: row["fact_id"])
    return None


def _termination(rows: list[dict], class_id: str) -> date | None:
    row = _date_row(rows, class_id)
    if row is None:
        return None
    return date_from_fact(row["value"])


def _as_date(value) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return None


def _apply_fee_table(
    class_id: str,
    gross: Decimal,
    net: Decimal | None,
    overrides: dict[str, tuple[Decimal | None, Decimal | None]],
) -> tuple[Decimal, Decimal | None, str]:
    """Use a fee-table figure only when it has more decimals and rounds to the stored fact."""
    replacement = overrides.get(class_id)
    if replacement is None:
        return gross, net, ""
    source = ""
    used_gross = gross
    used_net = net
    if replacement[0] is not None and rounds_to_stored(replacement[0], gross):
        used_gross = replacement[0]
        source = "fee table text"
    if net is not None and replacement[1] is not None and rounds_to_stored(replacement[1], net):
        used_net = replacement[1]
        source = "fee table text"
    return used_gross, used_net, source


def _class_a_value(
    found: tuple[str, Decimal, int | None],
    overrides: dict[str, tuple[Decimal | None, Decimal | None]],
) -> tuple[Decimal, int | None, bool]:
    class_id, value, dcml = found
    replacement = overrides.get(class_id)
    if replacement is not None and replacement[0] is not None and rounds_to_stored(replacement[0], value):
        return replacement[0], dcml, True
    return value, dcml, False


def _still_rounded(gross, net_row, waiver, class_a_dcml, class_id, overrides, class_a_replaced, convert_after) -> bool:
    replacement = overrides.get(class_id)
    gross_replaced = (
        replacement is not None
        and replacement[0] is not None
        and rounds_to_stored(replacement[0], Decimal(gross["value"]))
    )
    net_replaced = (
        net_row is not None
        and replacement is not None
        and replacement[1] is not None
        and rounds_to_stored(replacement[1], Decimal(net_row["value"]))
    )
    if dcml_is_finer_than_four(gross.get("dcml")) and not gross_replaced:
        return True
    if waiver and net_row is not None and dcml_is_finer_than_four(net_row.get("dcml")) and not net_replaced:
        return True
    if convert_after is not None and dcml_is_finer_than_four(class_a_dcml) and not class_a_replaced:
        return True
    return False


def _conversion_label(kind: str, after: Decimal | None) -> str:
    if after is None:
        return "does not convert"
    if after == int(after):
        label = f"converts to A after {int(after)} years"
    else:
        months = int((after * 12).to_integral_value())
        label = f"converts to A after {months} months"
    if kind == "assumed":
        return f"assumed: {label}"
    return label


def _class_a_ratio(conn: Connection, series_id: str) -> tuple[str, Decimal, int | None] | None:
    row = conn.execute(
        text(
            """
            SELECT sc.class_id, f.value, f.dcml
            FROM share_classes sc
            JOIN facts f ON f.class_id = sc.class_id AND f.tag = 'ExpensesOverAssets'
            JOIN filings fi ON fi.id = f.filing_id AND fi.is_current
            WHERE sc.series_id = :series_id AND upper(sc.class_type) = 'A'
            ORDER BY sc.is_main DESC, sc.class_id, f.id
            LIMIT 1
            """
        ),
        {"series_id": series_id},
    ).first()
    if row is None:
        return None
    return row[0], Decimal(row[1]), None if row[2] is None else int(row[2])


def _cause(assumption: str, note: str, rounded: bool) -> str:
    if "no expense ratio" in note:
        return "Class A expense ratio is not filed"
    if rounded:
        return ROUNDED_RATIO
    if "converts to A" in assumption:
        if "after 8 years" in assumption:
            return "conversion to Class A after 8 years"
        return "stated conversion period"
    if assumption.startswith("net until"):
        return "waiver ends on the filed date"
    if assumption == "net for year 1 only":
        return "waiver with no end date"
    return "5% return net of the expense ratio"


def _uncomputable(
    class_id: str,
    ticker: str | None,
    fund_name: str | None,
    class_name: str | None,
    class_type: str | None,
    note: str,
) -> ExampleCheck:
    return ExampleCheck(
        class_id=class_id,
        ticker=ticker,
        fund_name=fund_name,
        class_name=class_name,
        computable=False,
        within_one_dollar=False,
        assumption="",
        note=note,
        horizons=(),
        class_type=class_type,
        cause="not computable",
    )


def cost_at_amount(conn: Connection, class_id: str, amount: Decimal, years: int) -> dict:
    """Cost of `amount` for `years` at the maximum front-end sales charge.

    The result is computed. Each formula input keeps its fact id. When a filed
    breakpoint threshold is at or below `amount`, the label says the figure is
    before those discounts; the threshold is not a discounted sales charge.
    """
    rows = load_class_facts(conn, class_id)
    gross = _first(rows, GROSS)
    if gross is None:
        return _empty_cost(class_id, amount, years, "not computable: no expense ratio is filed")
    plan = _plan(conn, class_id, rows, gross, gross.get("class_type"))
    front = plan["front"]
    deferred = plan["deferred"] if front == 0 else Decimal(0)
    breakpoints = [row for row in rows if row["tag"] == BREAKPOINT]
    qualifying = [row for row in breakpoints if Decimal(row["value"]) <= Decimal(amount)]
    cost = example_cost(
        years, plan["ratios"][0], front, deferred, Decimal(amount), ratios=plan["ratios"][:years]
    )
    inputs = [
        {"fact_id": int(gross["fact_id"]), "tag": GROSS, "value": Decimal(gross["value"])},
    ]
    for row in (plan["net_row"], plan["date_row"], plan["front_row"], plan["deferred_row"] if deferred else None):
        if row is not None:
            inputs.append({"fact_id": int(row["fact_id"]), "tag": row["tag"], "value": Decimal(row["value"])})
    for row in qualifying:
        inputs.append({"fact_id": int(row["fact_id"]), "tag": BREAKPOINT, "value": Decimal(row["value"])})
    note = plan["note"]
    if plan["assumption"] not in {"", "gross expense ratio"}:
        note = f"{plan['assumption']}. {note}".strip()
    return {
        "fact_id": int(gross["fact_id"]),
        "value": cost,
        "unit": "USD",
        "tag": "cost_at_amount",
        "period": f"{years}y",
        "dims": {},
        "class_id": class_id,
        "series_id": gross["series_id"],
        "accession_number": gross["accession_number"],
        "filed_at": gross["filed_at"],
        "cik": gross.get("cik"),
        "computed": True,
        "label": "before breakpoint discounts" if qualifying else None,
        "inputs": inputs,
        "note": note,
    }


def _empty_cost(class_id: str, amount: Decimal, years: int, note: str) -> dict:
    return {
        "fact_id": None,
        "value": None,
        "unit": "USD",
        "tag": "cost_at_amount",
        "period": f"{years}y",
        "dims": {},
        "class_id": class_id,
        "series_id": None,
        "accession_number": None,
        "filed_at": None,
        "computed": True,
        "label": None,
        "inputs": [],
        "note": note,
    }


CLASS_TYPES = ("A", "C", "investor", "F2", "R6", "529A")


def render_cost_report(
    checks: list[ExampleCheck],
    fxaix: dict | None = None,
    ratio_precision: dict | None = None,
    diagnose: tuple[str, ...] = (),
) -> str:
    """Markdown report: pass rates, misses grouped by cause, then each class outside $1."""
    total = len(checks)
    within = sum(1 for check in checks if check.within_one_dollar)
    share = (within / total) if total else 0
    lines = [
        "# Expense example check",
        "",
        "Each loaded share class is recomputed from its filed fee rows.",
        "Each year the ending balance is the start times (1 + 5% - the expense ratio),",
        "and the expense is the ratio times the average of the starting and ending balances.",
        "The maximum front-end sales charge is deducted from the initial $10,000.",
        "A fund that files a cumulative sales charge instead of a charge on purchases is",
        "costed with that cumulative rate. A deferred sales charge is added in year 1 of",
        "the redemption column only when no front-end charge is filed.",
        "The net ratio applies until the filed waiver termination date, counted from the",
        "effective date, and the gross ratio applies after it. A waiver with no date uses",
        "the net ratio for year 1 only. A Class C share converts to Class A after the period",
        "its filing states. If the filing says the shares do not convert, the C ratio is",
        "kept for all 10 years. If the filing states no period, conversion after 8 years",
        "is assumed.",
        "",
        f"{within} of {total} classes ({share:.1%}) are within $1 on every filed example year.",
        "The target is at least 95% of the 213 loaded classes.",
        "",
    ]
    lines.extend(_horizon_section(checks))
    lines.extend(_class_type_section(checks))
    lines.extend(_conversion_section(checks))
    lines.extend(_precision_section(ratio_precision, checks))
    lines.extend(_cause_section(checks))
    lines.extend(
        [
            "## Outside $1",
            "",
            "| Ticker | Class | Fund | Worst difference | Assumption | Note |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
    )
    rest = [check for check in checks if not check.within_one_dollar]
    rest.sort(key=lambda check: (-(check.worst or Decimal(0)), check.ticker or "", check.class_id))
    if not rest:
        lines.append("| — | — | — | — | — | none |")
    for check in rest:
        worst = "" if check.worst is None else f"${check.worst.quantize(_DOLLAR)}"
        lines.append(
            "| {ticker} | {name} | {fund} | {worst} | {assumption} | {note} |".format(
                ticker=check.ticker or "",
                name=(check.class_name or "").replace("|", "/"),
                fund=(check.fund_name or "").replace("|", "/"),
                worst=worst,
                assumption=check.assumption.replace("|", "/"),
                note=_shown_note(check).replace("|", "/"),
            )
        )
    lines.extend(["", "## Year by year, for classes outside $1", ""])
    for check in rest:
        lines.append(f"### {check.ticker or check.class_id} {check.class_name or ''}".rstrip())
        lines.append("")
        if not check.horizons:
            lines.append(_shown_note(check) or "not computable")
            lines.append("")
            continue
        lines.append("| Years | Column | Filed | Computed | Difference |")
        lines.append("| --- | --- | --- | --- | --- |")
        for row in check.horizons:
            lines.append(
                f"| {row.years} | {row.kind} | {row.filed.quantize(_DOLLAR)} | {row.computed.quantize(_DOLLAR)} | {row.difference.quantize(_DOLLAR)} |"
            )
        if _shown_note(check):
            lines.append("")
            lines.append(_shown_note(check))
        lines.append("")
    lines.extend(_fxaix_section(fxaix, checks))
    lines.extend(_diagnose_section(checks, diagnose))
    return "\n".join(lines).rstrip() + "\n"


def _share(numerator: int, denominator: int) -> str:
    if not denominator:
        return "—"
    return f"{numerator / denominator:.1%}"


def _horizon_section(checks: list[ExampleCheck]) -> list[str]:
    lines = [
        "## Pass rate by horizon",
        "",
        "Redemption column. A year counts only when that example was filed.",
        "",
        "| Horizon | Within $1 | Filed | Share |",
        "| --- | --- | --- | --- |",
    ]
    for year in (1, 3, 5, 10):
        filed = []
        for check in checks:
            match = [row for row in check.horizons if row.years == year and row.kind == "redemption"]
            if match:
                filed.append(abs(match[0].difference) <= 1)
        passed = sum(1 for ok in filed if ok)
        lines.append(f"| {year} year | {passed} | {len(filed)} | {_share(passed, len(filed))} |")
    lines.append("")
    return lines


def _class_type_section(checks: list[ExampleCheck]) -> list[str]:
    lines = [
        "## Pass rate by class type",
        "",
        "A class passes when every filed example year, including a no-redemption column, is within $1.",
        "",
        "| Class type | Within $1 | Classes | Share |",
        "| --- | --- | --- | --- |",
    ]
    seen = {(check.class_type or "") for check in checks}
    order = list(CLASS_TYPES) + sorted(seen - set(CLASS_TYPES) - {""})
    for class_type in order:
        group = [check for check in checks if (check.class_type or "") == class_type]
        if not group and class_type not in CLASS_TYPES:
            continue
        passed = sum(1 for check in group if check.within_one_dollar)
        lines.append(f"| {class_type} | {passed} | {len(group)} | {_share(passed, len(group))} |")
    lines.append("")
    return lines


def _conversion_section(checks: list[ExampleCheck]) -> list[str]:
    class_c = [check for check in checks if (check.class_type or "").upper() == "C"]
    lines = [
        "## Class C conversion",
        "",
        "Stated means the filing gives a period. Assumed means nothing was found, so the",
        "check uses 8 years. No conversion means the filing says the shares do not convert,",
        "or the series has no loaded Class A.",
        "",
        "| | Classes | Within $1 |",
        "| --- | --- | --- |",
    ]
    labels = (("stated", "Stated"), ("assumed", "Assumed"), ("no", "No conversion"))
    for kind, label in labels:
        group = [check for check in class_c if check.conversion_kind == kind]
        passed = sum(1 for check in group if check.within_one_dollar)
        lines.append(f"| {label} | {len(group)} | {passed} |")
    stated = [check for check in class_c if check.conversion_kind == "stated"]
    if stated:
        detail = ", ".join(f"{check.ticker or check.class_id} ({check.assumption})" for check in stated)
        lines.append("")
        lines.append(f"Stated periods: {detail}.")
    lines.append("")
    return lines


def _precision_section(ratio_precision: dict | None, checks: list[ExampleCheck]) -> list[str]:
    lines = ["## Expense ratio precision", ""]
    if not ratio_precision:
        lines.append("dcml was not read from facts.")
        lines.append("")
        return lines
    lines.append(
        f"{ratio_precision['finer']} of {ratio_precision['facts']} current "
        "ExpensesOverAssets and NetExpensesOverAssets facts have dcml greater than 4."
    )
    used = sum(1 for check in checks if check.source == "fee table text")
    lines.append(
        f"{used} classes use a fee-table total with more decimals in the check only "
        "(source = fee table text). The stored fact is unchanged."
    )
    lines.append(
        "A cost miss that still uses a stored ratio with dcml greater than 4 is grouped as "
        f"\"{ROUNDED_RATIO}\"."
    )
    lines.append("")
    return lines


def _cause_section(checks: list[ExampleCheck]) -> list[str]:
    rest = [check for check in checks if not check.within_one_dollar]
    groups: dict[str, list[ExampleCheck]] = {}
    for check in rest:
        groups.setdefault(check.cause or "5% return net of the expense ratio", []).append(check)
    lines = [
        "## Misses by likely cause",
        "",
        "| Likely cause | Classes | Tickers |",
        "| --- | --- | --- |",
    ]
    if not groups:
        lines.append("| — | 0 | none |")
    ordered = sorted(groups, key=lambda cause: (-len(groups[cause]), cause))
    for cause in ordered:
        tickers = ", ".join(check.ticker or check.class_id for check in groups[cause])
        lines.append(f"| {cause} | {len(groups[cause])} | {tickers} |")
    lines.append("")
    return lines


def _show_ratio(value: Decimal) -> str:
    return format(value.quantize(Decimal("0.00000001"), rounding=ROUND_HALF_UP), "f")


def _shown_note(check: ExampleCheck) -> str:
    if check.source:
        return f"{check.note} source = {check.source}".strip()
    return check.note


def _diagnose_section(checks: list[ExampleCheck], tickers: tuple[str, ...]) -> list[str]:
    if not tickers:
        return []
    by_ticker = {(check.ticker or "").upper(): check for check in checks}
    lines = [
        "## Diagnosed classes",
        "",
        "Inputs as used in the check, and the filed example against that result.",
        "",
    ]
    for ticker in tickers:
        check = by_ticker.get(ticker.upper())
        lines.append(f"### {ticker}")
        lines.append("")
        if check is None:
            lines.append("This ticker is not in the loaded classes.")
            lines.append("")
            continue
        if check.effective_date is None:
            effective = "none"
        elif check.effective_from_filing_date:
            effective = f"none; counted from the filing date {check.effective_date.isoformat()}"
        else:
            effective = check.effective_date.isoformat()
        waiver = "none" if check.waiver_end is None else check.waiver_end.isoformat()
        ratios = ", ".join(
            f"year {index}: {_show_ratio(ratio)}" for index, ratio in enumerate(check.ratios_used, start=1)
        )
        lines.append(f"Assumption: {check.assumption or '—'}")
        lines.append(f"Effective date: {effective}")
        lines.append(f"Waiver end: {waiver}")
        lines.append(f"Ratios: {ratios or '—'}")
        if check.source:
            lines.append(f"source = {check.source}")
        lines.append("")
        if not check.horizons:
            lines.append(check.note or "not computable")
            lines.append("")
            continue
        lines.append("| Years | Column | Filed | Computed | Difference |")
        lines.append("| --- | --- | --- | --- | --- |")
        for row in check.horizons:
            lines.append(
                f"| {row.years} | {row.kind} | {row.filed.quantize(_DOLLAR)} | "
                f"{row.computed.quantize(_DOLLAR)} | {row.difference.quantize(_DOLLAR)} |"
            )
        lines.append("")
    return lines


def _fxaix_section(fxaix: dict | None, checks: list[ExampleCheck]) -> list[str]:
    lines = ["## FXAIX precision (C000100045)", ""]
    if not fxaix:
        lines.append("The raw num.tsv row was not read.")
        lines.append("")
        return lines
    lines.append(
        f"From `{fxaix['zip_name']}` num.tsv, accession {fxaix['accession']}, "
        f"class C000100045, tag {fxaix['tag']}."
    )
    lines.append(f"Raw value `{fxaix['value']}`, dcml `{fxaix['dcml']}`.")
    match = next((check for check in checks if check.class_id == "C000100045"), None)
    redemption = [row for row in (match.horizons if match else ()) if row.kind == "redemption"]
    if redemption:
        filed = ", ".join(f"${row.filed.quantize(_DOLLAR)}" for row in redemption)
        computed = ", ".join(f"${row.computed.quantize(_DOLLAR)}" for row in redemption)
        lines.append(f"Filed redemption examples: {filed}. Computed from that raw value: {computed}.")
    lines.append("")
    return lines

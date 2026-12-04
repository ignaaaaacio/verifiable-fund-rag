"""Fixed read-only SQL templates over current-filing facts.

Parameters are bound. Nothing is interpolated into the SQL. Every template runs
inside `SET TRANSACTION READ ONLY`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.engine import Connection

from app.costs import cost_at_amount

COLUMNS = """
    f.id AS fact_id,
    f.value AS value,
    f.unit AS unit,
    f.tag AS tag,
    f.dcml AS dcml,
    f.period AS period,
    f.dims AS dims,
    f.class_id AS class_id,
    f.series_id AS series_id,
    fi.accession_number AS accession_number,
    fi.filed_at AS filed_at,
    fi.cik AS cik
"""

_FROM = """
    FROM facts f
    JOIN filings fi ON fi.id = f.filing_id AND fi.is_current
"""

_BEFORE_TAX = """
    AND f.tag = 'AvgAnnlRtrPct'
    AND f.period IN ('1y', '5y', '10y')
    AND (CAST(:period AS text) IS NULL OR f.period = :period)
    AND COALESCE(f.dims->>'PerformanceMeasure', '') IN ('', 'ReturnBeforeTaxes')
"""

_AFTER_TAX = """
    AND f.tag = 'AvgAnnlRtrPct'
    AND f.period IN ('1y', '5y', '10y')
    AND (CAST(:period AS text) IS NULL OR f.period = :period)
    AND replace(lower(COALESCE(f.dims->>'PerformanceMeasure', '')), ' ', '') LIKE '%aftertax%'
"""

_BENCHMARK = """
    AND f.tag = 'AvgAnnlRtrPct'
    AND f.period IN ('1y', '5y', '10y')
    AND (CAST(:period AS text) IS NULL OR f.period = :period)
    AND COALESCE(f.dims->>'PerformanceMeasure', '') <> ''
    AND COALESCE(f.dims->>'PerformanceMeasure', '') <> 'ReturnBeforeTaxes'
    AND replace(lower(f.dims->>'PerformanceMeasure'), ' ', '') NOT LIKE '%aftertax%'
"""

_FEE_TAGS = (
    "ExpensesOverAssets",
    "NetExpensesOverAssets",
    "ManagementFeesOverAssets",
    "DistributionAndService12b1FeesOverAssets",
    "OtherExpensesOverAssets",
    "FeeWaiverOrReimbursementOverAssets",
    "AcquiredFundFeesAndExpensesOverAssets",
    "MaximumSalesChargeImposedOnPurchasesOverOfferingPrice",
    "MaximumCumulativeSalesChargeOverOfferingPrice",
    "MaximumDeferredSalesChargeOverOfferingPrice",
    "MaximumDeferredSalesChargeOverOther",
    "MaximumSalesChargeOnReinvestedDividendsAndDistributionsOverOther",
    "RedemptionFeeOverRedemption",
    "ExpenseBreakpointMinimumInvestmentRequiredAmount",
    "ExpenseExampleYear01",
    "ExpenseExampleYear03",
    "ExpenseExampleYear05",
    "ExpenseExampleYear10",
    "ExpenseExampleNoRedemptionYear01",
    "ExpenseExampleNoRedemptionYear03",
    "ExpenseExampleNoRedemptionYear05",
    "ExpenseExampleNoRedemptionYear10",
)

_EXAMPLE_TAGS = (
    "ExpenseExampleYear01",
    "ExpenseExampleYear03",
    "ExpenseExampleYear05",
    "ExpenseExampleYear10",
    "ExpenseExampleNoRedemptionYear01",
    "ExpenseExampleNoRedemptionYear03",
    "ExpenseExampleNoRedemptionYear05",
    "ExpenseExampleNoRedemptionYear10",
)

_SENTINEL = ""
_NAMES = re.compile(r":([a-z_][a-z0-9_]*)\b")


@dataclass(frozen=True)
class Template:
    name: str
    description: str
    parameters: tuple[str, ...]
    sql: str | None


def _tags(tags: tuple[str, ...]) -> str:
    return ", ".join(f"'{tag}'" for tag in tags)


def _class_tag(tags: tuple[str, ...]) -> str:
    return f"""
        SELECT {COLUMNS}
        {_FROM}
        WHERE f.class_id = :class_id
          AND f.tag IN ({_tags(tags)})
        ORDER BY f.tag, f.id
    """


def _series_or_class(tags: tuple[str, ...]) -> str:
    return f"""
        SELECT {COLUMNS}
        {_FROM}
        WHERE f.tag IN ({_tags(tags)})
          AND (
            f.class_id = :class_id
            OR (
              f.class_id IS NULL
              AND f.series_id = (SELECT series_id FROM share_classes WHERE class_id = :class_id)
            )
          )
        ORDER BY f.tag, f.id
    """


TEMPLATES: dict[str, Template] = {
    "expense_ratio": Template(
        "expense_ratio",
        "Gross expense ratio and the net expense ratio when the fund files one.",
        ("class_id",),
        _class_tag(("ExpensesOverAssets", "NetExpensesOverAssets")),
    ),
    "management_fee": Template(
        "management_fee",
        "Management fee as a share of assets.",
        ("class_id",),
        _class_tag(("ManagementFeesOverAssets",)),
    ),
    "distribution_12b1_fee": Template(
        "distribution_12b1_fee",
        "Distribution and service (12b-1) fee as a share of assets.",
        ("class_id",),
        _class_tag(("DistributionAndService12b1FeesOverAssets",)),
    ),
    "other_expenses": Template(
        "other_expenses",
        "Other expenses as a share of assets.",
        ("class_id",),
        _class_tag(("OtherExpensesOverAssets",)),
    ),
    "fee_waiver": Template(
        "fee_waiver",
        "Fee waiver or expense reimbursement as a share of assets.",
        ("class_id",),
        _class_tag(("FeeWaiverOrReimbursementOverAssets",)),
    ),
    "acquired_fund_fees": Template(
        "acquired_fund_fees",
        "Acquired fund fees and expenses as a share of assets.",
        ("class_id",),
        _class_tag(("AcquiredFundFeesAndExpensesOverAssets",)),
    ),
    "expense_example": Template(
        "expense_example",
        "Filed cost of a $10,000 investment over 1, 3, 5, and 10 years, with and without redemption when both are filed.",
        ("class_id",),
        _class_tag(_EXAMPLE_TAGS),
    ),
    "max_front_load": Template(
        "max_front_load",
        "Maximum front-end sales charge on purchases, or the cumulative sales charge when that is what the fund filed.",
        ("class_id",),
        _class_tag((
            "MaximumSalesChargeImposedOnPurchasesOverOfferingPrice",
            "MaximumCumulativeSalesChargeOverOfferingPrice",
        )),
    ),
    "max_deferred_load": Template(
        "max_deferred_load",
        "Maximum deferred sales charge.",
        ("class_id",),
        _class_tag(("MaximumDeferredSalesChargeOverOfferingPrice", "MaximumDeferredSalesChargeOverOther")),
    ),
    "breakpoint_threshold": Template(
        "breakpoint_threshold",
        "Investment amount at which a front-end sales-charge discount starts. Series-level rows are included. The amount is not the discounted rate.",
        ("class_id",),
        _series_or_class(("ExpenseBreakpointMinimumInvestmentRequiredAmount",)),
    ),
    "fee_table": Template(
        "fee_table",
        "Fee and expense-example rows for one class, including a series-level breakpoint when one is filed.",
        ("class_id",),
        _series_or_class(_FEE_TAGS),
    ),
    "avg_annual_return": Template(
        "avg_annual_return",
        "Average annual total return over 1, 5, and 10 years before taxes.",
        ("class_id", "period"),
        f"""
        SELECT {COLUMNS}
        {_FROM}
        WHERE f.class_id = :class_id
        {_BEFORE_TAX}
        ORDER BY f.period, f.id
        """,
    ),
    "after_tax_returns": Template(
        "after_tax_returns",
        "Average annual return after taxes on distributions, and after taxes on distributions and sale.",
        ("class_id", "period"),
        f"""
        SELECT {COLUMNS}
        {_FROM}
        WHERE f.class_id = :class_id
        {_AFTER_TAX}
        ORDER BY f.period, f.id
        """,
    ),
    "benchmark_returns": Template(
        "benchmark_returns",
        "Average annual return rows whose performance measure is a benchmark index.",
        ("class_id", "period"),
        f"""
        SELECT {COLUMNS}
        {_FROM}
        WHERE f.class_id = :class_id
        {_BENCHMARK}
        ORDER BY f.period, f.id
        """,
    ),
    "return_vs_benchmark": Template(
        "return_vs_benchmark",
        "Before-tax 1/5/10-year return next to the benchmark rows filed for the same class.",
        ("class_id", "period"),
        f"""
        SELECT {COLUMNS}
        {_FROM}
        WHERE f.class_id = :class_id
          AND f.tag = 'AvgAnnlRtrPct'
          AND f.period IN ('1y', '5y', '10y')
          AND (CAST(:period AS text) IS NULL OR f.period = :period)
          AND replace(lower(COALESCE(f.dims->>'PerformanceMeasure', '')), ' ', '') NOT LIKE '%aftertax%'
        ORDER BY f.period, f.id
        """,
    ),
    "compare_classes_metric": Template(
        "compare_classes_metric",
        "One fee or return tag across two to four share classes.",
        ("class_ids", "metric", "period"),
        f"""
        SELECT {COLUMNS}
        {_FROM}
        WHERE f.class_id IN (:class_id_1, :class_id_2, :class_id_3, :class_id_4)
          AND f.tag = :metric
          AND (CAST(:period AS text) IS NULL OR f.period = :period)
        ORDER BY f.class_id, f.tag, f.id
        """,
    ),
    "fund_classes": Template(
        "fund_classes",
        "Share classes loaded for the fund, with tickers and class types.",
        ("class_id",),
        """
        SELECT
            NULL::bigint AS fact_id,
            NULL::numeric AS value,
            NULL::text AS unit,
            NULL::text AS tag,
            NULL::text AS period,
            '{}'::jsonb AS dims,
            sc.class_id AS class_id,
            sc.series_id AS series_id,
            NULL::text AS accession_number,
            NULL::date AS filed_at,
            sc.ticker AS ticker,
            sc.name AS class_name,
            sc.class_type AS class_type,
            sc.is_main AS is_main,
            funds.name AS fund_name
        FROM share_classes sc
        JOIN funds ON funds.series_id = sc.series_id
        WHERE sc.series_id = (SELECT series_id FROM share_classes WHERE class_id = :class_id)
        ORDER BY sc.is_main DESC, sc.ticker, sc.class_id
        """,
    ),
    "cost_at_amount": Template(
        "cost_at_amount",
        "Computed cost of an investment at the maximum front-end sales charge, labeled before breakpoint discounts when a threshold at or below the amount is filed.",
        ("class_id", "amount", "years"),
        None,
    ),
}


def _begin_readonly(conn: Connection) -> None:
    # A pooled connection may already have run a ping. Roll that back so
    # SET TRANSACTION is the first statement of the next transaction.
    conn.rollback()
    conn.execute(text("SET TRANSACTION READ ONLY"))


def run_readonly(conn: Connection, sql: str, params: dict | None = None) -> list[dict]:
    """Run `sql` in a read-only transaction. Writes fail."""
    _begin_readonly(conn)
    result = conn.execute(text(sql), params or {})
    if not result.returns_rows:
        return []
    return [dict(row) for row in result.mappings()]


def execute_template(conn: Connection, name: str, **params) -> list[dict]:
    """Run one registered template. `conn` must not already have started a transaction."""
    template = TEMPLATES[name]
    if name == "cost_at_amount":
        _begin_readonly(conn)
        amount = params.get("amount")
        years = params.get("years")
        if amount is None or years is None:
            raise ValueError("cost_at_amount needs amount and years")
        if not params.get("class_id"):
            raise ValueError("cost_at_amount needs a share class")
        return [cost_at_amount(conn, params["class_id"], Decimal(str(amount)), int(years))]
    if template.sql is None:
        raise ValueError(f"template {name} has no SQL")
    binds = _params(name, template.sql, params)
    return run_readonly(conn, template.sql, binds)


def _params(name: str, sql: str, params: dict) -> dict:
    if not params.get("class_id") and name != "compare_classes_metric":
        raise ValueError(f"{name} needs a share class")
    if name == "compare_classes_metric":
        class_ids = list(dict.fromkeys(params.get("class_ids") or []))
        if not 2 <= len(class_ids) <= 4:
            raise ValueError("compare_classes_metric needs 2 to 4 share classes")
        padded = class_ids + [_SENTINEL] * (4 - len(class_ids))
        params = {
            **params,
            "class_id_1": padded[0],
            "class_id_2": padded[1],
            "class_id_3": padded[2],
            "class_id_4": padded[3],
            "metric": params.get("metric") or "ExpensesOverAssets",
            "period": params.get("period"),
        }
    needed = set(_NAMES.findall(sql))
    return {key: params.get(key) for key in needed}

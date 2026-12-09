"""Number path: resolver, read-only templates, expense-example math, and gate G2."""

import os
from datetime import date
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlparse

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from app.costs import (
    CUMULATIVE_LOAD,
    DEFERRED_OTHER,
    FRONT_LOAD,
    ExampleCheck,
    HorizonDiff,
    deferred_load_fact,
    dcml_is_finer_than_four,
    example_cost,
    fee_table_ratios,
    front_load_fact,
    parse_conversion,
    ratio_schedule,
    rounds_to_stored,
    render_cost_report,
)
from app.gates import g2_check
from app.main import app
from app.resolve import resolve
from app.templates import TEMPLATES, _params, execute_template, run_readonly

client = TestClient(app)
ROOT = Path(__file__).resolve().parents[2]

AGTHX = "C000025064"
GFACX = "C000025071"
VTSAX = "C000007806"
GFA = "S000009228"
VANGUARD = "S000002848"
ACCESSION = "0000051931-26-001095"

TEMPLATE_NAMES = {
    "expense_ratio",
    "management_fee",
    "distribution_12b1_fee",
    "other_expenses",
    "fee_waiver",
    "acquired_fund_fees",
    "expense_example",
    "max_front_load",
    "max_deferred_load",
    "breakpoint_threshold",
    "fee_table",
    "avg_annual_return",
    "after_tax_returns",
    "benchmark_returns",
    "return_vs_benchmark",
    "compare_classes_metric",
    "fund_classes",
    "cost_at_amount",
}


def _claim(text: str, fact_ids: list[int]) -> dict:
    return {"text": text, "cited_fact_ids": fact_ids, "cited_passage_ids": []}


def test_compare_template_binds_numbered_class_ids():
    sql = TEMPLATES["compare_classes_metric"].sql
    binds = _params("compare_classes_metric", sql, {"class_ids": ["A", "B"]})
    assert binds["class_id_1"] == "A"
    assert binds["class_id_2"] == "B"
    assert "class_id_3" in binds
    assert binds["metric"] == "ExpensesOverAssets"


def test_registry_lists_the_read_only_templates():
    assert set(TEMPLATES) == TEMPLATE_NAMES
    for template in TEMPLATES.values():
        assert template.description
        assert template.parameters
        if template.sql is None:
            continue
        upper = template.sql.upper()
        for word in ("INSERT", "UPDATE", "DELETE", "DROP", "ALTER"):
            assert word not in upper


def test_execute_sets_read_only_before_the_query():
    class Result:
        returns_rows = True

        def mappings(self):
            return [{"fact_id": 1}]

    class Conn:
        def execute(self, statement, params=None):
            self.statements.append(str(statement))
            return Result()

        def rollback(self):
            return None

        statements: list[str]

    conn = Conn()
    conn.statements = []
    rows = execute_template(conn, "expense_ratio", class_id="C1")
    assert "READ ONLY" in conn.statements[0].upper()
    assert "ExpensesOverAssets" in conn.statements[1]
    assert rows[0]["fact_id"] == 1


def test_front_load_prefers_the_purchases_tag():
    purchases = {"tag": FRONT_LOAD, "value": Decimal("0.0575"), "fact_id": 1}
    cumulative = {"tag": CUMULATIVE_LOAD, "value": Decimal("0.045"), "fact_id": 2}
    other = {"tag": DEFERRED_OTHER, "value": Decimal("0.01"), "fact_id": 3}
    assert front_load_fact([cumulative, purchases])["fact_id"] == 1
    assert front_load_fact([cumulative])["fact_id"] == 2
    assert deferred_load_fact([other])["fact_id"] == 3


def test_agthx_and_vtsax_examples_are_exact():
    assert [example_cost(year, Decimal("0.0058"), Decimal("0.0575")) for year in (1, 3, 5, 10)] == [
        Decimal(631),
        Decimal(750),
        Decimal(880),
        Decimal(1259),
    ]
    assert [example_cost(year, Decimal("0.0004")) for year in (1, 3, 5, 10)] == [
        Decimal(4),
        Decimal(13),
        Decimal(23),
        Decimal(51),
    ]


def test_gfacx_ten_year_example_is_1395():
    ratios = [Decimal("0.0133")] * 8 + [Decimal("0.0058")] * 2
    assert [example_cost(year, ratios[0], deferred_load=Decimal("0.01"), ratios=ratios) for year in (1, 3, 5, 10)] == [
        Decimal(235),
        Decimal(421),
        Decimal(729),
        Decimal(1395),
    ]


def test_dcml_above_four_marks_a_rounded_sec_ratio():
    assert dcml_is_finer_than_four(6)
    assert not dcml_is_finer_than_four(4)
    assert not dcml_is_finer_than_four(None)
    assert not dcml_is_finer_than_four(32767)


def test_conversion_parser_reads_the_stated_period():
    eight = parse_conversion("after eight years")
    digits = parse_conversion("8 years")
    ten = parse_conversion("10 years after purchase")
    refused = parse_conversion("do not convert")
    assert eight is not None and eight.converts and eight.after_years == Decimal(8)
    assert digits is not None and digits.converts and digits.after_years == Decimal(8)
    assert ten is not None and ten.converts and ten.after_years == Decimal(10)
    assert refused is not None and not refused.converts
    assert parse_conversion("convertible securities and Class A shares") is None


def test_fee_table_ratio_is_used_only_when_it_rounds_to_the_stored_fact():
    text = "Class A Management fees 0.25% Total annual fund operating expenses 0.580%"
    gross, net = fee_table_ratios(text, "Class A")
    assert gross == Decimal("0.580") / Decimal(100)
    assert net is None
    assert rounds_to_stored(gross, Decimal("0.0058"))
    assert not rounds_to_stored(Decimal("0.00015"), Decimal("0.0001"))


def test_waiver_and_conversion_schedules():
    no_date = ratio_schedule(Decimal("0.010"), Decimal("0.008"), True, None, None, None, None, years=3)
    assert no_date == [Decimal("0.008"), Decimal("0.010"), Decimal("0.010")]
    through_one_year = ratio_schedule(
        Decimal("0.010"),
        Decimal("0.008"),
        True,
        date(2026, 1, 1),
        date(2027, 1, 1),
        None,
        None,
        years=3,
    )
    assert through_one_year == [Decimal("0.008"), Decimal("0.010"), Decimal("0.010")]
    converted = ratio_schedule(Decimal("0.013"), None, False, None, None, Decimal(8), Decimal("0.006"))
    stayed = ratio_schedule(Decimal("0.013"), None, False, None, None, Decimal(10), Decimal("0.006"))
    assert stayed == [Decimal("0.013")] * 10
    assert converted[:8] == [Decimal("0.013")] * 8
    assert converted[8:] == [Decimal("0.006"), Decimal("0.006")]


def test_report_counts_classes_within_one_dollar_and_lists_the_rest():
    ok = ExampleCheck("C1", "VTSAX", "Vanguard", "Admiral", True, True, "gross expense ratio", "", ())
    missed = HorizonDiff(10, "redemption", Decimal(1395), Decimal(1597), Decimal(202), 9)
    bad = ExampleCheck(
        "C2", "GFACX", "Growth Fund", "Class C", True, False, "converts to A after 8 years",
        "A share-class conversion schedule is not a numeric fact.", (missed,),
        class_type="C",
        conversion_kind="stated",
        within_without_conversion=True,
    )
    report = render_cost_report([ok, bad], ratio_precision={"facts": 10, "finer": 2})
    assert "1 of 2 classes (50.0%) are within $1" in report
    assert "GFACX" in report
    assert "conversion schedule" in report
    assert "| Stated | 1 | 0 |" in report
    assert "| Assumed | 0 | 0 |" in report
    assert "| No conversion | 0 | 0 |" in report
    assert "2 of 10 current" in report
    assert "VTSAX" not in report.split("## Outside $1", 1)[1].split("## Year by year", 1)[0]


def test_g2_percent_dollar_and_missing_citation():
    facts = [
        {"fact_id": 1, "value": Decimal("0.0058"), "tag": "ExpensesOverAssets"},
        {"fact_id": 2, "value": Decimal("1259"), "tag": "ExpenseExampleYear10"},
    ]
    passed, failed = g2_check([_claim("The 10-year expense ratio is 0.58%.", [1])], facts)
    assert passed and failed == []
    passed, failed = g2_check([_claim("The expense ratio is 0.59%.", [1])], facts)
    assert not passed
    assert "0.59%" in failed[0]["reasons"][0]
    passed, failed = g2_check([_claim("The cost is $1,259.", [2])], facts)
    assert passed and failed == []
    million = [{"fact_id": 3, "value": Decimal("1000000"), "tag": "ExpenseBreakpointMinimumInvestmentRequiredAmount"}]
    passed, failed = g2_check([_claim("Discounts start at $1,000,000.", [3])], million)
    assert passed and failed == []
    waiver = [{"fact_id": 4, "value": Decimal("-0.0013"), "tag": "FeeWaiverOrReimbursementOverAssets"}]
    passed, failed = g2_check([_claim("The waiver is -0.13%.", [4])], waiver)
    assert passed and failed == []
    passed, failed = g2_check([_claim("The fund has a waiver of 0.13%.", [4])], waiver)
    assert passed and failed == []
    other = [{"fact_id": 6, "value": Decimal("-0.0013"), "tag": "ExpensesOverAssets"}]
    passed, failed = g2_check([_claim("The expense ratio is 0.13%.", [6])], other)
    assert not passed
    breakpoint = [{"fact_id": 5, "value": Decimal("50000"), "tag": "ExpenseBreakpointMinimumInvestmentRequiredAmount"}]
    passed, failed = g2_check(
        [_claim("Sales-charge discounts for the S&P 500 Index Fund start at $50,000.", [5])],
        breakpoint,
    )
    assert passed and failed == []
    compared = [
        {"fact_id": 7, "value": Decimal("0.0001"), "tag": "ExpensesOverAssets"},
        {"fact_id": 8, "value": Decimal("0.0004"), "tag": "ExpensesOverAssets"},
    ]
    passed, failed = g2_check(
        [
            _claim(
                "Fidelity 500 Index Fund (FXAIX) has the lower expense ratio: 0.01%, "
                "compared with 0.04% for Vanguard 500 Index Fund (VFIAX).",
                [7, 8],
            )
        ],
        compared,
    )
    assert passed and failed == []
    passed, failed = g2_check([_claim("The expense ratio is 0.58%.", [])], facts)
    assert not passed
    assert "cited fact" in failed[0]["reasons"][0]


def test_g2_computed_cost_passes_only_when_recomputed():
    ratio = Decimal("0.0004")
    cost = example_cost(10, ratio)
    facts = [{"fact_id": 1, "value": ratio, "tag": "ExpensesOverAssets"}]
    passed, failed = g2_check([_claim(f"The 10-year cost of $10,000 is ${cost}.", [1])], facts)
    assert passed and failed == []
    passed, failed = g2_check([_claim("The 10-year cost of $10,000 is $80.", [1])], facts)
    assert not passed
    assert any("recomputed" in reason for reason in failed[0]["reasons"])
    other = [{"fact_id": 1, "value": Decimal("0.0058"), "tag": "ExpensesOverAssets"}]
    passed, _failed = g2_check([_claim(f"The 10-year cost of $10,000 is ${cost}.", [1])], other)
    assert not passed


def test_facts_route_rejects_unknown_input_without_a_database():
    assert "/v1/facts" in client.get("/openapi.json").json()["paths"]
    assert client.get("/v1/facts").status_code == 422
    assert client.get("/v1/facts", params={"template": "not_a_template", "ticker": "AGTHX"}).status_code == 422
    assert client.get("/v1/facts", params={"template": "expense_ratio"}).status_code == 422
    assert client.get("/v1/facts", params={"template": "cost_at_amount", "ticker": "AGTHX"}).status_code == 422
    assert client.get(
        "/v1/facts", params={"template": "compare_classes_metric", "ticker": "AGTHX"}
    ).status_code == 422


def _local_test_url() -> str:
    url = os.environ.get("TEST_DATABASE_URL", "")
    if not url:
        pytest.skip("TEST_DATABASE_URL is not set")
    host = (urlparse(url).hostname or "").lower()
    if host not in {"localhost", "127.0.0.1", "::1"}:
        pytest.skip("TEST_DATABASE_URL is not a local database")
    if url.startswith("postgresql://"):
        return "postgresql+psycopg://" + url[len("postgresql://") :]
    return url


def _apply(conn) -> None:
    for name in ("001_init.sql", "002_loader.sql", "003_fact_precision.sql"):
        raw = (ROOT / "db" / "migrations" / name).read_text(encoding="utf-8")
        kept = [line for line in raw.splitlines() if not line.strip().startswith("--")]
        for statement in "\n".join(kept).split(";"):
            sql = statement.strip()
            if sql:
                conn.execute(text(sql))


def _reset(conn) -> None:
    for table in (
        "citations",
        "answers",
        "questions",
        "audit_log",
        "eval_runs",
        "passages",
        "facts",
        "share_classes",
        "funds",
        "filings",
    ):
        conn.execute(text(f"DROP TABLE IF EXISTS {table} CASCADE"))
    _apply(conn)


def _fact(conn, filing_id, series_id, class_id, tag, value, unit="pure", period=None, dims="{}"):
    conn.execute(
        text(
            """
            INSERT INTO facts (
                filing_id, series_id, class_id, tag, raw_tag, value, unit, period, dims
            )
            VALUES (
                :filing_id, :series_id, :class_id, :tag, :tag, :value, :unit, :period,
                CAST(:dims AS jsonb)
            )
            """
        ),
        {
            "filing_id": filing_id,
            "series_id": series_id,
            "class_id": class_id,
            "tag": tag,
            "value": value,
            "unit": unit,
            "period": period,
            "dims": dims,
        },
    )


@pytest.fixture()
def seeded():
    engine = create_engine(_local_test_url())
    with engine.begin() as conn:
        _reset(conn)
        conn.execute(
            text(
                """
                INSERT INTO funds (series_id, cik, name, main_class_id) VALUES
                (:gfa, '51931', 'GROWTH FUND OF AMERICA', :agthx),
                (:van, '36405', 'Vanguard 500 Index Fund', :vtsax)
                """
            ),
            {"gfa": GFA, "van": VANGUARD, "agthx": AGTHX, "vtsax": VTSAX},
        )
        conn.execute(
            text(
                """
                INSERT INTO share_classes (class_id, series_id, name, ticker, class_type, is_main) VALUES
                (:agthx, :gfa, 'Class A', 'AGTHX', 'A', TRUE),
                (:gfacx, :gfa, 'Class C', 'GFACX', 'C', FALSE),
                (:vtsax, :van, 'Admiral Shares', 'VTSAX', 'investor', TRUE)
                """
            ),
            {"gfa": GFA, "van": VANGUARD, "agthx": AGTHX, "gfacx": GFACX, "vtsax": VTSAX},
        )
        current = conn.execute(
            text(
                """
                INSERT INTO filings (accession_number, cik, filed_at, taxonomy, data_release, is_current)
                VALUES (:accession, '51931', '2026-10-30', 'oef', 'test', TRUE)
                RETURNING id
                """
            ),
            {"accession": ACCESSION},
        ).scalar_one()
        old = conn.execute(
            text(
                """
                INSERT INTO filings (accession_number, cik, filed_at, taxonomy, data_release, is_current)
                VALUES ('0000051931-25-000001', '51931', '2025-10-30', 'oef', 'test', FALSE)
                RETURNING id
                """
            )
        ).scalar_one()
        for tag, value, unit in (
            ("ExpensesOverAssets", "0.0058", "pure"),
            ("ManagementFeesOverAssets", "0.0025", "pure"),
            ("DistributionAndService12b1FeesOverAssets", "0.0024", "pure"),
            ("OtherExpensesOverAssets", "0.0009", "pure"),
            ("AcquiredFundFeesAndExpensesOverAssets", "0", "pure"),
            ("MaximumSalesChargeImposedOnPurchasesOverOfferingPrice", "0.0575", "pure"),
            ("MaximumDeferredSalesChargeOverOfferingPrice", "0.0100", "pure"),
            ("ExpenseExampleYear01", "631", "USD"),
            ("ExpenseExampleYear03", "750", "USD"),
            ("ExpenseExampleYear05", "880", "USD"),
            ("ExpenseExampleYear10", "1259", "USD"),
        ):
            _fact(conn, current, GFA, AGTHX, tag, value, unit)
        _fact(conn, old, GFA, AGTHX, "ExpensesOverAssets", "0.9999", "pure")
        _fact(conn, current, GFA, None, "ExpenseBreakpointMinimumInvestmentRequiredAmount", "25000", "USD")
        _fact(conn, current, GFA, AGTHX, "AvgAnnlRtrPct", "0.1304", "pure", "1y", '{"PerformanceMeasure": "ReturnBeforeTaxes"}')
        _fact(conn, current, GFA, AGTHX, "AvgAnnlRtrPct", "0.1000", "pure", "5y", '{"PerformanceMeasure": "ReturnBeforeTaxes"}')
        _fact(conn, current, GFA, AGTHX, "AvgAnnlRtrPct", "0.1100", "pure", "10y", '{"PerformanceMeasure": "ReturnBeforeTaxes"}')
        _fact(conn, current, GFA, AGTHX, "AvgAnnlRtrPct", "0.0900", "pure", "1y", '{"PerformanceMeasure": "AfterTaxesOnDistributions"}')
        _fact(conn, current, GFA, AGTHX, "AvgAnnlRtrPct", "0.1200", "pure", "1y", '{"PerformanceMeasure": "SP500Index"}')
        _fact(conn, current, GFA, GFACX, "ExpensesOverAssets", "0.0133", "pure")
        _fact(conn, current, GFA, GFACX, "NetExpensesOverAssets", "0.0132", "pure")
        _fact(conn, current, GFA, GFACX, "FeeWaiverOrReimbursementOverAssets", "-0.0001", "pure")
        for tag, value in (
            ("ExpensesOverAssets", "0.0004"),
            ("MaximumSalesChargeImposedOnPurchasesOverOfferingPrice", "0"),
            ("ExpenseExampleYear01", "4"),
            ("ExpenseExampleYear03", "13"),
            ("ExpenseExampleYear05", "23"),
            ("ExpenseExampleYear10", "51"),
        ):
            unit = "USD" if tag.startswith("ExpenseExample") else "pure"
            _fact(conn, current, VANGUARD, VTSAX, tag, value, unit)
    return engine


def test_resolver_ticker_fund_name_class_and_unknown(seeded):
    with seeded.connect() as conn:
        assert [row.ticker for row in resolve("what is the expense ratio of agthx", conn)] == ["AGTHX"]
        assert [row.ticker for row in resolve("Growth Fund of America", conn)] == ["AGTHX"]
        assert [row.class_id for row in resolve("Growth Fund of America", conn)] == [AGTHX]
        assert [row.ticker for row in resolve("Growth Fund of America Class C", conn)] == ["GFACX"]
        assert [row.ticker for row in resolve("Vanguard 500", conn)] == ["VTSAX"]
        class_c = resolve("Class C", conn)
        assert [row.ticker for row in class_c] == ["GFACX"]
        assert resolve("Zzyzx Special Situations", conn) == []


def test_each_template_returns_a_fact_id_and_refuses_writes(seeded):
    plan = {
        "fee_waiver": {"class_id": GFACX},
        "compare_classes_metric": {"class_ids": [AGTHX, VTSAX]},
        "cost_at_amount": {"amount": Decimal(10000), "years": 10},
    }
    for name in TEMPLATES:
        params = {"class_id": AGTHX, "period": None, **plan.get(name, {})}
        with seeded.connect() as conn:
            rows = execute_template(conn, name, **params)
            conn.rollback()
        assert rows, name
        assert "fact_id" in rows[0], name
        for column in ("value", "unit", "tag", "period", "dims", "accession_number", "filed_at"):
            assert column in rows[0], name
        if name != "fund_classes":
            assert rows[0]["fact_id"] is not None, name
    with seeded.connect() as conn:
        ratios = execute_template(conn, "expense_ratio", class_id=AGTHX)
        conn.rollback()
    assert Decimal("0.9999") not in [row["value"] for row in ratios]
    assert Decimal("0.0058") in [row["value"] for row in ratios]
    with seeded.connect() as conn:
        before_tax = execute_template(conn, "avg_annual_return", class_id=AGTHX, period=None)
        conn.rollback()
    assert {row["value"] for row in before_tax} == {Decimal("0.1304"), Decimal("0.1000"), Decimal("0.1100")}
    with seeded.connect() as conn:
        priced = execute_template(conn, "cost_at_amount", class_id=AGTHX, amount=Decimal(25000), years=10)
        conn.rollback()
    assert priced[0]["computed"] is True
    assert priced[0]["label"] == "before breakpoint discounts"
    assert priced[0]["inputs"]
    assert all(item["fact_id"] for item in priced[0]["inputs"])
    with seeded.connect() as conn:
        with pytest.raises(Exception) as caught:
            run_readonly(conn, "INSERT INTO funds (series_id, cik, name) VALUES ('SNO', '1', 'Nope')")
        conn.rollback()
    message = str(caught.value).lower()
    if caught.value.__cause__ is not None:
        message += " " + str(caught.value.__cause__).lower()
    assert "read-only" in message or "read only" in message


def test_examples_for_agthx_and_vtsax_are_within_one_dollar(seeded):
    from app.costs import expense_example_check

    with seeded.connect() as conn:
        agthx = expense_example_check(AGTHX, conn)
        vtsax = expense_example_check(VTSAX, conn)
    agthx_10 = next(row for row in agthx.horizons if row.years == 10 and row.kind == "redemption")
    vtsax_10 = next(row for row in vtsax.horizons if row.years == 10 and row.kind == "redemption")
    assert agthx.computable and agthx.within_one_dollar
    assert vtsax.computable and vtsax.within_one_dollar
    assert agthx.assumption == "gross expense ratio"
    assert agthx_10.computed == Decimal(1259)
    assert vtsax_10.computed == Decimal(51)
    assert agthx_10.filed == Decimal(1259)
    assert vtsax_10.filed == Decimal(51)


def test_facts_endpoint_returns_agthx_expense_ratio(seeded, monkeypatch):
    monkeypatch.setattr("app.api.facts.get_engine", lambda: seeded)
    response = client.get("/v1/facts", params={"template": "expense_ratio", "ticker": "AGTHX"})
    assert response.status_code == 200
    rows = response.json()
    assert any(
        row["value"] == "0.0058" and row["accession_number"] == ACCESSION and row["fact_id"]
        for row in rows
    )
    missing = client.get("/v1/facts", params={"template": "expense_ratio", "ticker": "ZZZZZ"})
    assert missing.status_code == 404

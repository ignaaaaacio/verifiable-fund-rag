"""Loader tests. The database test runs only when TEST_DATABASE_URL points at localhost."""

import os
import sys
import zipfile
from datetime import date
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlparse

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import load_funds  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
NEW = "0000000001-26-000010"
OLD = "0000000001-26-000001"
SERIES = "S000000001"
CLASS = "C000000001"


def test_parse_dcml_keeps_an_integer_scale():
    assert load_funds.parse_dcml("6") == 6
    assert load_funds.parse_dcml("4.0") == 4
    assert load_funds.parse_dcml("") is None
    assert load_funds.parse_dcml("32767") == 32767


def test_parse_waiver_date_accepts_the_filed_spellings():
    assert load_funds.parse_waiver_date("January 30, 2027") == date(2027, 1, 30)
    assert load_funds.parse_waiver_date("April30, 2027") == date(2027, 4, 30)
    assert load_funds.parse_waiver_date("November 30, 2027.") == date(2027, 11, 30)
    assert load_funds.parse_waiver_date("2027-12-31") == date(2027, 12, 31)
    assert load_funds.parse_waiver_date("") is None
    assert load_funds.waiver_date_number(date(2027, 1, 30)) == Decimal("20270130")


def test_parse_otherdims():
    assert load_funds.parse_otherdims("PerformanceMeasure=SP500Index;") == {
        "PerformanceMeasure": "SP500Index"
    }
    assert load_funds.parse_otherdims("") == {}
    assert load_funds.parse_otherdims("A=1; B=2") == {"A": "1", "B": "2"}
    assert load_funds.parse_otherdims("dangling;") == {}


def test_period_from_qtrs_and_tag_name():
    assert load_funds.period_from_qtrs(4) == "1y"
    assert load_funds.period_from_qtrs("20") == "5y"
    assert load_funds.period_from_qtrs("40.0") == "10y"
    assert load_funds.period_from_qtrs("1") is None
    assert load_funds.period_from_qtrs(None) is None
    assert load_funds.period_for("AverageAnnualReturnYear01", None) == "1y"
    assert load_funds.period_for("AverageAnnualReturnYear05", "1") == "5y"
    assert load_funds.period_for("AverageAnnualReturnYear10", None) == "10y"
    assert load_funds.period_for("AvgAnnlRtrPct", "4") == "1y"
    assert load_funds.period_for("ExpenseExampleYear10", "0") is None
    assert load_funds.period_for("ExpensesOverAssets", "1") is None
    assert load_funds.is_before_tax({"Class": "C1"}) is True
    assert load_funds.is_before_tax({"PerformanceMeasure": "ReturnBeforeTaxes"}) is True
    assert load_funds.is_before_tax({"PerformanceMeasure": "SP500Index"}) is False
    assert load_funds.is_before_tax({"PerformanceMeasure": "AfterTaxesOnDistributions"}) is False


def test_rename_map_keeps_unknown_tags():
    mapping = load_funds.load_tag_map(ROOT / "scripts" / "tag_map.csv")
    assert load_funds.rename_tag("AverageAnnualReturnYear01", mapping) == "AvgAnnlRtrPct"
    assert load_funds.rename_tag("AverageAnnualReturnYear10", mapping) == "AvgAnnlRtrPct"
    assert load_funds.rename_tag("ExpensesOverAssets", mapping) == "ExpensesOverAssets"


def test_strip_html_only_when_escaped():
    html_value = "<p>Fee is <b>1%</b>.</p>"
    assert load_funds.strip_html(html_value) == "Fee is 1%."
    assert "<" not in load_funds.strip_html("<div>Risk&amp;return</div>")
    assert "Risk&return" in load_funds.clean_text("<div>Risk&amp;return</div>", "1")
    assert load_funds.clean_text("<p>a  b</p>", "0") == "<p>a b</p>"


def test_chunk_text_overlap_and_short_text():
    assert load_funds.chunk_text("Just one sentence.") == ["Just one sentence."]
    sentences = [" ".join(f"s{n}w{i}" for i in range(10)) + "." for n in range(6)]
    chunks = load_funds.chunk_text(" ".join(sentences), size=30, overlap=10)
    assert len(chunks) == 3
    assert chunks[0] == " ".join(sentences[0:3])
    assert chunks[1] == " ".join(sentences[2:5])
    assert chunks[2] == " ".join(sentences[4:6])
    assert all(chunk.endswith(".") for chunk in chunks)


def test_select_filings_keeps_the_latest(tmp_path):
    path = tmp_path / "candidates.csv"
    path.write_text(
        "seriesid,classid,adsh,filed,source_zip,cik\n"
        "S1,C1,ZZZ,20250101,old.zip,1\n"
        "S1,C1,AAA,20260115,new.zip,1\n"
        "S9,C9,LATE,20261201,other.zip,9\n",
        encoding="utf-8",
    )
    chosen = load_funds.select_filings(path, {"C1"})
    assert set(chosen) == {"C1"}
    assert chosen["C1"]["adsh"] == "AAA"
    assert chosen["C1"]["source_zip"] == "new.zip"


def _synthetic(directory: Path) -> dict[str, Path]:
    zip_path = directory / "tiny_rr1.zip"
    sub = (
        "adsh\tcik\tname\tform\tfiled\teffdate\n"
        f"{NEW}\t123\tGrowth Fund\t485BPOS\t20260115\t20260120\n"
        f"{OLD}\t123\tGrowth Fund\t485BPOS\t20250101\t20250102\n"
    )
    num_header = "adsh\ttag\tversion\tqtrs\tuom\tseries\tclass\totherdims\tvalue\tdcml\n"
    num_rows = [
        (NEW, "ExpensesOverAssets", "oef/2026", "1", "pure", SERIES, CLASS, "", "0.0050"),
        (NEW, "ExpenseExampleYear01", "oef/2026", "4", "USD", SERIES, CLASS, "", "64"),
        (NEW, "ExpenseExampleYear03", "oef/2026", "12", "USD", SERIES, CLASS, "", "201"),
        (NEW, "ExpenseExampleYear05", "oef/2026", "20", "USD", SERIES, CLASS, "", "349"),
        (NEW, "ExpenseExampleYear10", "oef/2026", "40", "USD", SERIES, CLASS, "", "784"),
        (NEW, "AverageAnnualReturnYear01", "oef/2026", "", "pure", "", CLASS, "", "0.101"),
        (NEW, "AverageAnnualReturnYear05", "oef/2026", "20", "pure", SERIES, CLASS, "", "0.082"),
        (NEW, "AverageAnnualReturnYear10", "oef/2026", "40", "pure", SERIES, CLASS, "", "0.074"),
        (
            NEW,
            "AvgAnnlRtrPct",
            "oef/2026",
            "4",
            "pure",
            SERIES,
            CLASS,
            "PerformanceMeasure=SP500Index;",
            "0.120",
        ),
        (
            NEW,
            "AverageAnnualReturnYear01",
            "oef/2026",
            "4",
            "pure",
            SERIES,
            CLASS,
            "PerformanceMeasure=AfterTaxesonDistributions;",
            "0.080",
        ),
        (
            NEW,
            "ExpenseBreakpointMinimumInvestmentRequiredAmount",
            "oef/2026",
            "0",
            "USD",
            SERIES,
            "",
            "",
            "50000",
        ),
        (
            NEW,
            "ExpenseBreakpointMinimumInvestmentRequiredAmount",
            "oef/2026",
            "0",
            "USD",
            "",
            "",
            f"LegalEntity={SERIES};",
            "100000",
        ),
        (NEW, "ExpensesOverAssets", "0000000001-26-000010", "1", "pure", SERIES, CLASS, "", "9"),
        (OLD, "ExpensesOverAssets", "oef/2026", "1", "pure", SERIES, CLASS, "", "0.99"),
        (NEW, "ExpensesOverAssets", "oef/2026", "1", "pure", SERIES, "C000000099", "", "0.77"),
    ]
    padded = [row + ("4",) for row in num_rows]
    padded[0] = padded[0][:-1] + ("6",)
    num = num_header + "".join("\t".join(row) + "\n" for row in padded)
    risk = "<p>The fund <b>may</b> lose money.</p>"
    txt = (
        "adsh\ttag\tversion\tseries\tclass\tescaped\tvalue\n"
        f"{NEW}\tRiskTextBlock\toef/2026\t{SERIES}\t\t1\t{risk}\n"
        f"{NEW}\tFeeWaiverOrReimbursementOverAssetsDateOfTermination\toef/2026\t{SERIES}\t{CLASS}\t0\tJanuary 30, 2027\n"
        f"{NEW}\tObjectivePrimaryTextBlock\toef/2026\t{SERIES}\t\t0\tSeek growth.\n"
        f"{OLD}\tRiskTextBlock\toef/2026\t{SERIES}\t\t0\tOLD FILING risk.\n"
        f"{NEW}\tBarTextBlock\toef/2026\t{SERIES}\t\t0\tNot a kept tag.\n"
    )
    lab = (
        "adsh\ttag\tversion\tterse\tverbose\n"
        f"{NEW}\tExpensesOverAssets\toef/2026\tExpense ratio\tAnnual fund operating expenses\n"
    )
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("sub.tsv", sub)
        zf.writestr("num.tsv", num)
        zf.writestr("txt.tsv", txt)
        zf.writestr("lab.tsv", lab)

    universe = directory / "fund_universe.csv"
    universe.write_text(
        "rank,series_id,series_name,filer_name,cik,family,fund_type,main_class_id,"
        "main_class_type,ticker,net_assets,report_date\n"
        f"1,{SERIES},Growth Fund,Alpha,123,Alpha,active_equity,{CLASS},a,GRWAX,1000000000,2026-06-30\n",
        encoding="utf-8",
    )
    classes = directory / "share_classes.csv"
    classes.write_text(
        "series_id,class_id,class_name,class_type,ticker\n"
        f"{SERIES},{CLASS},Class A,a,GRWAX\n",
        encoding="utf-8",
    )
    candidates = directory / "candidates.csv"
    candidates.write_text(
        "seriesid,classid,adsh,filed,source_zip,cik\n"
        f"{SERIES},{CLASS},{OLD},20250101,tiny_rr1.zip,123\n"
        f"{SERIES},{CLASS},{NEW},20260115,tiny_rr1.zip,123\n",
        encoding="utf-8",
    )
    return {"zip": zip_path, "universe": universe, "classes": classes, "candidates": candidates}


def test_prepare_keeps_latest_filing_and_series_level_facts(tmp_path):
    paths = _synthetic(tmp_path)
    loaded, coverage = load_funds.prepare(
        [paths["zip"]],
        paths["universe"],
        paths["classes"],
        paths["candidates"],
        ROOT / "scripts" / "tag_map.csv",
        set(),
    )
    assert [item["adsh"] for item in loaded["filings"]] == [NEW]
    assert loaded["filings"][0]["taxonomy"] == "oef"
    assert loaded["filings"][0]["data_release"] == "tiny_rr1"
    values = {fact["value"] for fact in loaded["facts"]}
    assert Decimal("0.99") not in values
    assert Decimal("9") not in values
    assert Decimal("0.77") not in values
    ratio = next(fact for fact in loaded["facts"] if fact["raw_tag"] == "ExpensesOverAssets")
    assert ratio["label"] == "Expense ratio"
    assert ratio["value"] == Decimal("0.0050")
    renamed = next(
        fact
        for fact in loaded["facts"]
        if fact["raw_tag"] == "AverageAnnualReturnYear01" and fact["series_id"] == SERIES and not fact["dims"]
    )
    assert renamed["tag"] == "AvgAnnlRtrPct"
    assert renamed["period"] == "1y"
    assert renamed["class_id"] == CLASS
    breakpoints = [
        fact
        for fact in loaded["facts"]
        if fact["raw_tag"] == "ExpenseBreakpointMinimumInvestmentRequiredAmount"
    ]
    assert len(breakpoints) == 2
    assert all(fact["class_id"] is None and fact["series_id"] == SERIES for fact in breakpoints)
    assert {passage["content"] for passage in loaded["passages"]} == {
        "The fund may lose money.",
        "Seek growth.",
    }
    waiver_date = next(
        fact for fact in loaded["facts"] if fact["raw_tag"] == "FeeWaiverOrReimbursementOverAssetsDateOfTermination"
    )
    assert waiver_date["value"] == Decimal("20270130")
    assert waiver_date["unit"] == "date"
    assert waiver_date["class_id"] == CLASS
    assert waiver_date["dcml"] is None
    ratio = next(fact for fact in loaded["facts"] if fact["value"] == Decimal("0.0050"))
    assert ratio["dcml"] == 6
    assert coverage[0]["missing"] == []


def test_duplicate_chunks_from_different_documents_keep_the_main_class(tmp_path):
    zip_path = tmp_path / "tiny_rr1.zip"
    sub = (
        "adsh\tcik\tname\tform\tfiled\teffdate\n"
        f"{NEW}\t123\tGrowth Fund\t485BPOS\t20260115\t20260120\n"
    )
    num = "adsh\ttag\tversion\tqtrs\tuom\tseries\tclass\totherdims\tvalue\n"
    shared = "The fund may lose money."
    spaced = "The  fund   may  lose money."
    unique = "Class C has a contingent deferred sales charge."
    txt = (
        "adsh\ttag\tversion\tseries\tclass\tdocument\tescaped\tvalue\n"
        f"{NEW}\tRiskTextBlock\toef/2026\t{SERIES}\t\tClassCProspectus\t0\t{spaced}\n"
        f"{NEW}\tRiskTextBlock\toef/2026\t{SERIES}\t\tClassAProspectus\t0\t{shared}\n"
        f"{NEW}\tRiskTextBlock\toef/2026\t{SERIES}\t\tClassCProspectus\t0\t{unique}\n"
    )
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("sub.tsv", sub)
        zf.writestr("num.tsv", num)
        zf.writestr("txt.tsv", txt)
    universe = tmp_path / "fund_universe.csv"
    universe.write_text(
        "series_id,series_name,cik,main_class_id\n"
        f"{SERIES},Growth Fund,123,{CLASS}\n",
        encoding="utf-8",
    )
    classes = tmp_path / "share_classes.csv"
    classes.write_text(
        "series_id,class_id,class_name,class_type,ticker\n"
        f"{SERIES},{CLASS},Class A,A,GRWAX\n",
        encoding="utf-8",
    )
    candidates = tmp_path / "candidates.csv"
    candidates.write_text(
        "seriesid,classid,adsh,filed,source_zip,cik\n"
        f"{SERIES},{CLASS},{NEW},20260115,tiny_rr1.zip,123\n",
        encoding="utf-8",
    )
    loaded, _coverage = load_funds.prepare(
        [zip_path],
        universe,
        classes,
        candidates,
        ROOT / "scripts" / "tag_map.csv",
        set(),
    )
    assert loaded["passages_before"] == 3
    risks = [passage for passage in loaded["passages"] if passage["section"] == "principal_risk"]
    assert len(risks) == 2
    kept = next(passage for passage in risks if "lose money" in passage["content"])
    assert kept["document"] == "ClassAProspectus"
    assert kept["content"] == shared
    assert any("contingent deferred" in passage["content"] for passage in risks)


def _local_test_url() -> str:
    url = os.environ.get("TEST_DATABASE_URL", "")
    if not url:
        pytest.skip("TEST_DATABASE_URL is not set")
    host = (urlparse(url).hostname or "").lower()
    if host not in {"localhost", "127.0.0.1", "::1"}:
        pytest.skip("TEST_DATABASE_URL is not a local database")
    return url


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
        conn.execute(f"DROP TABLE IF EXISTS {table} CASCADE")


def _counts(conn) -> dict[str, int]:
    return {
        name: conn.execute(f"SELECT count(*) FROM {name}").fetchone()[0]
        for name in ("funds", "share_classes", "filings", "facts", "passages")
    }


def test_load_is_idempotent_and_facts_cite_the_filing(tmp_path):
    url = _local_test_url()
    import psycopg

    paths = _synthetic(tmp_path)
    loaded, _coverage = load_funds.prepare(
        [paths["zip"]],
        paths["universe"],
        paths["classes"],
        paths["candidates"],
        ROOT / "scripts" / "tag_map.csv",
        set(),
    )
    with psycopg.connect(url) as conn:
        _reset(conn)
        load_funds.apply_migrations(conn)
    load_funds.write_database(url, loaded)
    load_funds.write_database(url, loaded)
    with psycopg.connect(url) as conn:
        counts = _counts(conn)
        assert counts == {
            "funds": 1,
            "share_classes": 1,
            "filings": 1,
            "facts": 13,
            "passages": 2,
        }
        cited = conn.execute(
            """
            SELECT filings.accession_number
            FROM facts
            JOIN filings ON filings.id = facts.filing_id
            WHERE facts.raw_tag = 'ExpensesOverAssets'
            """
        ).fetchone()
        assert cited[0] == NEW
        blank = conn.execute(
            """
            SELECT class_id
            FROM facts
            WHERE raw_tag = 'ExpenseBreakpointMinimumInvestmentRequiredAmount'
            """
        ).fetchall()
        assert blank and all(row[0] is None for row in blank)
        embedding = conn.execute("SELECT bool_and(embedding IS NULL) FROM passages").fetchone()
        assert embedding[0] is True
        
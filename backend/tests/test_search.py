"""Search unit tests, API validation, and a Postgres integration test."""

import os
from pathlib import Path
from urllib.parse import urlparse

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from app.embed import QUERY_PREFIX
from app.main import app
from app.search import keyword_search, rrf_merge, vector_search, hybrid_search

client = TestClient(app)
ROOT = Path(__file__).resolve().parents[2]


def test_rrf_merge_order():
    ranked = rrf_merge([[1, 2, 3], [3, 2, 4]])
    assert [passage_id for passage_id, _score in ranked] == [3, 2, 1, 4]


def test_rrf_merge_tie_breaks_by_passage_id():
    ranked = rrf_merge([[20], [10]])
    assert [passage_id for passage_id, _score in ranked] == [10, 20]
    assert ranked[0][1] == ranked[1][1]


def test_rrf_merge_passage_in_one_list():
    ranked = rrf_merge([[4, 9], []])
    assert [passage_id for passage_id, _score in ranked] == [4, 9]
    assert ranked[0][1] == pytest.approx(1 / 61)
    assert ranked[1][1] == pytest.approx(1 / 62)


def test_rrf_merge_empty_lists():
    assert rrf_merge([]) == []
    assert rrf_merge([[], []]) == []


def test_vector_search_prefixes_the_query():
    seen: list[str] = []

    def fake_embed(texts: list[str]) -> list[list[float]]:
        seen.extend(texts)
        return [[1.0, 0.0]]

    class Result:
        def mappings(self):
            return []

    class Conn:
        def execute(self, statement, params):
            self.params = params
            self.sql = str(statement)
            return Result()

    conn = Conn()
    assert vector_search("fees", 3, embed=fake_embed, conn=conn) == []
    assert seen == [QUERY_PREFIX + "fees"]
    assert conn.params["qvec"].startswith("[1.00000000")
    assert "<=>" in conn.sql
    assert "is_current" in conn.sql


def test_search_requires_q_and_caps_k():
    missing = client.get("/v1/search")
    assert missing.status_code == 422
    too_many = client.get("/v1/search", params={"q": "foreign currency risk", "k": 21})
    assert too_many.status_code == 422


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
    for name in ("001_init.sql", "002_loader.sql", "003_fact_precision.sql", "004_enable_rls.sql"):
        raw = (ROOT / "db" / "migrations" / name).read_text(encoding="utf-8")
        kept = [line for line in raw.splitlines() if not line.strip().startswith("--")]
        for statement in "\n".join(kept).split(";"):
            sql = statement.strip()
            if sql:
                conn.execute(text(sql))


def _unit(index: int) -> list[float]:
    values = [0.0] * 384
    values[index] = 1.0
    return values


def _literal(values: list[float]) -> str:
    return "[" + ",".join(format(value, ".1f") for value in values) + "]"


def test_search_modes_skip_old_filings_and_honor_series():
    engine = create_engine(_local_test_url())
    seen: list[str] = []

    def fake_embed(texts: list[str]) -> list[list[float]]:
        seen.extend(texts)
        return [_unit(0) for _ in texts]

    with engine.begin() as conn:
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
        conn.execute(
            text(
                """
                INSERT INTO funds (series_id, cik, name) VALUES
                ('S1', '1', 'EuroPacific Growth Fund'),
                ('S2', '2', 'Other Fund')
                """
            )
        )
        current = conn.execute(
            text(
                """
                INSERT INTO filings (accession_number, cik, filed_at, taxonomy, data_release, is_current)
                VALUES ('0001-26-000001', '1', '2026-01-15', 'oef', 'test', TRUE)
                RETURNING id
                """
            )
        ).scalar_one()
        old = conn.execute(
            text(
                """
                INSERT INTO filings (accession_number, cik, filed_at, taxonomy, data_release, is_current)
                VALUES ('0001-25-000001', '1', '2025-01-15', 'oef', 'test', FALSE)
                RETURNING id
                """
            )
        ).scalar_one()
        rows = [
            (current, "S1", "principal_risk", "foreign currency risk in european markets", "RiskTextBlock", _unit(0)),
            (current, "S1", "strategy", "the fund invests in the total stock market", "StrategyNarrativeTextBlock", _unit(1)),
            (current, "S2", "principal_risk", "foreign currency risk", "RiskTextBlock", _unit(2)),
            (old, "S1", "principal_risk", "foreign currency risk from an old prospectus", "RiskTextBlock", _unit(0)),
        ]
        ids = []
        for filing_id, series_id, section, content, tag, vector in rows:
            ids.append(
                conn.execute(
                    text(
                        """
                        INSERT INTO passages (
                            filing_id, series_id, section, content, tag, chunk_index, embedding
                        )
                        VALUES (
                            :filing_id, :series_id, :section, :content, :tag, 0, CAST(:embedding AS vector)
                        )
                        RETURNING id
                        """
                    ),
                    {
                        "filing_id": filing_id,
                        "series_id": series_id,
                        "section": section,
                        "content": content,
                        "tag": tag,
                        "embedding": _literal(vector),
                    },
                ).scalar_one()
            )
    current_risk, strategy, other_risk, old_risk = ids

    with engine.connect() as conn:
        keyword = keyword_search("foreign currency risk", 5, conn=conn)
        keyword_ids = [hit.passage_id for hit in keyword]
        assert current_risk in keyword_ids
        assert other_risk in keyword_ids
        assert strategy not in keyword_ids
        assert old_risk not in keyword_ids
        matched = next(hit for hit in keyword if hit.passage_id == current_risk)
        assert matched.fund_name == "EuroPacific Growth Fund"
        assert matched.accession_number == "0001-26-000001"
        assert matched.section == "principal_risk"

        filtered = keyword_search("foreign currency risk", 5, series_ids=["S1"], conn=conn)
        assert [hit.passage_id for hit in filtered] == [current_risk]

        strategy_hits = keyword_search("invests", 5, sections=["strategy"], conn=conn)
        assert [hit.passage_id for hit in strategy_hits] == [strategy]

        vector = vector_search("foreign currency risk", 5, embed=fake_embed, conn=conn)
        vector_ids = [hit.passage_id for hit in vector]
        assert vector_ids[0] == current_risk
        assert old_risk not in vector_ids
        assert seen[0].startswith(QUERY_PREFIX)

        hybrid = hybrid_search("foreign currency risk", k=5, embed=fake_embed, conn=conn)
        hybrid_ids = [hit.passage_id for hit in hybrid]
        assert hybrid_ids[0] == current_risk
        assert old_risk not in hybrid_ids
        assert strategy in hybrid_ids

        limited = hybrid_search(
            "foreign currency risk",
            k=5,
            embed=fake_embed,
            series_ids=["S1"],
            conn=conn,
        )
        assert all(hit.series_id == "S1" for hit in limited)
        assert current_risk == limited[0].passage_id
        assert other_risk not in [hit.passage_id for hit in limited]

    engine.dispose()

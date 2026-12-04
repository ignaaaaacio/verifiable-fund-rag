"""Keyword, vector, and hybrid search over current filing passages."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime

from sqlalchemy import text
from sqlalchemy.engine import Connection

from app.db import get_engine
from app.embed import QUERY_PREFIX, embed_texts, vector_literal

Embedder = Callable[[list[str]], list[list[float]]]


@dataclass(frozen=True)
class Hit:
    passage_id: int
    score: float
    series_id: str | None
    class_id: str | None
    section: str
    tag: str | None
    chunk_index: int
    content: str
    accession_number: str
    filed_at: date
    fund_name: str
    cik: str | None = None


_COLUMNS = """
    passages.id AS passage_id,
    passages.series_id,
    passages.class_id,
    passages.section,
    passages.tag,
    passages.chunk_index,
    passages.content,
    filings.accession_number,
    filings.filed_at,
    filings.cik,
    funds.name AS fund_name
"""

_FROM = """
    FROM passages
    JOIN filings ON filings.id = passages.filing_id
    JOIN funds ON funds.series_id = passages.series_id
"""


def _using(conn: Connection | None, run):
    if conn is not None:
        return run(conn)
    with get_engine().connect() as owned:
        return run(owned)


def _add_in(clauses: list[str], params: dict, column: str, prefix: str, values: Sequence[str] | None) -> None:
    if not values:
        return
    names = []
    for index, value in enumerate(values):
        key = f"{prefix}_{index}"
        params[key] = value
        names.append(f":{key}")
    clauses.append(f"{column} IN ({', '.join(names)})")


def _where(
    series_ids: Sequence[str] | None,
    class_ids: Sequence[str] | None,
    sections: Sequence[str] | None,
) -> tuple[str, dict]:
    clauses = ["filings.is_current"]
    params: dict = {}
    _add_in(clauses, params, "passages.series_id", "series", series_ids)
    _add_in(clauses, params, "passages.class_id", "class", class_ids)
    _add_in(clauses, params, "passages.section", "section", sections)
    return " AND ".join(clauses), params


def _hit(row, score: float) -> Hit:
    filed_at = row["filed_at"]
    if isinstance(filed_at, datetime):
        filed_at = filed_at.date()
    return Hit(
        passage_id=row["passage_id"],
        score=float(score),
        series_id=row["series_id"],
        class_id=row["class_id"],
        section=row["section"],
        tag=row["tag"],
        chunk_index=row["chunk_index"],
        content=row["content"],
        accession_number=row["accession_number"],
        filed_at=filed_at,
        fund_name=row["fund_name"],
        cik=row.get("cik"),
    )


def keyword_search(
    q: str,
    k: int,
    *,
    series_ids: Sequence[str] | None = None,
    class_ids: Sequence[str] | None = None,
    sections: Sequence[str] | None = None,
    conn: Connection | None = None,
) -> list[Hit]:
    """Rank current passages by English web-search tsquery."""

    def run(connection: Connection) -> list[Hit]:
        where, params = _where(series_ids, class_ids, sections)
        params.update({"q": q, "k": k})
        rows = connection.execute(
            text(
                f"""
                SELECT {_COLUMNS},
                       ts_rank_cd(passages.tsv, websearch_to_tsquery('english', :q)) AS score
                {_FROM}
                WHERE {where}
                  AND passages.tsv @@ websearch_to_tsquery('english', :q)
                ORDER BY score DESC, passages.id
                LIMIT :k
                """
            ),
            params,
        ).mappings()
        return [_hit(row, row["score"]) for row in rows]

    return _using(conn, run)


def vector_search(
    q: str,
    k: int,
    *,
    series_ids: Sequence[str] | None = None,
    class_ids: Sequence[str] | None = None,
    sections: Sequence[str] | None = None,
    embed: Embedder | None = None,
    conn: Connection | None = None,
) -> list[Hit]:
    """Embed the query with the bge prefix and rank by cosine distance."""
    embedder = embed or embed_texts
    qvec = vector_literal(embedder([QUERY_PREFIX + q])[0])

    def run(connection: Connection) -> list[Hit]:
        where, params = _where(series_ids, class_ids, sections)
        params.update({"qvec": qvec, "k": k})
        rows = connection.execute(
            text(
                f"""
                SELECT {_COLUMNS},
                       1 - (passages.embedding <=> CAST(:qvec AS vector)) AS score
                {_FROM}
                WHERE {where}
                  AND passages.embedding IS NOT NULL
                ORDER BY passages.embedding <=> CAST(:qvec AS vector), passages.id
                LIMIT :k
                """
            ),
            params,
        ).mappings()
        return [_hit(row, row["score"]) for row in rows]

    return _using(conn, run)


def rrf_merge(lists: list[list[int]], k: int = 60) -> list[tuple[int, float]]:
    """Fuse ranked passage ids. Score is the sum of 1/(k + rank), rank starting at 1.

    A passage that appears in one list keeps only that list's term. Equal scores
    break by passage id, lowest first.
    """
    scores: dict[int, float] = {}
    for items in lists:
        seen: set[int] = set()
        for rank, passage_id in enumerate(items, start=1):
            if passage_id in seen:
                continue
            seen.add(passage_id)
            scores[passage_id] = scores.get(passage_id, 0.0) + 1.0 / (k + rank)
    return sorted(scores.items(), key=lambda item: (-item[1], item[0]))


def hybrid_search(
    q: str,
    k: int = 5,
    candidates: int = 50,
    *,
    series_ids: Sequence[str] | None = None,
    class_ids: Sequence[str] | None = None,
    sections: Sequence[str] | None = None,
    embed: Embedder | None = None,
    conn: Connection | None = None,
) -> list[Hit]:
    """Take the top candidates from keyword and vector search and fuse them with RRF."""

    def run(connection: Connection) -> list[Hit]:
        filters = {
            "series_ids": series_ids,
            "class_ids": class_ids,
            "sections": sections,
            "conn": connection,
        }
        keyword_hits = keyword_search(q, candidates, **filters)
        vector_hits = vector_search(q, candidates, embed=embed, **filters)
        by_id = {hit.passage_id: hit for hit in keyword_hits}
        by_id.update({hit.passage_id: hit for hit in vector_hits})
        ranking = rrf_merge(
            [
                [hit.passage_id for hit in keyword_hits],
                [hit.passage_id for hit in vector_hits],
            ]
        )
        return [replace(by_id[passage_id], score=score) for passage_id, score in ranking[:k]]

    return _using(conn, run)

"""Debug and evaluation search over current filing text."""

from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Query
from pydantic import BaseModel

from app.db import get_engine
from app.search import hybrid_search, keyword_search, vector_search

router = APIRouter(tags=["search"])


class SearchHit(BaseModel):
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


def _present(values: list[str] | None) -> list[str] | None:
    return values or None


@router.get("/search", response_model=list[SearchHit])
def search(
    q: Annotated[str, Query()],
    mode: Annotated[Literal["keyword", "vector", "hybrid"], Query()] = "hybrid",
    k: Annotated[int, Query(ge=1, le=20)] = 5,
    series_id: Annotated[list[str] | None, Query()] = None,
    section: Annotated[list[str] | None, Query()] = None,
) -> list[SearchHit]:
    series_ids = _present(series_id)
    sections = _present(section)
    with get_engine().connect() as conn:
        if mode == "keyword":
            hits = keyword_search(q, k, series_ids=series_ids, sections=sections, conn=conn)
        elif mode == "vector":
            hits = vector_search(q, k, series_ids=series_ids, sections=sections, conn=conn)
        else:
            hits = hybrid_search(q, k, series_ids=series_ids, sections=sections, conn=conn)
    return [SearchHit.model_validate(hit, from_attributes=True) for hit in hits]

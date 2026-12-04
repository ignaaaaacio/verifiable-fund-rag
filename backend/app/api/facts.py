"""Debug endpoint for the number-path templates."""

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query

from app.db import get_engine
from app.resolve import resolve
from app.templates import TEMPLATES, execute_template

router = APIRouter(tags=["facts"])


def present(value):
    """JSON-safe numbers, dates, and nested input lists."""
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, dict):
        return {key: present(item) for key, item in value.items()}
    if isinstance(value, list):
        return [present(item) for item in value]
    return value


@router.get("/facts")
def facts(
    template: Annotated[str, Query()],
    ticker: Annotated[list[str] | None, Query()] = None,
    period: Annotated[str | None, Query()] = None,
    amount: Annotated[float | None, Query()] = None,
    years: Annotated[int | None, Query()] = None,
    metric: Annotated[str | None, Query()] = None,
) -> list[dict]:
    if template not in TEMPLATES:
        raise HTTPException(status_code=422, detail="unknown template")
    tickers = ticker or []
    if not tickers:
        raise HTTPException(status_code=422, detail="ticker is required")
    if template == "compare_classes_metric" and not 2 <= len(tickers) <= 4:
        raise HTTPException(status_code=422, detail="compare_classes_metric needs 2 to 4 tickers")
    if template == "cost_at_amount" and (amount is None or years is None):
        raise HTTPException(status_code=422, detail="amount and years are required")
    with get_engine().connect() as conn:
        refs = []
        for item in tickers:
            refs.extend(resolve(item, conn))
        conn.rollback()
    if not refs:
        raise HTTPException(status_code=404, detail="no share class matched")
    class_ids = list(dict.fromkeys(ref.class_id for ref in refs))
    try:
        with get_engine().connect() as conn:
            rows = execute_template(
                conn,
                template,
                class_id=class_ids[0],
                class_ids=class_ids,
                period=period,
                amount=amount,
                years=years,
                metric=metric,
            )
            conn.rollback()
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return [present(row) for row in rows]

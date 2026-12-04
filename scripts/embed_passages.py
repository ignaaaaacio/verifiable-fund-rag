"""Fill passages.embedding with bge-small vectors. Rows that already have one are left alone.

Usage:
    python3 scripts/embed_passages.py [--all]

DATABASE_URL is read through backend/app/config.py. --all re-embeds every passage.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.embed import embed_texts, vector_literal  # noqa: E402

BATCH = 64


def postgres_url() -> str:
    """Postgres URL from application settings. The sqlite default means DATABASE_URL is unset."""
    from app.config import get_settings

    url = get_settings().database_url
    if url.startswith("sqlite"):
        raise SystemExit("DATABASE_URL is not a Postgres URL")
    if url.startswith("postgresql+psycopg://"):
        return "postgresql://" + url[len("postgresql+psycopg://") :]
    return url


def main(argv: list[str] | None = None) -> int:
    import argparse

    import psycopg

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--all", action="store_true", help="re-embed every passage, including ones that already have a vector")
    args = parser.parse_args(argv)

    started = time.perf_counter()
    where = "" if args.all else "WHERE embedding IS NULL"
    with psycopg.connect(postgres_url()) as conn:
        with conn.cursor() as cur:
            cur.execute(f"SELECT id, content FROM passages {where} ORDER BY id")
            rows = cur.fetchall()
        count = 0
        for start in range(0, len(rows), BATCH):
            chunk = rows[start : start + BATCH]
            vectors = embed_texts([content for _, content in chunk])
            with conn.cursor() as cur:
                cur.executemany(
                    "UPDATE passages SET embedding = %s::vector WHERE id = %s",
                    [
                        (vector_literal(vector), passage_id)
                        for (passage_id, _), vector in zip(chunk, vectors, strict=True)
                    ],
                )
            conn.commit()
            count += len(chunk)
    elapsed = time.perf_counter() - started
    print(f"Embedded {count} passages in {elapsed:.1f}s.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

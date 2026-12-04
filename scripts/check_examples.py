"""Recompute every loaded class's expense example and write reports/cost_check.md.

Usage:
    python3 scripts/check_examples.py

DATABASE_URL is read through backend/app/config.py. The check itself is read-only.
Waiver termination dates live in txt.tsv, which the loader used to skip, so this
script inserts any of those facts that are not already stored.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "scripts"))

from sqlalchemy import create_engine, text  # noqa: E402

from app.costs import expense_example_check, render_cost_report  # noqa: E402
from load_funds import (  # noqa: E402
    WAIVER_DATE_TAG,
    _iter_tsv,
    is_standard_version,
    parse_dcml,
    parse_waiver_date,
    row_series,
    waiver_date_number,
)

DOWNLOADS = Path.home() / "Downloads"
FXAIX_ZIP = DOWNLOADS / "2026q2_rr1.zip"
FXAIX_ACCESSION = "0000819118-26-000072"
FXAIX_CLASS = "C000100045"
FXAIX_TAG = "ExpensesOverAssets"


def main() -> int:
    from app.config import get_settings

    url = get_settings().database_url
    if url.startswith("sqlite"):
        raise SystemExit("DATABASE_URL is not set to Postgres")
    engine = create_engine(url)
    fxaix = read_fxaix_precision(FXAIX_ZIP)
    try:
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE facts ADD COLUMN IF NOT EXISTS dcml INTEGER"))
            inserted = backfill_waiver_dates(conn)
            filled = backfill_dcml(conn)
        with engine.connect() as conn:
            conn.execute(text("SET TRANSACTION READ ONLY"))
            class_ids = [
                row[0]
                for row in conn.execute(text("SELECT class_id FROM share_classes ORDER BY class_id"))
            ]
            checks = [expense_example_check(class_id, conn) for class_id in class_ids]
            ratio_precision = precision_counts(conn)
            conn.rollback()
    except Exception as exc:
        message = str(exc)
        if "://" in message or "password" in message.lower():
            message = type(exc).__name__
        raise SystemExit(f"could not read facts ({message})") from None
    report = render_cost_report(checks, fxaix, ratio_precision)
    destination = ROOT / "reports" / "cost_check.md"
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(report, encoding="utf-8")
    within = sum(1 for check in checks if check.within_one_dollar)
    print(f"waiver dates inserted: {inserted}")
    print(f"dcml values written: {filled}")
    print(
        f"ratio facts with dcml > 4: {ratio_precision['finer']} of {ratio_precision['facts']}"
    )
    print(f"{within} of {len(checks)} classes within $1")
    print(f"wrote {destination.relative_to(ROOT)}")
    return 0


def backfill_waiver_dates(conn) -> int:
    """Insert termination-date facts from txt.tsv for current filings that do not have one yet."""
    import zipfile

    filings = list(
        conn.execute(
            text(
                """
                SELECT id, accession_number, data_release, source_zip
                FROM filings
                WHERE is_current
                """
            )
        ).mappings()
    )
    class_series = {
        row[0]: row[1]
        for row in conn.execute(text("SELECT class_id, series_id FROM share_classes"))
    }
    series_ids = set(class_series.values())
    by_zip: dict[Path, list[dict]] = {}
    for filing in filings:
        path = _zip_path(filing["source_zip"], filing["data_release"])
        if path is None:
            continue
        by_zip.setdefault(path, []).append(dict(filing))
    inserted = 0
    for path, group in by_zip.items():
        before = inserted
        wanted = {filing["accession_number"]: filing for filing in group}
        with zipfile.ZipFile(path) as zf:
            for row in _iter_tsv(zf, "txt"):
                if (row.get("tag") or "").strip() != WAIVER_DATE_TAG:
                    continue
                if not is_standard_version(row.get("version") or ""):
                    continue
                filing = wanted.get((row.get("adsh") or "").strip())
                if filing is None:
                    continue
                day = parse_waiver_date(row.get("value") or "")
                if day is None:
                    continue
                class_id = (row.get("class") or "").strip().upper() or None
                series_id = row_series(row, class_series)
                if class_id and class_id not in class_series:
                    continue
                if not series_id:
                    series_id = class_series.get(class_id or "")
                if series_id not in series_ids:
                    continue
                inserted += _insert_date(conn, filing["id"], series_id, class_id, day, row.get("version") or "")
        print(f"{path.name}: {inserted - before} waiver dates")
    missing = len(filings) - sum(len(group) for group in by_zip.values())
    if missing:
        print(f"{missing} current filings had no zip in Downloads")
    return inserted


def _insert_date(conn, filing_id: int, series_id: str, class_id: str | None, day, version: str) -> int:
    exists = conn.execute(
        text(
            """
            SELECT 1 FROM facts
            WHERE filing_id = :filing_id
              AND tag = :tag
              AND class_id IS NOT DISTINCT FROM :class_id
            """
        ),
        {"filing_id": filing_id, "tag": WAIVER_DATE_TAG, "class_id": class_id},
    ).first()
    if exists:
        return 0
    conn.execute(
        text(
            """
            INSERT INTO facts (
                filing_id, series_id, class_id, tag, raw_tag, value, unit, period, label, dims, version
            )
            VALUES (
                :filing_id, :series_id, :class_id, :tag, :tag, :value, 'date', NULL, NULL,
                CAST('{}' AS jsonb), :version
            )
            """
        ),
        {
            "filing_id": filing_id,
            "series_id": series_id,
            "class_id": class_id,
            "tag": WAIVER_DATE_TAG,
            "value": waiver_date_number(day),
            "version": (version or "").strip(),
        },
    )
    return 1


def backfill_dcml(conn) -> int:
    """Copy num.tsv dcml onto current facts that do not already have that scale."""
    import zipfile

    before = conn.execute(text("SELECT count(*) FROM facts WHERE dcml IS NOT NULL")).scalar()
    filings = list(
        conn.execute(
            text(
                """
                SELECT id, accession_number, data_release, source_zip
                FROM filings
                WHERE is_current
                """
            )
        ).mappings()
    )
    class_series = {
        row[0]: row[1]
        for row in conn.execute(text("SELECT class_id, series_id FROM share_classes"))
    }
    series_ids = set(class_series.values())
    by_zip: dict[Path, list[dict]] = {}
    for filing in filings:
        path = _zip_path(filing["source_zip"], filing["data_release"])
        if path is None:
            continue
        by_zip.setdefault(path, []).append(dict(filing))
    pending: list[dict] = []
    for path, group in by_zip.items():
        before_rows = len(pending)
        wanted = {filing["accession_number"]: filing for filing in group}
        with zipfile.ZipFile(path) as zf:
            for row in _iter_tsv(zf, "num"):
                if not is_standard_version(row.get("version") or ""):
                    continue
                filing = wanted.get((row.get("adsh") or "").strip())
                if filing is None:
                    continue
                scale = parse_dcml(row.get("dcml"))
                if scale is None:
                    continue
                class_id = (row.get("class") or "").strip().upper() or None
                series_id = row_series(row, class_series)
                if class_id and class_id not in class_series:
                    continue
                if series_id not in series_ids:
                    continue
                value_text = (row.get("value") or "").strip().replace(",", "")
                if not value_text:
                    continue
                pending.append(
                    {
                        "filing_id": filing["id"],
                        "raw_tag": (row.get("tag") or "").strip(),
                        "class_id": class_id,
                        "value": value_text,
                        "dcml": scale,
                    }
                )
        print(f"{path.name}: {len(pending) - before_rows} dcml rows read")
    chosen: dict[tuple, dict] = {}
    for row in pending:
        chosen[(row["filing_id"], row["raw_tag"], row["class_id"], row["value"])] = row
    rows = list(chosen.values())
    statement = text(
        """
        UPDATE facts AS f
        SET dcml = v.dcml
        FROM unnest(
            CAST(:filing_ids AS bigint[]),
            CAST(:raw_tags AS text[]),
            CAST(:class_ids AS text[]),
            CAST(:values AS numeric[]),
            CAST(:dcmls AS integer[])
        ) AS v(filing_id, raw_tag, class_id, value, dcml)
        WHERE f.filing_id = v.filing_id
          AND f.raw_tag = v.raw_tag
          AND f.class_id IS NOT DISTINCT FROM v.class_id
          AND f.value = v.value
          AND f.dcml IS DISTINCT FROM v.dcml
        """
    )
    for start in range(0, len(rows), 2000):
        chunk = rows[start : start + 2000]
        conn.execute(
            statement,
            {
                "filing_ids": [row["filing_id"] for row in chunk],
                "raw_tags": [row["raw_tag"] for row in chunk],
                "class_ids": [row["class_id"] for row in chunk],
                "values": [row["value"] for row in chunk],
                "dcmls": [row["dcml"] for row in chunk],
            },
        )
    after = conn.execute(text("SELECT count(*) FROM facts WHERE dcml IS NOT NULL")).scalar()
    return int(after or 0) - int(before or 0)


def precision_counts(conn) -> dict:
    row = conn.execute(
        text(
            """
            SELECT count(*) AS facts,
                   count(*) FILTER (WHERE dcml > 4 AND dcml < 32767) AS finer
            FROM facts
            JOIN filings ON filings.id = facts.filing_id AND filings.is_current
            WHERE facts.tag IN ('ExpensesOverAssets', 'NetExpensesOverAssets')
            """
        )
    ).one()
    return {"facts": int(row[0]), "finer": int(row[1])}


def _zip_path(source_zip: str | None, data_release: str | None) -> Path | None:
    names = []
    for value in (source_zip, data_release):
        if not value:
            continue
        names.append(value if value.endswith(".zip") else f"{value}.zip")
    for name in names:
        path = DOWNLOADS / name
        if path.exists():
            return path
    return None


def read_fxaix_precision(zip_path: Path) -> dict | None:
    """Raw ExpensesOverAssets value and dcml for C000100045 in num.tsv."""
    import zipfile

    if not zip_path.exists():
        return None
    with zipfile.ZipFile(zip_path) as zf:
        for row in _iter_tsv(zf, "num"):
            if (row.get("adsh") or "").strip() != FXAIX_ACCESSION:
                continue
            if (row.get("class") or "").strip().upper() != FXAIX_CLASS:
                continue
            if (row.get("tag") or "").strip() != FXAIX_TAG:
                continue
            return {
                "zip_name": zip_path.name,
                "accession": FXAIX_ACCESSION,
                "tag": FXAIX_TAG,
                "value": (row.get("value") or "").strip(),
                "dcml": (row.get("dcml") or "").strip(),
            }
    return None


if __name__ == "__main__":
    raise SystemExit(main())

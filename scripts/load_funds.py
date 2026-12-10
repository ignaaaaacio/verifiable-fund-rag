"""Load the selected funds, their numbers, and their text into Postgres.

Usage:
    python3 scripts/load_funds.py --rr-zip <zip> [--rr-zip ...] \
        --universe eval/fund_universe.csv --classes eval/share_classes.csv \
        [--candidates reports/candidates.csv] [--dry-run]

DATABASE_URL is read through backend/app/config.py. One transaction per filing
replaces that filing's facts and passages, so a second run leaves the same counts.
Embeddings are left empty.

Standard library plus psycopg (already required by the backend).
"""

from __future__ import annotations

import argparse
import csv
import html
import io
import re
import sys
import zipfile
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser
from pathlib import Path

csv.field_size_limit(min(sys.maxsize, 2**31 - 1))

ROOT = Path(__file__).resolve().parents[1]
STANDARD_PREFIXES = ("oef", "rr", "dei", "fnd", "us-gaap", "srt")
EXPENSE_RATIO_TAGS = {"ExpensesOverAssets", "NetExpensesOverAssets"}
EXAMPLE_TAGS = (
    "ExpenseExampleYear01",
    "ExpenseExampleYear03",
    "ExpenseExampleYear05",
    "ExpenseExampleYear10",
)
WAIVER_DATE_TAG = "FeeWaiverOrReimbursementOverAssetsDateOfTermination"
RETURN_TAG = "AvgAnnlRtrPct"
SECTIONS = {
    "RiskTextBlock": "principal_risk",
    "ObjectivePrimaryTextBlock": "objective",
    "StrategyNarrativeTextBlock": "strategy",
    "PerformanceNarrativeTextBlock": "performance",
    "ExpenseNarrativeTextBlock": "fees",
    "ExpenseExampleNarrativeTextBlock": "fees",
}
CHUNK_WORDS = 300
CHUNK_OVERLAP = 50
_CLASS_STOP = {"class", "shares", "share", "fund", "the", "and", "of", "inc", "prospectus"}
_GENERIC_CLASS_TYPES = {"investor", "institutional", "noload"}
DATE_FORMATS = ("%Y-%m-%d", "%Y%m%d", "%d-%b-%Y", "%m/%d/%Y")


class _HTMLText(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def is_standard_version(version: str) -> bool:
    text = (version or "").strip().lower()
    return text.startswith(STANDARD_PREFIXES)


def parse_otherdims(otherdims: str) -> dict[str, str]:
    """Turn `Key=Value;Key2=Value2` into a dict. Empty and dangling pieces are dropped."""
    dims: dict[str, str] = {}
    for part in (otherdims or "").split(";"):
        piece = part.strip()
        if not piece or "=" not in piece:
            continue
        key, value = piece.split("=", 1)
        key = key.strip()
        if key:
            dims[key] = value.strip()
    return dims


def period_from_qtrs(qtrs: str | int | None) -> str | None:
    """Map SEC quarter counts 4, 20, and 40 onto 1y, 5y, and 10y."""
    text = str(qtrs if qtrs is not None else "").strip()
    if not text:
        return None
    text = text.split(".", 1)[0]
    return {"4": "1y", "20": "5y", "40": "10y"}.get(text)


def period_for(raw_tag: str, qtrs: str | int | None) -> str | None:
    """Period from qtrs. Average-annual tags can also name the year in the tag.

    ExpenseExampleYear10 is not a 10-year return, so a year buried in another tag
    does not set the period.
    """
    folded = (raw_tag or "").lower()
    if "avgannlrtr" in folded or "averageannualreturn" in folded:
        if "year10" in folded or "10year" in folded:
            return "10y"
        if "year05" in folded or re.search(r"year5(?!\d)", folded) or "5year" in folded:
            return "5y"
        if "year01" in folded or re.search(r"year1(?!\d)", folded) or "1year" in folded:
            return "1y"
    return period_from_qtrs(qtrs)


def load_tag_map(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    mapping: dict[str, str] = {}
    with path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            raw = (row.get("raw_tag") or "").strip()
            tag = (row.get("tag") or "").strip()
            if raw and tag:
                mapping[raw] = tag
    return mapping


def rename_tag(raw_tag: str, tag_map: dict[str, str]) -> str:
    return tag_map.get(raw_tag, raw_tag)


def is_html_value(escaped: str) -> bool:
    return (escaped or "").strip().lower() in {"1", "true", "t", "yes", "y", "html"}


def strip_html(value: str) -> str:
    parser = _HTMLText()
    parser.feed(html.unescape(value or ""))
    parser.close()
    return re.sub(r"\s+", " ", "".join(parser.parts)).strip()


def clean_text(value: str, escaped: str) -> str:
    if is_html_value(escaped):
        return strip_html(value)
    return re.sub(r"\s+", " ", value or "").strip()


def split_sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+", text.strip())
    return [part.strip() for part in parts if part.strip()]


def passage_text_key(content: str) -> str:
    """Whitespace-collapsed text used to decide that two chunks say the same thing."""
    return re.sub(r"\s+", " ", (content or "")).strip()


def class_markers(name: str, class_type: str, class_id: str) -> list[str]:
    """Pieces of a share class that can appear inside a prospectus document name."""
    markers: list[str] = []
    folded = re.sub(r"[^a-z0-9]+", " ", (name or "").lower())
    for token in folded.split():
        if len(token) > 1 and token not in _CLASS_STOP:
            markers.append(token)
    type_token = re.sub(r"[^a-z0-9]", "", (class_type or "").lower())
    if type_token and type_token not in _GENERIC_CLASS_TYPES:
        if len(type_token) > 1:
            markers.append(type_token)
        markers.append("class" + type_token)
    if class_id:
        markers.append(class_id.lower())
    unique: list[str] = []
    for marker in markers:
        if marker and marker not in unique:
            unique.append(marker)
    return unique


def document_matches(document: str, markers: list[str]) -> bool:
    if not document or not markers:
        return False
    folded = re.sub(r"[^a-z0-9]", "", document.lower())
    return any(len(marker) > 1 and marker in folded for marker in markers)


def row_document(row: dict) -> str:
    document = (row.get("document") or "").strip()
    if document:
        return document
    for key, value in parse_otherdims(row.get("otherdims") or "").items():
        if key.lower() == "documentinformationdocument" and value.strip():
            return value.strip()
    return ""


def dedupe_passages(passages: list[dict], funds: list[dict], classes: list[dict]) -> list[dict]:
    """Keep one chunk per identical text within a series and section.

    The copy whose prospectus document matches the fund's main class wins.
    """
    by_id = {item["class_id"]: item for item in classes}
    markers = {}
    main_ids = {}
    for fund in funds:
        main_ids[fund["series_id"]] = fund["main_class_id"]
        main = by_id.get(fund["main_class_id"])
        markers[fund["series_id"]] = class_markers(main["name"], main["class_type"], main["class_id"]) if main else []
    groups: dict[tuple, list[tuple[int, dict]]] = defaultdict(list)
    for index, passage in enumerate(passages):
        key = (passage["series_id"], passage["section"], passage_text_key(passage["content"]))
        groups[key].append((index, passage))
    chosen: list[tuple[int, dict]] = []
    for key, items in groups.items():
        series_id = key[0]
        series_markers = markers.get(series_id, [])
        main_id = main_ids.get(series_id, "")

        def preference(item: tuple[int, dict], markers=series_markers, main_id=main_id) -> tuple:
            index, passage = item
            document = passage.get("document") or ""
            on_main = bool(passage.get("class_id")) and passage["class_id"] == main_id
            return (
                0 if document_matches(document, markers) else 1,
                0 if on_main else 1,
                len(document),
                document,
                passage.get("chunk_index") or 0,
                index,
            )

        chosen.append(min(items, key=preference))
    chosen.sort(key=lambda item: item[0])
    return [passage for _index, passage in chosen]


def chunk_text(text: str, size: int = CHUNK_WORDS, overlap: int = CHUNK_OVERLAP) -> list[str]:
    """Split text into about `size` words, overlapping about `overlap` words on sentence edges.

    Text that is already short enough is one chunk. A sentence longer than `size` stays whole.
    """
    cleaned = re.sub(r"\s+", " ", (text or "")).strip()
    if not cleaned:
        return []
    sentences = split_sentences(cleaned)
    counts = [len(sentence.split()) for sentence in sentences]
    if sum(counts) <= size:
        return [cleaned]
    chunks: list[str] = []
    start = 0
    while start < len(sentences):
        words = 0
        end = start
        while end < len(sentences) and (words + counts[end] <= size or end == start):
            words += counts[end]
            end += 1
        chunks.append(" ".join(sentences[start:end]))
        if end >= len(sentences):
            break
        next_start = end
        covered = 0
        while next_start > start + 1 and covered < overlap:
            next_start -= 1
            covered += counts[next_start]
        start = next_start
    return chunks


def parse_date(value: str | None) -> date | None:
    text = (value or "").strip()
    if not text:
        return None
    token = text.split()[0]
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(token, fmt).date()
        except ValueError:
            continue
    return None


def parse_waiver_date(value: str) -> date | None:
    """Date of termination as filed in the text set. Blank and unreadable text return None."""
    text = (value or "").strip().strip(".").strip()
    text = re.sub(r"([A-Za-z])(\d)", r"\1 \2", text)
    text = re.sub(r"\s+", " ", text)
    for fmt in ("%Y-%m-%d", "%B %d, %Y", "%b %d, %Y", "%m/%d/%Y", "%Y%m%d"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def waiver_date_number(day: date) -> Decimal:
    """YYYYMMDD, so the date fits the numeric facts table."""
    return Decimal(day.strftime("%Y%m%d"))


def parse_number(value: str | None) -> Decimal | None:
    text = (value or "").strip().replace(",", "")
    if not text:
        return None
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


def parse_dcml(value: str | None) -> int | None:
    """SEC dcml column. Blank text is None. 32767 means the filer gave no decimal scale."""
    text = (value or "").strip()
    if not text:
        return None
    text = text.split(".", 1)[0]
    if text.lstrip("-").isdigit():
        return int(text)
    return None


def parse_qtrs(value: str | None) -> int | None:
    text = (value or "").strip()
    if not text:
        return None
    text = text.split(".", 1)[0]
    if text.lstrip("-").isdigit():
        return int(text)
    return None


def _column_map(fieldnames: list[str] | None) -> dict[str, str]:
    return {re.sub(r"[^a-z0-9]", "", (name or "").lower()): name for name in fieldnames or []}


def _cell(row: dict, columns: dict[str, str], *names: str) -> str:
    for name in names:
        key = re.sub(r"[^a-z0-9]", "", name.lower())
        column = columns.get(key)
        if column:
            return (row.get(column) or "").strip()
    return ""


def _member(zf: zipfile.ZipFile, stem: str) -> str:
    matches = [name for name in zf.namelist() if Path(name).name.lower() == f"{stem}.tsv"]
    if not matches:
        raise SystemExit(f"{stem}.tsv was not in the zip")
    return matches[0]


def _iter_tsv(zf: zipfile.ZipFile, stem: str):
    text = io.TextIOWrapper(zf.open(_member(zf, stem)), encoding="utf-8-sig", errors="replace", newline="")
    try:
        yield from csv.DictReader(text, delimiter="\t")
    finally:
        text.close()


def read_universe(path: Path) -> list[dict]:
    funds = []
    with path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        columns = _column_map(reader.fieldnames)
        for row in reader:
            series_id = _cell(row, columns, "seriesid", "series_id").upper()
            if not series_id:
                continue
            funds.append(
                {
                    "series_id": series_id,
                    "cik": _cell(row, columns, "cik"),
                    "name": _cell(row, columns, "seriesname", "series_name", "name"),
                    "family": _cell(row, columns, "family"),
                    "fund_type": _cell(row, columns, "fundtype", "fund_type"),
                    "net_assets": parse_number(_cell(row, columns, "netassets", "net_assets")),
                    "net_assets_date": parse_date(_cell(row, columns, "reportdate", "report_date")),
                    "main_class_id": _cell(row, columns, "mainclassid", "main_class_id").upper(),
                }
            )
    return funds


def read_classes(path: Path) -> list[dict]:
    classes = []
    with path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        columns = _column_map(reader.fieldnames)
        for row in reader:
            class_id = _cell(row, columns, "classid", "class_id").upper()
            series_id = _cell(row, columns, "seriesid", "series_id").upper()
            if not class_id or not series_id:
                continue
            classes.append(
                {
                    "class_id": class_id,
                    "series_id": series_id,
                    "name": _cell(row, columns, "classname", "class_name", "name"),
                    "ticker": _cell(row, columns, "ticker"),
                    "class_type": _cell(row, columns, "classtype", "class_type"),
                }
            )
    return classes


def select_filings(candidates: Path, class_ids: set[str]) -> dict[str, dict]:
    """Latest candidate filing for each loaded class. Keyed by class id."""
    chosen: dict[str, dict] = {}
    with candidates.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        columns = _column_map(reader.fieldnames)
        for row in reader:
            class_id = _cell(row, columns, "classid", "class_id").upper()
            if class_id not in class_ids:
                continue
            filing = {
                "class_id": class_id,
                "series_id": _cell(row, columns, "seriesid", "series_id").upper(),
                "adsh": _cell(row, columns, "adsh"),
                "source_zip": _cell(row, columns, "sourcezip", "source_zip"),
                "cik": _cell(row, columns, "cik"),
                "filed": _cell(row, columns, "filed"),
            }
            current = chosen.get(class_id)
            if current is None or (filing["filed"], filing["adsh"]) > (current["filed"], current["adsh"]):
                chosen[class_id] = filing
    return chosen


def _taxonomy(versions: list[str]) -> str:
    prefixes = []
    for version in versions:
        prefix = (version or "").split("/", 1)[0].strip().lower()
        if prefix:
            prefixes.append(prefix)
    if "oef" in prefixes:
        return "oef"
    if "rr" in prefixes:
        return "rr"
    return prefixes[0] if prefixes else "oef"


def is_before_tax(dims: dict[str, str]) -> bool:
    measure = ""
    for key, value in dims.items():
        if key.lower() == "performancemeasure":
            measure = value
            break
    if not measure:
        return True
    compact = "".join(ch for ch in measure.lower() if ch.isalnum())
    if "aftertax" in compact:
        return False
    return compact == "returnbeforetaxes"


def row_series(row: dict, class_series: dict[str, str]) -> str:
    """Series id from the series column, else the loaded class, else LegalEntity=S..."""
    series_id = (row.get("series") or "").strip().upper()
    if series_id:
        return series_id
    class_id = (row.get("class") or "").strip().upper()
    if class_id and class_id in class_series:
        return class_series[class_id]
    found = re.search(r"LegalEntity=(S[0-9]+)", row.get("otherdims") or "", re.I)
    return found.group(1).upper() if found else ""


def _wanted_adsh(filings_by_class: dict[str, dict]) -> dict[str, str]:
    """adsh -> source zip file name."""
    chosen: dict[str, str] = {}
    for filing in filings_by_class.values():
        if filing["adsh"]:
            chosen[filing["adsh"]] = filing["source_zip"]
    return chosen


def _append_waiver_date(row, adsh, adshs, series_ids, class_ids, class_series, fact_rows) -> None:
    """Keep a termination date from txt.tsv as a YYYYMMDD fact. The number file does not carry it."""
    if adsh not in adshs or not is_standard_version(row.get("version") or ""):
        return
    series_id = row_series(row, class_series)
    class_id = (row.get("class") or "").strip().upper() or None
    if series_id not in series_ids:
        return
    if class_id and class_id not in class_ids:
        return
    day = parse_waiver_date(row.get("value") or "")
    if day is None:
        return
    version = (row.get("version") or "").strip()
    fact_rows.append(
        {
            "adsh": adsh,
            "series_id": series_id,
            "class_id": class_id,
            "raw_tag": WAIVER_DATE_TAG,
            "tag": WAIVER_DATE_TAG,
            "value": waiver_date_number(day),
            "unit": "date",
            "qtrs": None,
            "dcml": None,
            "period": None,
            "dims": {},
            "version": version,
            "label_key": (WAIVER_DATE_TAG, version),
        }
    )


def _read_zip(
    zip_path: Path,
    adshs: set[str],
    series_ids: set[str],
    class_ids: set[str],
    class_series: dict[str, str],
    tag_map: dict[str, str],
    extra_tags: set[str],
) -> dict:
    """Facts, passages, submission rows, and labels for the wanted filings in one zip."""
    submissions: dict[str, dict] = {}
    labels: dict[tuple[str, str], str] = {}
    fact_rows: list[dict] = []
    passage_rows: list[dict] = []
    versions: dict[str, list[str]] = defaultdict(list)
    text_tags = set(SECTIONS) | extra_tags
    with zipfile.ZipFile(zip_path) as zf:
        for row in _iter_tsv(zf, "sub"):
            adsh = (row.get("adsh") or "").strip()
            if adsh not in adshs:
                continue
            submissions[adsh] = {
                "adsh": adsh,
                "cik": (row.get("cik") or "").strip(),
                "form": (row.get("form") or "").strip(),
                "filed": (row.get("filed") or "").strip(),
                "effdate": (row.get("effdate") or "").strip(),
            }
        if _has_member(zf, "lab"):
            for row in _iter_tsv(zf, "lab"):
                adsh = (row.get("adsh") or "").strip()
                if adsh not in adshs:
                    continue
                tag = (row.get("tag") or "").strip()
                version = (row.get("version") or "").strip()
                label = (row.get("terse") or "").strip() or (row.get("verbose") or "").strip()
                if tag and label:
                    labels[(tag, version)] = label
        for row in _iter_tsv(zf, "num"):
            adsh = (row.get("adsh") or "").strip()
            if adsh not in adshs or not is_standard_version(row.get("version") or ""):
                continue
            series_id = row_series(row, class_series)
            class_id = (row.get("class") or "").strip().upper()
            if series_id not in series_ids:
                continue
            if class_id and class_id not in class_ids:
                continue
            value = parse_number(row.get("value"))
            if value is None:
                continue
            raw_tag = (row.get("tag") or "").strip()
            version = (row.get("version") or "").strip()
            versions[adsh].append(version)
            fact_rows.append(
                {
                    "adsh": adsh,
                    "series_id": series_id,
                    "class_id": class_id or None,
                    "raw_tag": raw_tag,
                    "tag": rename_tag(raw_tag, tag_map),
                    "value": value,
                    "unit": (row.get("uom") or "").strip(),
                    "qtrs": parse_qtrs(row.get("qtrs")),
                    "dcml": parse_dcml(row.get("dcml")),
                    "period": period_for(raw_tag, row.get("qtrs")),
                    "dims": parse_otherdims(row.get("otherdims") or ""),
                    "version": version,
                    "label_key": (raw_tag, version),
                }
            )
        for row in _iter_tsv(zf, "txt"):
            adsh = (row.get("adsh") or "").strip()
            raw_tag = (row.get("tag") or "").strip()
            if raw_tag == WAIVER_DATE_TAG:
                _append_waiver_date(row, adsh, adshs, series_ids, class_ids, class_series, fact_rows)
                continue
            if adsh not in adshs or raw_tag not in text_tags or not is_standard_version(row.get("version") or ""):
                continue
            series_id = row_series(row, class_series)
            class_id = (row.get("class") or "").strip().upper()
            if series_id not in series_ids:
                continue
            if class_id and class_id not in class_ids:
                continue
            text = clean_text(row.get("value") or "", row.get("escaped") or "")
            chunks = chunk_text(text)
            if not chunks:
                continue
            version = (row.get("version") or "").strip()
            versions[adsh].append(version)
            section = SECTIONS.get(raw_tag, raw_tag)
            document = row_document(row)
            for index, content in enumerate(chunks):
                passage_rows.append(
                    {
                        "adsh": adsh,
                        "series_id": series_id,
                        "class_id": class_id or None,
                        "section": section,
                        "content": content,
                        "tag": raw_tag,
                        "chunk_index": index,
                        "document": document,
                    }
                )
    return {
        "submissions": submissions,
        "labels": labels,
        "facts": fact_rows,
        "passages": passage_rows,
        "versions": versions,
    }


def _has_member(zf: zipfile.ZipFile, stem: str) -> bool:
    return any(Path(name).name.lower() == f"{stem}.tsv" for name in zf.namelist())


def build_load(
    zip_paths: list[Path],
    funds: list[dict],
    classes: list[dict],
    filings_by_class: dict[str, dict],
    tag_map: dict[str, str],
    extra_tags: set[str],
) -> dict:
    series_ids = {fund["series_id"] for fund in funds}
    class_ids = {item["class_id"] for item in classes}
    class_series = {item["class_id"]: item["series_id"] for item in classes}
    adsh_zip = _wanted_adsh(filings_by_class)
    by_name: dict[str, list[str]] = defaultdict(list)
    for adsh, source in adsh_zip.items():
        by_name[source].append(adsh)
    missing_zips = sorted(set(by_name) - {path.name for path in zip_paths})
    if missing_zips:
        raise SystemExit("pass the zip named in candidates for: " + ", ".join(missing_zips))

    submissions: dict[str, dict] = {}
    labels: dict[tuple[str, str], str] = {}
    facts: list[dict] = []
    passages: list[dict] = []
    versions: dict[str, list[str]] = defaultdict(list)
    for path in zip_paths:
        wanted = set(by_name.get(path.name, []))
        if not wanted:
            continue
        scanned = _read_zip(path, wanted, series_ids, class_ids, class_series, tag_map, extra_tags)
        submissions.update(scanned["submissions"])
        labels.update(scanned["labels"])
        facts.extend(scanned["facts"])
        passages.extend(scanned["passages"])
        for adsh, found in scanned["versions"].items():
            versions[adsh].extend(found)

    class_adsh = {item["class_id"]: filings_by_class[item["class_id"]] for item in classes if item["class_id"] in filings_by_class}
    filing_rows = []
    for adsh, source in sorted(adsh_zip.items()):
        sub = submissions.get(adsh, {})
        sample = next((item for item in filings_by_class.values() if item["adsh"] == adsh), {})
        filed = parse_date(sub.get("filed") or sample.get("filed"))
        if filed is None:
            raise SystemExit(f"filing {adsh} has no filed date in sub.tsv or candidates")
        filing_rows.append(
            {
                "adsh": adsh,
                "cik": sub.get("cik") or sample.get("cik") or "",
                "filed_at": filed,
                "form": sub.get("form") or "",
                "effective_date": parse_date(sub.get("effdate")),
                "taxonomy": _taxonomy(versions.get(adsh, [])),
                "data_release": Path(source).stem,
                "source_zip": source,
                "is_current": True,
            }
        )
    for fact in facts:
        fact["label"] = labels.get(fact.pop("label_key"), "")
    passages_before = len(passages)
    passages = dedupe_passages(passages, funds, classes)
    return {
        "funds": funds,
        "classes": classes,
        "filings": filing_rows,
        "facts": facts,
        "passages_before": passages_before,
        "passages": passages,
        "class_filings": class_adsh,
        "missing_classes": sorted(class_ids - set(filings_by_class)),
    }


def class_coverage(classes: list[dict], facts: list[dict]) -> list[dict]:
    """Whether each loaded class has an expense ratio, four examples, and before-tax returns."""
    by_class: dict[str, list[dict]] = defaultdict(list)
    for fact in facts:
        if fact["class_id"]:
            by_class[fact["class_id"]].append(fact)
    rows = []
    for item in classes:
        owned = by_class.get(item["class_id"], [])
        tags = {fact["tag"] for fact in owned}
        periods = {
            fact["period"]
            for fact in owned
            if fact["tag"] == RETURN_TAG and fact["period"] in {"1y", "5y", "10y"} and is_before_tax(fact["dims"])
        }
        has_ratio = bool(tags & EXPENSE_RATIO_TAGS)
        has_examples = all(tag in tags for tag in EXAMPLE_TAGS)
        has_returns = {"1y", "5y", "10y"} <= periods
        missing = []
        if not has_ratio:
            missing.append("expense ratio")
        if not has_examples:
            missing.append("expense examples")
        if not has_returns:
            missing.append("1/5/10-year before-tax returns")
        rows.append(
            {
                "class_id": item["class_id"],
                "series_id": item["series_id"],
                "ticker": item["ticker"],
                "has_ratio": has_ratio,
                "has_examples": has_examples,
                "has_returns": has_returns,
                "missing": missing,
            }
        )
    return rows


def render_report(loaded: dict, coverage: list[dict], dry_run: bool) -> str:
    missing = [row for row in coverage if row["missing"]]
    lines = [
        "# Load",
        "",
        "Dry run. The database was not changed." if dry_run else "Loaded into the database.",
        "",
        "## Counts",
        "",
        f"- Funds: {len(loaded['funds'])}",
        f"- Share classes: {len(loaded['classes'])}",
        f"- Filings: {len(loaded['filings'])}",
        f"- Facts: {len(loaded['facts'])}",
        f"- Passages: {len(loaded['passages'])} after dropping duplicate text "
        f"({loaded.get('passages_before', len(loaded['passages']))} before)",
        "",
        "## Loaded classes",
        "",
        f"- Classes with an expense ratio, all four expense examples, and 1/5/10-year before-tax returns: "
        f"{sum(1 for row in coverage if not row['missing'])} of {len(coverage)}",
        f"- Classes missing one of those: {len(missing)}",
    ]
    if loaded["missing_classes"]:
        lines.append(f"- Classes with no row in candidates: {len(loaded['missing_classes'])}")
        for class_id in loaded["missing_classes"]:
            lines.append(f"  - `{class_id}`")
    lines += [
        "",
        "| Class | Ticker | Series | Expense ratio | Four examples | 1/5/10-year returns | Missing |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for row in coverage:
        lines.append(
            f"| `{row['class_id']}` | {row['ticker']} | `{row['series_id']}` | "
            f"{'yes' if row['has_ratio'] else 'no'} | {'yes' if row['has_examples'] else 'no'} | "
            f"{'yes' if row['has_returns'] else 'no'} | {', '.join(row['missing'])} |"
        )
    lines += [
        "",
        "## Spot check",
        "",
        "Compare three classes with the filing on EDGAR and record the match here.",
        "The database value should equal the filed number. This section is filled in by hand.",
        "",
        "| Class | Kind | Expense ratio | 10-year expense example | 1-year return | EDGAR |",
        "| --- | --- | --- | --- | --- | --- |",
        "|  | A share |  |  |  |  |",
        "|  | no-load |  |  |  |  |",
        "|  | bond fund |  |  |  |  |",
        "",
    ]
    return "\n".join(lines)


def postgres_url() -> str:
    """Postgres URL from application settings. The sqlite default means DATABASE_URL is unset."""
    sys.path.insert(0, str(ROOT / "backend"))
    from app.config import get_settings

    url = get_settings().database_url
    if url.startswith("sqlite"):
        raise SystemExit("DATABASE_URL is not a Postgres URL")
    if url.startswith("postgresql+psycopg://"):
        return "postgresql://" + url[len("postgresql+psycopg://") :]
    return url


def _execute_script(conn, path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    kept = []
    for line in text.splitlines():
        if line.strip().startswith("--"):
            continue
        kept.append(line)
    for statement in "\n".join(kept).split(";"):
        sql = statement.strip()
        if sql:
            conn.execute(sql)


def apply_migrations(conn) -> None:
    _execute_script(conn, ROOT / "db" / "migrations" / "001_init.sql")
    _execute_script(conn, ROOT / "db" / "migrations" / "002_loader.sql")
    _execute_script(conn, ROOT / "db" / "migrations" / "003_fact_precision.sql")
    _execute_script(conn, ROOT / "db" / "migrations" / "004_enable_rls.sql")


def write_database(url: str, loaded: dict) -> None:
    import psycopg
    from psycopg.types.json import Json

    funds_sql = """
        INSERT INTO funds (series_id, cik, name, family, fund_type, net_assets, net_assets_date, main_class_id)
        VALUES (%(series_id)s, %(cik)s, %(name)s, %(family)s, %(fund_type)s, %(net_assets)s, %(net_assets_date)s, %(main_class_id)s)
        ON CONFLICT (series_id) DO UPDATE SET
            cik = EXCLUDED.cik,
            name = EXCLUDED.name,
            family = EXCLUDED.family,
            fund_type = EXCLUDED.fund_type,
            net_assets = EXCLUDED.net_assets,
            net_assets_date = EXCLUDED.net_assets_date,
            main_class_id = EXCLUDED.main_class_id
    """
    class_sql = """
        INSERT INTO share_classes (class_id, series_id, name, ticker, class_type, is_main)
        VALUES (%(class_id)s, %(series_id)s, %(name)s, %(ticker)s, %(class_type)s, %(is_main)s)
        ON CONFLICT (class_id) DO UPDATE SET
            series_id = EXCLUDED.series_id,
            name = EXCLUDED.name,
            ticker = EXCLUDED.ticker,
            class_type = EXCLUDED.class_type,
            is_main = EXCLUDED.is_main
    """
    mains = {fund["series_id"]: fund["main_class_id"] for fund in loaded["funds"]}
    class_rows = [
        {**item, "is_main": item["class_id"] == mains.get(item["series_id"], "")}
        for item in loaded["classes"]
    ]
    facts_by_adsh: dict[str, list[dict]] = defaultdict(list)
    passages_by_adsh: dict[str, list[dict]] = defaultdict(list)
    for fact in loaded["facts"]:
        facts_by_adsh[fact["adsh"]].append(fact)
    for passage in loaded["passages"]:
        passages_by_adsh[passage["adsh"]].append(passage)

    with psycopg.connect(url) as conn:
        with conn.transaction():
            conn.cursor().executemany(funds_sql, loaded["funds"])
            conn.cursor().executemany(class_sql, class_rows)
        for filing in loaded["filings"]:
            with conn.transaction():
                row = conn.execute(
                    """
                    INSERT INTO filings (
                        accession_number, cik, filed_at, taxonomy, data_release, is_current,
                        form, effective_date, source_zip
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (accession_number) DO UPDATE SET
                        cik = EXCLUDED.cik,
                        filed_at = EXCLUDED.filed_at,
                        taxonomy = EXCLUDED.taxonomy,
                        data_release = EXCLUDED.data_release,
                        is_current = EXCLUDED.is_current,
                        form = EXCLUDED.form,
                        effective_date = EXCLUDED.effective_date,
                        source_zip = EXCLUDED.source_zip
                    RETURNING id
                    """,
                    (
                        filing["adsh"],
                        filing["cik"],
                        filing["filed_at"],
                        filing["taxonomy"],
                        filing["data_release"],
                        filing["is_current"],
                        filing["form"],
                        filing["effective_date"],
                        filing["source_zip"],
                    ),
                ).fetchone()
                filing_id = row[0]
                conn.execute("DELETE FROM facts WHERE filing_id = %s", (filing_id,))
                conn.execute("DELETE FROM passages WHERE filing_id = %s", (filing_id,))
                fact_params = [
                    {
                        "filing_id": filing_id,
                        "series_id": fact["series_id"],
                        "class_id": fact["class_id"],
                        "tag": fact["tag"],
                        "raw_tag": fact["raw_tag"],
                        "value": fact["value"],
                        "unit": fact["unit"],
                        "period": fact["period"],
                        "label": fact["label"],
                        "dims": Json(fact["dims"]),
                        "qtrs": fact["qtrs"],
                        "dcml": fact.get("dcml"),
                        "version": fact["version"],
                    }
                    for fact in facts_by_adsh.get(filing["adsh"], [])
                ]
                if fact_params:
                    conn.cursor().executemany(
                        """
                        INSERT INTO facts (
                            filing_id, series_id, class_id, tag, raw_tag, value, unit, period, label,
                            dims, qtrs, dcml, version
                        )
                        VALUES (
                            %(filing_id)s, %(series_id)s, %(class_id)s, %(tag)s, %(raw_tag)s, %(value)s,
                            %(unit)s, %(period)s, %(label)s, %(dims)s, %(qtrs)s, %(dcml)s, %(version)s
                        )
                        """,
                        fact_params,
                    )
                passage_params = [
                    {**passage, "filing_id": filing_id}
                    for passage in passages_by_adsh.get(filing["adsh"], [])
                ]
                if passage_params:
                    conn.cursor().executemany(
                        """
                        INSERT INTO passages (filing_id, series_id, class_id, section, content, tag, chunk_index)
                        VALUES (
                            %(filing_id)s, %(series_id)s, %(class_id)s, %(section)s, %(content)s,
                            %(tag)s, %(chunk_index)s
                        )
                        """,
                        passage_params,
                    )


def prepare(
    zip_paths: list[Path],
    universe: Path,
    classes_path: Path,
    candidates: Path,
    tag_map_path: Path,
    extra_tags: set[str],
) -> tuple[dict, list[dict]]:
    funds = read_universe(universe)
    classes = read_classes(classes_path)
    known = {fund["series_id"] for fund in funds}
    classes = [item for item in classes if item["series_id"] in known]
    filings = select_filings(candidates, {item["class_id"] for item in classes})
    loaded = build_load(zip_paths, funds, classes, filings, load_tag_map(tag_map_path), extra_tags)
    coverage = class_coverage(classes, loaded["facts"])
    return loaded, coverage


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rr-zip", required=True, action="append", type=Path, dest="zips")
    parser.add_argument("--universe", type=Path, default=Path("eval/fund_universe.csv"))
    parser.add_argument("--classes", type=Path, default=Path("eval/share_classes.csv"))
    parser.add_argument("--candidates", type=Path, default=Path("reports/candidates.csv"))
    parser.add_argument("--tag-map", type=Path, default=Path("scripts/tag_map.csv"))
    parser.add_argument("--extra-tags", action="append", default=[])
    parser.add_argument("--report", type=Path, default=Path("reports/load.md"))
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    loaded, coverage = prepare(
        args.zips,
        args.universe,
        args.classes,
        args.candidates,
        args.tag_map,
        set(args.extra_tags),
    )
    if not args.dry_run:
        write_database(postgres_url(), loaded)
    report = render_report(loaded, coverage, args.dry_run)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(report, encoding="utf-8")
    missing = sum(1 for row in coverage if row["missing"])
    print(
        f"Funds {len(loaded['funds'])}. Share classes {len(loaded['classes'])}. "
        f"Filings {len(loaded['filings'])}. Facts {len(loaded['facts'])}. "
        f"Passages {len(loaded['passages'])} ({loaded.get('passages_before', len(loaded['passages']))} before deduplication)."
    )
    print(f"Classes missing a required fact group: {missing}.")
    print(f"Wrote {args.report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

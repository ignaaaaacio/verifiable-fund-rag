"""Resolve a question to share classes: ticker, then fund name, then class words."""

from __future__ import annotations

import re
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.engine import Connection

# Ordinary words that are also the first word of a fund name. A single token is
# only treated as a fund name when it is not one of these.
_NAME_SKIP = {
    "about", "after", "best", "better", "first", "funds", "index", "john", "large",
    "lord", "money", "other", "share", "small", "state", "stock", "their", "there",
    "total", "value", "which", "world", "year", "years",
}
STOP = {
    "a", "an", "the", "of", "and", "or", "for", "to", "in", "on", "at", "is", "are",
    "was", "what", "whats", "how", "much", "does", "do", "did", "its", "it", "my",
    "me", "about", "with", "from", "by", "be", "this", "that", "expense", "ratio",
    "return", "returns", "fee", "fees", "cost", "costs", "risk", "risks", "class",
    "shares", "share", "vs", "versus", "compare", "comparison",
}
_CLASS_A = re.compile(r"\bclass\s+([a-z0-9]+)\b", re.IGNORECASE)
_SHARES = re.compile(r"\b([a-z])\s+shares\b", re.IGNORECASE)
_NAMED = (
    (re.compile(r"\badmiral\b", re.IGNORECASE), "ADMIRAL"),
    (re.compile(r"\binvestor\b", re.IGNORECASE), "INVESTOR"),
    (re.compile(r"\binstitutional\b", re.IGNORECASE), "INSTITUTIONAL"),
    (re.compile(r"\br-?6\b", re.IGNORECASE), "R6"),
    (re.compile(r"\bf-?2\b", re.IGNORECASE), "F2"),
    (re.compile(r"\bf-?3\b", re.IGNORECASE), "F3"),
    (re.compile(r"\b529-?a\b", re.IGNORECASE), "529A"),
)


@dataclass(frozen=True)
class ShareClassRef:
    class_id: str
    ticker: str | None
    fund_name: str
    class_name: str
    is_main: bool
    series_id: str | None = None


def resolve(text: str, conn: Connection) -> list[ShareClassRef]:
    """Share classes named in `text`. Unknown text returns an empty list."""
    words = re.findall(r"[A-Za-z0-9]+", text or "")
    by_ticker = _by_ticker(conn, words)
    if by_ticker:
        return by_ticker
    kinds = _class_kinds(text or "")
    matched = _by_fund_name(conn, words)
    if matched:
        return _filter_classes(matched, kinds)
    if kinds:
        return _by_class_word(conn, kinds)
    return []


def _by_ticker(conn: Connection, words: list[str]) -> list[ShareClassRef]:
    seen: set[str] = set()
    found: list[ShareClassRef] = []
    for word in words:
        if word.lower() in STOP or not word.isalpha() or not 2 <= len(word) <= 5:
            continue
        key = word.upper()
        if key in seen:
            continue
        seen.add(key)
        rows = conn.execute(
            text(
                """
                SELECT sc.class_id, sc.series_id, sc.ticker, sc.name AS class_name, sc.is_main,
                       funds.name AS fund_name
                FROM share_classes sc
                JOIN funds ON funds.series_id = sc.series_id
                WHERE upper(sc.ticker) = :ticker
                ORDER BY sc.class_id
                """
            ),
            {"ticker": key},
        ).mappings()
        found.extend(_ref(row) for row in rows)
    return found


def _by_fund_name(conn: Connection, words: list[str]) -> list[dict]:
    text_words = {word.lower() for word in words}
    for phrase in _phrases(words):
        rows = list(
            conn.execute(
                text(
                    """
                    SELECT sc.class_id, sc.ticker, sc.name AS class_name, sc.class_type,
                           sc.is_main, funds.series_id, funds.name AS fund_name,
                           funds.main_class_id
                    FROM funds
                    JOIN share_classes sc ON sc.series_id = funds.series_id
                    WHERE funds.name ILIKE :pattern ESCAPE '\\'
                    ORDER BY funds.name, sc.class_id
                    """
                ),
                {"pattern": _like(phrase)},
            ).mappings()
        )
        if rows:
            return _best_series(rows, text_words)
    for token in name_tokens(words):
        rows = list(
            conn.execute(
                text(
                    """
                    SELECT sc.class_id, sc.ticker, sc.name AS class_name, sc.class_type,
                           sc.is_main, funds.series_id, funds.name AS fund_name,
                           funds.main_class_id
                    FROM funds
                    JOIN share_classes sc ON sc.series_id = funds.series_id
                    WHERE funds.name ILIKE :prefix ESCAPE '\\'
                       OR funds.name ILIKE :exact ESCAPE '\\'
                    ORDER BY funds.name, sc.class_id
                    """
                ),
                {"prefix": _prefix(token), "exact": token},
            ).mappings()
        )
        if rows:
            return _best_series(rows, text_words)
    return []


def name_tokens(words: list[str]) -> list[str]:
    """Short tokens that can be a fund's first word, such as EUPAC, after the ticker miss."""
    tokens = []
    for word in words:
        if not word.isalpha() or not 4 <= len(word) <= 5:
            continue
        if word.lower() in STOP or word.lower() in _NAME_SKIP:
            continue
        tokens.append(word)
    return tokens


def _by_class_word(conn: Connection, kinds: set[str]) -> list[ShareClassRef]:
    rows = conn.execute(
        text(
            """
            SELECT sc.class_id, sc.series_id, sc.ticker, sc.name AS class_name, sc.class_type,
                   sc.is_main, funds.name AS fund_name
            FROM share_classes sc
            JOIN funds ON funds.series_id = sc.series_id
            ORDER BY funds.name, sc.class_id
            """
        )
    ).mappings()
    return [_ref(row) for row in rows if _class_matches(row, kinds)]


def _filter_classes(rows: list[dict], kinds: set[str]) -> list[ShareClassRef]:
    if kinds:
        return [_ref(row) for row in rows if _class_matches(row, kinds)]
    mains = [row for row in rows if row["is_main"] or row["class_id"] == row.get("main_class_id")]
    return [_ref(row) for row in mains]


def _best_series(rows: list[dict], text_words: set[str]) -> list[dict]:
    grouped: dict[str, list[dict]] = {}
    for row in rows:
        grouped.setdefault(row["series_id"], []).append(row)
    ranked = []
    for series_id, group in grouped.items():
        name_words = {word.lower() for word in re.findall(r"[A-Za-z0-9]+", group[0]["fund_name"])}
        overlap = len(name_words & text_words)
        ranked.append((overlap, len(group[0]["fund_name"]), series_id))
    ranked.sort(reverse=True)
    best = ranked[0][0]
    chosen = {series_id for overlap, _length, series_id in ranked if overlap == best}
    return [row for row in rows if row["series_id"] in chosen]


def _phrases(words: list[str]) -> list[str]:
    phrases = []
    upper = min(8, len(words))
    for size in range(upper, 1, -1):
        for start in range(0, len(words) - size + 1):
            window = words[start : start + size]
            if all(word.lower() in STOP for word in window):
                continue
            phrases.append(" ".join(window))
    return phrases


def _like(phrase: str) -> str:
    return f"%{_escape_like(phrase)}%"


def _prefix(word: str) -> str:
    return f"{_escape_like(word)} %"


def _escape_like(phrase: str) -> str:
    return phrase.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _class_kinds(text: str) -> set[str]:
    kinds = {match.group(1).upper() for match in _CLASS_A.finditer(text)}
    kinds.update(match.group(1).upper() for match in _SHARES.finditer(text))
    for pattern, kind in _NAMED:
        if pattern.search(text):
            kinds.add(kind)
    return kinds


def _class_matches(row: dict, kinds: set[str]) -> bool:
    type_name = (row.get("class_type") or "").upper().replace("-", "").replace(" ", "")
    class_name = (row.get("class_name") or "").upper()
    for kind in kinds:
        if kind in {"ADMIRAL", "INVESTOR", "INSTITUTIONAL"}:
            if kind in class_name or type_name == kind:
                return True
            continue
        compact = kind.replace("-", "")
        if type_name == compact or class_name == kind or f"CLASS {kind}" in class_name:
            return True
    return False


def _ref(row: dict) -> ShareClassRef:
    return ShareClassRef(
        class_id=row["class_id"],
        ticker=row["ticker"],
        fund_name=row["fund_name"],
        class_name=row["class_name"],
        is_main=bool(row["is_main"]),
        series_id=row.get("series_id"),
    )

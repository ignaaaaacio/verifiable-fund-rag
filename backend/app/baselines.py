"""LLM-only and naive-RAG baselines. Neither writes to the database."""

from __future__ import annotations

import time

from sqlalchemy.engine import Connection

from app.llm import LLMResult
from app.prompts import PROMPT_VERSION, load_prompt
from app.search import Hit, hybrid_search

_GATES = {
    "g1": {"pass": None},
    "g2": {"pass": None},
    "g3": {"pass": None},
    "g4": {"pass": None},
}

_LLM_ONLY_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "answer": {"type": "string"},
        "claims": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {"text": {"type": "string"}},
                "required": ["text"],
            },
        },
    },
    "required": ["answer", "claims"],
}

_NAIVE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "answer": {"type": "string"},
        "claims": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "text": {"type": "string"},
                    "passage_ids": {"type": "array", "items": {"type": "integer"}},
                },
                "required": ["text", "passage_ids"],
            },
        },
    },
    "required": ["answer", "claims"],
}


def answer_llm_only(question: str, llm) -> dict:
    """Ask the model with no filings, no tools, and no citations."""
    started = time.perf_counter()
    generated = llm.complete(
        name="baseline_llm_only",
        schema=_LLM_ONLY_SCHEMA,
        system=load_prompt("baseline_llm_only.txt"),
        user=question,
    )
    claims = _text_claims(generated.data)
    answer = _answer_text(generated.data)
    status = "insufficient_evidence" if _unsure(answer, claims) else "answered"
    return _result(
        status=status,
        answer=answer,
        claims=claims,
        passages=[],
        generated=generated,
        started=started,
    )


def answer_naive_rag(question: str, conn: Connection, llm) -> dict:
    """Five hybrid-search passages, cited exactly as the model wrote the ids."""
    started = time.perf_counter()
    passages = [_passage(hit) for hit in hybrid_search(question, k=5, conn=conn)]
    generated = llm.complete(
        name="baseline_naive_rag",
        schema=_NAIVE_SCHEMA,
        system=load_prompt("baseline_naive_rag.txt"),
        user=_passage_prompt(question, passages),
    )
    claims = _cited_claims(generated.data)
    answer = _answer_text(generated.data)
    status = "insufficient_evidence" if _unsure(answer, claims) else "answered"
    return _result(
        status=status,
        answer=answer,
        claims=claims,
        passages=passages,
        generated=generated,
        started=started,
    )


def _result(
    *,
    status: str,
    answer: str,
    claims: list[dict],
    passages: list[dict],
    generated: LLMResult,
    started: float,
) -> dict:
    return {
        "status": status,
        "route": None,
        "answer": answer,
        "claims": claims,
        "facts": [],
        "passages": passages,
        "gates": {name: dict(value) for name, value in _GATES.items()},
        "timings_ms": {"total": int((time.perf_counter() - started) * 1000)},
        "model": generated.model,
        "prompt_version": PROMPT_VERSION,
        "asks_recommendation": False,
        "evidence_fact_ids": [],
        "evidence_passage_ids": [int(row["passage_id"]) for row in passages if row.get("passage_id") is not None],
        "tokens": {"prompt": generated.prompt_tokens, "completion": generated.completion_tokens},
        "declined_part": None,
        "reasoning_effort": generated.reasoning_effort,
    }


def _text_claims(data: dict) -> list[dict]:
    claims = []
    for item in _items(data):
        claims.append({"text": str(item.get("text") or ""), "kind": "text", "citations": []})
    return claims


def _cited_claims(data: dict) -> list[dict]:
    """Keep every passage id the model wrote, including ids that were not retrieved."""
    claims = []
    for item in _items(data):
        citations = []
        for passage_id in item.get("passage_ids") or []:
            citations.append({"type": "passage", "passage_id": int(passage_id)})
        claims.append({"text": str(item.get("text") or ""), "kind": "text", "citations": citations})
    return claims


def _items(data: dict) -> list[dict]:
    raw = data.get("claims") if isinstance(data, dict) else None
    if not isinstance(raw, list):
        return []
    return [item for item in raw if isinstance(item, dict)]


def _answer_text(data: dict) -> str:
    if not isinstance(data, dict):
        return ""
    return str(data.get("answer") or "")


def _unsure(answer: str, claims: list[dict]) -> bool:
    text = " ".join([answer, *(claim.get("text") or "" for claim in claims)]).lower()
    return "insufficient evidence" in text


def _passage(hit: Hit) -> dict:
    return {
        "passage_id": hit.passage_id,
        "score": hit.score,
        "series_id": hit.series_id,
        "section": hit.section,
        "content": hit.content,
        "accession_number": hit.accession_number,
        "filed_at": hit.filed_at,
        "cik": hit.cik,
        "fund_name": hit.fund_name,
        "ticker": "",
    }


def _passage_prompt(question: str, passages: list[dict]) -> str:
    lines = [question, "", "Passages:"]
    for row in passages:
        lines.append(f"passage {row['passage_id']}: {row.get('fund_name') or ''}")
        lines.append(row.get("content") or "")
        lines.append("")
    return "\n".join(lines).strip()

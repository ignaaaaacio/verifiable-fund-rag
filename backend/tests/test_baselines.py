"""Baselines and the dev-set guard. The model is a fake."""

import importlib.util
from datetime import date
from pathlib import Path

import pytest

from app.baselines import answer_llm_only, answer_naive_rag
from app.llm import LLMResult
from app.search import Hit


class _Scripted:
    def __init__(self, data):
        self.data = data

    def complete(self, **kwargs):
        return LLMResult(
            data=self.data,
            prompt_tokens=2,
            completion_tokens=3,
            latency_ms=4,
            model="fake",
            reasoning_effort="none",
        )


def _runner():
    path = Path(__file__).resolve().parents[2] / "eval" / "run_dev.py"
    spec = importlib.util.spec_from_file_location("run_dev_baselines", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _hit(passage_id: int) -> Hit:
    return Hit(
        passage_id=passage_id,
        score=0.4,
        series_id="S1",
        class_id="C1",
        section="strategy",
        tag=None,
        chunk_index=0,
        content="The fund invests in Europe.",
        accession_number="A",
        filed_at=date(2026, 1, 15),
        fund_name="Example Fund",
        cik="1",
    )


def test_llm_only_returns_the_answer_shape_with_no_citations():
    result = answer_llm_only(
        "What is the expense ratio of AGTHX?",
        _Scripted({"answer": "About 0.58%.", "claims": [{"text": "The expense ratio is about 0.58%."}]}),
    )
    assert {
        "status",
        "route",
        "answer",
        "claims",
        "passages",
        "facts",
        "gates",
        "timings_ms",
        "model",
        "evidence_fact_ids",
        "evidence_passage_ids",
    } <= set(result)
    assert result["status"] == "answered"
    assert result["route"] is None
    assert result["facts"] == []
    assert result["passages"] == []
    assert result["model"] == "fake"
    assert "total" in result["timings_ms"]
    assert result["gates"]["g1"] == {"pass": None}
    assert result["gates"]["g4"] == {"pass": None}
    assert result["claims"][0]["citations"] == []
    assert "fact_ids" not in result["claims"][0]
    assert "passage_ids" not in result["claims"][0]


def test_naive_rag_counts_a_citation_the_search_did_not_return(monkeypatch):
    monkeypatch.setattr("app.baselines.hybrid_search", lambda *args, **kwargs: [_hit(1)])
    result = answer_naive_rag(
        "What does the fund invest in?",
        object(),
        _Scripted({"answer": "It invests in bonds.", "claims": [{"text": "It invests in bonds.", "passage_ids": [99]}]}),
    )
    assert result["evidence_passage_ids"] == [1]
    assert result["claims"][0]["citations"] == [{"type": "passage", "passage_id": 99}]
    assert _runner()._fabricated(result) == 1


def test_naive_rag_does_not_route_or_run_sql(monkeypatch):
    def explode(*args, **kwargs):
        raise AssertionError(args)

    seen = {}

    def search(question, k=5, **kwargs):
        seen["k"] = k
        seen["question"] = question
        return [_hit(7)]

    monkeypatch.setattr("app.router.route_question", explode)
    monkeypatch.setattr("app.templates.execute_template", explode)
    monkeypatch.setattr("app.baselines.hybrid_search", search)
    result = answer_naive_rag(
        "What does the fund invest in?",
        object(),
        _Scripted({"answer": "Europe.", "claims": [{"text": "The fund invests in Europe.", "passage_ids": [7]}]}),
    )
    assert seen == {"k": 5, "question": "What does the fund invest in?"}
    assert result["passages"][0]["passage_id"] == 7
    assert _runner()._fabricated(result) == 0


def test_the_runner_refuses_a_non_dev_set_without_final():
    module = _runner()
    refused = module._parse(["--questions", "data/fundqa_auto.csv"])
    with pytest.raises(SystemExit, match="refusing to run a non-dev set without --final"):
        module._require_dev_set(module._question_path(refused.questions), refused.final)
    allowed = module._parse(["--questions", "data/fundqa_auto.csv", "--final"])
    module._require_dev_set(module._question_path(allowed.questions), allowed.final)
    dev = module._parse([])
    module._require_dev_set(module._question_path(dev.questions), dev.final)

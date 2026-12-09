"""Gate G3. The scorer is fake except for the cached-model test."""

from decimal import Decimal

import pytest

from app.ask import _judge_user, apply_gates, finish
from app.llm import LLMResult, LLMUnavailable
from app.nli import entailment, model_cached
from app.router import MetricRequest, RouteDecision


class _Scripted:
    def complete(self, **kwargs):
        raise LLMUnavailable("down")


class _Settings:
    def __init__(self, enabled=True, mode="llm"):
        self.g3_enabled = enabled
        self.g3_mode = mode
        self.g3_min_entailment = 0.5
        self.g4_min_score = 0.015


def _use(monkeypatch, mode="nli", enabled=True):
    monkeypatch.setattr("app.ask.get_settings", lambda: _Settings(enabled=enabled, mode=mode))


def _verdict(data):
    return LLMResult(
        data=data,
        prompt_tokens=1,
        completion_tokens=1,
        latency_ms=1,
        model="fake",
        reasoning_effort="none",
    )


def _passage(passage_id=1, content="Class A shares are subject to a maximum sales charge of 5.75%."):
    return {
        "passage_id": passage_id,
        "score": 0.9,
        "section": "fees",
        "content": content,
        "accession_number": "A",
        "fund_name": "Example Fund",
    }


def _claim(text, fact_ids=None, passage_ids=None, kind="text"):
    return {"text": text, "fact_ids": fact_ids or [], "passage_ids": passage_ids or [], "kind": kind}


def _fact():
    return {
        "fact_id": 1,
        "tag": "ExpensesOverAssets",
        "value": Decimal("0.0058"),
        "unit": "pure",
        "class_id": "C1",
        "metrics": ["expense_ratio"],
    }


def test_a_supported_claim_is_kept(monkeypatch):
    _use(monkeypatch, "nli")
    monkeypatch.setattr("app.ask.entailment_batch", lambda pairs: [0.91 for _ in pairs])
    claim = _claim("The fund charges a 5.75% maximum sales load.", passage_ids=[1])
    result = apply_gates([claim], [], [_passage()])
    assert result["claims"] == [claim]
    assert result["gates"]["g3"]["kept"] == 1
    assert result["gates"]["g3"]["dropped"] == 0
    assert result["gates"]["g3"]["pass"] is True
    assert result["gates"]["g3"]["drops"] == []


def test_the_hypothesis_keeps_the_sales_load_figure(monkeypatch):
    _use(monkeypatch, "nli")
    seen = []

    def record(pairs):
        seen.extend(pairs)
        return [0.91 for _ in pairs]

    monkeypatch.setattr("app.ask.entailment_batch", record)
    claim = _claim("The fund charges a 5.75% maximum sales load.", passage_ids=[1])
    apply_gates([claim], [], [_passage()])
    assert seen
    assert "5.75%" in seen[0][1]


def test_prefix_yes_strip_numbers_and_the_sentence_or_rule(monkeypatch):
    _use(monkeypatch, "nli")
    seen = []

    def record(pairs):
        seen.extend(pairs)
        return [0.9 for _ in pairs]

    monkeypatch.setattr("app.ask.entailment_batch", record)
    passage = _passage()
    passage["fund_name"] = "Dodge & Cox Stock Fund"
    claim = _claim("Yes. The prospectus says that the load is 5.75%.", passage_ids=[1])
    result = apply_gates([claim], [], [passage])
    assert result["claims"] == [claim]
    assert seen
    for premise, hypothesis in seen:
        assert premise.startswith("The Fund is Dodge & Cox Stock Fund. ")
        assert "5.75%" in hypothesis
        assert not hypothesis.lower().startswith("yes")
        assert "prospectus" not in hypothesis.lower()

    def by_sentence(pairs):
        scores = []
        for _premise, hypothesis in pairs:
            whole = "Alpha grows." in hypothesis and "Beta pays income." in hypothesis
            scores.append(0.2 if whole else 0.8)
        return scores

    monkeypatch.setattr("app.ask.entailment_batch", by_sentence)
    kept = apply_gates(
        [_claim("Alpha grows. Beta pays income.", passage_ids=[1])],
        [],
        [_passage(content="The Fund seeks growth.")],
    )
    assert kept["claims"]
    assert kept["gates"]["g3"]["pass"] is True

    def one_sentence_fails(pairs):
        scores = []
        for _premise, hypothesis in pairs:
            if "fails" in hypothesis or ("Alpha grows." in hypothesis and "Beta" in hypothesis):
                scores.append(0.2)
            else:
                scores.append(0.9)
        return scores

    monkeypatch.setattr("app.ask.entailment_batch", one_sentence_fails)
    dropped = apply_gates(
        [_claim("Alpha grows. Beta fails here.", passage_ids=[1])],
        [],
        [_passage(content="The Fund seeks growth.")],
    )
    assert dropped["claims"] == []
    assert dropped["gates"]["g3"]["dropped"] == 1


def test_an_unsupported_claim_is_dropped(monkeypatch):
    _use(monkeypatch, "nli")
    monkeypatch.setattr("app.ask.entailment_batch", lambda pairs: [0.2 for _ in pairs])
    claim = _claim("The fund invests primarily in foreign bonds.", passage_ids=[1])
    result = apply_gates([claim], [], [_passage(content="The fund invests in domestic stocks.")])
    assert result["claims"] == []
    assert result["removed"] == "the first claim failed"
    assert result["gates"]["g3"]["dropped"] == 1
    assert result["gates"]["g3"]["pass"] is False
    assert result["gates"]["g3"]["drops"] == [
        {"text": claim["text"], "entailment": 0.2},
    ]


def test_a_facts_only_claim_is_not_scored(monkeypatch):
    _use(monkeypatch, "nli")
    def boom(pairs):
        raise AssertionError(pairs)

    monkeypatch.setattr("app.ask.entailment_batch", boom)
    claim = _claim("The expense ratio is 0.58%.", fact_ids=[1], kind="fact")
    result = apply_gates([claim], [_fact()], [])
    assert result["claims"] == [claim]
    assert result["gates"]["g3"]["dropped"] == 0
    assert result["gates"]["g3"]["pass"] is True


def test_fallback_claims_skip_g3(monkeypatch):
    def boom(pairs):
        raise AssertionError(pairs)

    monkeypatch.setattr("app.ask.entailment_batch", boom)
    text = finish(
        "What does the fund invest in?",
        RouteDecision(route="text", text_query="invest"),
        [],
        [_passage(content="Unrelated market commentary.")],
        _Scripted(),
    )
    assert text["status"] == "insufficient_evidence"
    assert text["gates"]["g3"]["dropped"] == 0
    number = finish(
        "What is the expense ratio?",
        RouteDecision(route="number", metrics=[MetricRequest("expense_ratio")]),
        [_fact()],
        [],
        _Scripted(),
    )
    assert number["status"] == "answered_fallback"
    assert number["claims"]
    assert number["gates"]["g3"]["dropped"] == 0
    assert number["gates"]["g3"]["pass"] is True


def test_g3_disabled_is_a_no_op(monkeypatch):
    def boom(pairs):
        raise AssertionError(pairs)

    monkeypatch.setattr("app.ask.get_settings", lambda: _Settings(enabled=False, mode="llm"))
    monkeypatch.setattr("app.ask.entailment_batch", boom)
    claim = _claim("The fund invests primarily in Europe.", passage_ids=[1])
    result = apply_gates([claim], [], [_passage(content="Unrelated market commentary.")], _RaisingJudge())
    assert result["claims"] == [claim]
    assert result["gates"]["g3"] == {"kept": 1, "dropped": 0, "pass": True, "drops": []}


class _RaisingJudge:
    def complete(self, **kwargs):
        raise AssertionError(kwargs)


class _RecordingJudge:
    def __init__(self, data):
        self.data = data
        self.calls = []

    def complete(self, **kwargs):
        self.calls.append(kwargs)
        if kwargs.get("name") == "answer":
            return _verdict({
                "claims": [_claim("The fund invests in Europe.", passage_ids=[1], kind="text")],
                "declined_part": None,
            })
        return _verdict(self.data)


def test_the_judge_keeps_supported_claims_and_drops_the_rest(monkeypatch):
    _use(monkeypatch, "llm")
    judge = _RecordingJudge({
        "verdicts": [
            {"claim_index": 0, "supported": True, "reason": "stated"},
            {"claim_index": 1, "supported": True, "reason": "stated"},
            {"claim_index": 2, "supported": False, "reason": "the passage does not say this"},
        ]
    })
    kept_a = _claim("The fund invests in Europe.", passage_ids=[1])
    kept_b = _claim("The fund seeks growth.", passage_ids=[1])
    dropped = _claim("The fund invests in foreign bonds.", passage_ids=[1])
    result = apply_gates(
        [kept_a, kept_b, dropped],
        [],
        [_passage(content="The fund invests in Europe and seeks growth.")],
        judge,
    )
    assert result["claims"] == [kept_a, kept_b]
    assert result["removed"] is None
    assert result["gates"]["g3"]["dropped"] == 1
    assert result["gates"]["g3"]["pass"] is False
    assert result["gates"]["g3"]["drops"] == [
        {"text": dropped["text"], "reason": "the passage does not say this"},
    ]
    assert isinstance(result["gates"]["g3"]["ms"], int)
    assert len(judge.calls) == 1
    assert judge.calls[0]["timeout"] == 8.0
    assert judge.calls[0]["attempts"] == 1
    assert "This passage is from the prospectus of Example Fund." in judge.calls[0]["user"]
    assert "The fund invests in foreign bonds." in judge.calls[0]["user"]


def test_the_judge_is_told_the_passage_ticker():
    passage = _passage(content="The Fund tracks the S&P 500 Index.")
    passage["fund_name"] = "Vanguard 500 Index Fund"
    passage["ticker"] = "VFIAX"
    claim = _claim("VFIAX tracks the S&P 500 Index.", passage_ids=[1])
    user = _judge_user([(0, claim)], [passage])
    assert "This passage is from the prospectus of Vanguard 500 Index Fund (VFIAX)." in user
    assert "The Fund tracks the S&P 500 Index." in user
    bare = _passage(content="The Fund tracks the S&P 500 Index.")
    assert "This passage is from the prospectus of Example Fund." in _judge_user([(0, claim)], [bare])
    assert "()" not in _judge_user([(0, claim)], [bare])


def test_the_question_is_not_in_the_judge_request(monkeypatch):
    _use(monkeypatch, "llm")
    question = "ZEBRAQUESTION about where the fund invests"
    judge = _RecordingJudge({"verdicts": [{"claim_index": 0, "supported": True, "reason": "stated"}]})
    passage = _passage(content="The fund invests in Europe.")
    fact = _fact()
    fact["ticker"] = "ZEBRAFACT"
    result = finish(
        question,
        RouteDecision(route="text", text_query="invest"),
        [fact],
        [passage],
        judge,
    )
    assert result["status"] == "answered"
    judge_call = next(call for call in judge.calls if call["name"] == "g3_judge")
    blob = f"{judge_call['system']}\n{judge_call['user']}"
    assert question not in blob
    assert "ZEBRAFACT" not in blob
    assert "You answer from the evidence rows only." not in blob
    assert "This passage is from the prospectus of Example Fund." in judge_call["user"]
    assert "The fund invests in Europe." in judge_call["user"]


def test_a_judge_error_fails_closed(monkeypatch):
    _use(monkeypatch, "llm")

    class Down:
        def complete(self, **kwargs):
            raise LLMUnavailable("timeout")

    claim = _claim("The fund invests in Europe.", passage_ids=[1])
    result = apply_gates([claim], [], [_passage(content="The fund invests in Europe.")], Down())
    assert result["claims"] == []
    assert result["removed"] == "the first claim failed"
    assert result["gates"]["g3"]["pass"] is False
    assert result["gates"]["g3"]["drops"] == [{"text": claim["text"], "reason": "judge unavailable"}]


def test_off_and_nli_keep_their_behavior(monkeypatch):
    claim = _claim("The fund invests primarily in Europe.", passage_ids=[1])
    passage = _passage(content="Unrelated market commentary.")

    def boom(pairs):
        raise AssertionError(pairs)

    _use(monkeypatch, "off")
    monkeypatch.setattr("app.ask.entailment_batch", boom)
    off = apply_gates([claim], [], [passage], _RaisingJudge())
    assert off["claims"] == [claim]
    assert off["gates"]["g3"] == {"kept": 1, "dropped": 0, "pass": True, "drops": []}

    _use(monkeypatch, "llm", enabled=False)
    disabled = apply_gates([claim], [], [passage], _RaisingJudge())
    assert disabled["claims"] == [claim]
    assert disabled["gates"]["g3"]["dropped"] == 0

    _use(monkeypatch, "nli")
    monkeypatch.setattr("app.ask.entailment_batch", lambda pairs: [0.2 for _ in pairs])
    scored = apply_gates([claim], [], [passage], _RaisingJudge())
    assert scored["claims"] == []
    assert scored["gates"]["g3"]["drops"] == [{"text": claim["text"], "entailment": 0.2}]


@pytest.mark.slow
def test_cached_model_entails_a_stated_load_and_rejects_an_unrelated_passage():
    if not model_cached():
        pytest.skip("NLI model is not cached")
    claim = "The fund charges a 5.75% maximum sales load."
    supported = entailment(
        "Class A shares are subject to a maximum sales charge of 5.75%.",
        claim,
    )
    unrelated = entailment(
        "The fund invests primarily in common stocks of large-cap companies.",
        claim,
    )
    assert supported >= 0.5
    assert unrelated < 0.5
    named = entailment(
        "The Fund seeks long-term growth of principal and income.",
        "The Dodge & Cox Stock Fund seeks long-term growth of principal and income.",
        fund_name="Dodge & Cox Stock Fund",
    )
    assert named >= 0.5

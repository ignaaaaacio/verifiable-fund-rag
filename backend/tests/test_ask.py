"""Router rules, evidence gates, and POST /v1/ask. The model is always a fake."""

import importlib.util
import re
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.ask import (
    _facts,
    _passages,
    _resolve_all,
    apply_gates,
    citation_lock,
    class_over_series,
    finish,
    format_value,
    g4_check,
    premise_claims,
    removal_reason,
)
from app.llm import LLMResult, LLMUnavailable, OpenAIClient
from app.main import app
from app.prompts import PROMPT_VERSION
from app.resolve import ShareClassRef, name_tokens
from app.router import MetricRequest, RouteDecision, few_shot_examples, route_by_rules, route_question

client = TestClient(app)


class Scripted:
    def __init__(self, data=None, fail=False):
        self.data = data or {}
        self.fail = fail
        self.calls = 0

    def complete(self, **kwargs):
        self.calls += 1
        if self.fail:
            raise LLMUnavailable("down")
        if kwargs.get("name") == "g3_judge":
            indexes = [int(item) for item in re.findall(r"^Claim (\d+):", kwargs.get("user") or "", flags=re.M)]
            verdicts = [
                {"claim_index": index, "supported": True, "reason": "supported"}
                for index in indexes
            ]
            return LLMResult(
                data={"verdicts": verdicts},
                prompt_tokens=3,
                completion_tokens=4,
                latency_ms=5,
                model="fake",
                reasoning_effort="none",
            )
        return LLMResult(
            data=self.data,
            prompt_tokens=3,
            completion_tokens=4,
            latency_ms=5,
            model="fake",
            reasoning_effort="none",
        )


class _Rejects(Scripted):
    """The generator returns the given claim. The judge rejects it."""

    def __init__(self, marker):
        super().__init__(data={})
        self.marker = marker

    def complete(self, **kwargs):
        if kwargs.get("name") == "g3_judge":
            return LLMResult(
                data={"verdicts": [{"claim_index": 0, "supported": False, "reason": "not in the passage"}]},
                prompt_tokens=1,
                completion_tokens=1,
                latency_ms=1,
                model="fake",
                reasoning_effort="none",
            )
        self.calls += 1
        return LLMResult(
            data=_answer(_claim(f"The fund invests {self.marker} of its assets in Europe.", passage_ids=[7], kind="text")),
            prompt_tokens=3,
            completion_tokens=4,
            latency_ms=5,
            model="fake",
            reasoning_effort="none",
        )


def _ratio(value="0.0058", fact_id=1):
    return {
        "fact_id": fact_id,
        "tag": "ExpensesOverAssets",
        "value": Decimal(value),
        "unit": "pure",
        "class_id": "C1",
        "class_name": "Class A",
        "ticker": "AGTHX",
        "period": None,
        "accession_number": "0000051931-26-001095",
        "filed_at": "2026-01-15",
        "metrics": ["expense_ratio"],
    }


def _decision(route="number", recommend=False):
    metrics = [MetricRequest("expense_ratio")] if route in {"number", "mixed"} else []
    return RouteDecision(route=route, metrics=metrics, asks_recommendation=recommend, text_query="risk")


def _answer(*claims, declined=None):
    return {"claims": list(claims), "declined_part": declined}


def _claim(text, fact_ids=None, passage_ids=None, kind="fact"):
    return {
        "text": text,
        "fact_ids": fact_ids or [],
        "passage_ids": passage_ids or [],
        "kind": kind,
    }


def test_a_short_fund_name_is_kept_and_ordinary_words_are_not():
    assert name_tokens(["What", "does", "EUPAC", "invest", "in"]) == ["EUPAC"]
    assert name_tokens(["Which", "is", "better", "stock", "index"]) == []


def test_keyword_rules_cover_number_text_and_mixed():
    number = route_by_rules("What is the expense ratio of AGTHX?")
    text = route_by_rules("What does the fund invest in?")
    mixed = route_by_rules("What is the expense ratio and the risk of AGTHX?")
    advice = route_by_rules("Which is better, VFIAX or FXAIX?")
    assert number.route == "number"
    assert any(metric.template == "expense_ratio" for metric in number.metrics)
    assert text.route == "text"
    assert mixed.route == "mixed"
    assert advice.asks_recommendation is True
    assert text.text_query


def test_router_uses_rules_when_the_model_is_down():
    decision = route_question("What is the expense ratio of AGTHX?", Scripted(fail=True))
    assert decision.source == "rules"
    assert decision.route == "number"


def test_few_shots_come_from_the_dev_file_only(tmp_path):
    path = tmp_path / "fundqa_dev.csv"
    path.write_text(
        "question,expected_route\n"
        "What is the fee?,number\n"
        "What is the risk?,text\n"
        "Buy this,decline\n",
        encoding="utf-8",
    )
    shots = few_shot_examples(path)
    assert shots == [
        {"question": "What is the fee?", "route": "number"},
        {"question": "What is the risk?", "route": "text"},
    ]
    assert few_shot_examples(tmp_path / "missing.csv") == []


def _response(content: str):
    class Response:
        class Choice:
            class Message:
                pass

            message = Message()

        choices = [Choice()]

        class Usage:
            prompt_tokens = 2
            completion_tokens = 1

        usage = Usage()

    Response.Choice.message.content = content
    return Response()


def test_request_payload_has_no_temperature(monkeypatch):
    import app.llm as llm

    llm._reasoning_rejected = False
    llm._reasoning_logged = False
    calls = []

    class Completions:
        def create(self, **kwargs):
            calls.append(kwargs)
            return _response('{"ok": true}')

    class FakeClient:
        def __init__(self, **kwargs):
            self.chat = type("Chat", (), {"completions": Completions()})()

    import openai

    monkeypatch.setattr(openai, "OpenAI", FakeClient)
    schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {"ok": {"type": "boolean"}},
        "required": ["ok"],
    }
    route = OpenAIClient(api_key="test-key", model="fake").complete(
        name="route", schema=schema, system="Route.", user="What is the expense ratio of AGTHX?"
    )
    answer = OpenAIClient(api_key="test-key", model="fake").complete(
        name="answer", schema=schema, system="Answer.", user="evidence"
    )
    assert "temperature" not in calls[0]
    assert "temperature" not in calls[1]
    assert calls[0]["reasoning_effort"] == "none"
    assert calls[0]["max_completion_tokens"] == 200
    assert calls[1]["max_completion_tokens"] == 800
    assert calls[0]["response_format"]["json_schema"]["strict"] is True
    assert route.reasoning_effort == "none"
    assert answer.data == {"ok": True}


def test_rejected_reasoning_effort_is_omitted_once(monkeypatch, caplog):
    import app.llm as llm

    llm._reasoning_rejected = False
    llm._reasoning_logged = False
    calls = []

    class Completions:
        def create(self, **kwargs):
            calls.append(kwargs)
            if "reasoning_effort" in kwargs:
                raise RuntimeError("Unsupported value: reasoning_effort 'none' is not supported")
            return _response('{"ok": true}')

    class FakeClient:
        def __init__(self, **kwargs):
            self.chat = type("Chat", (), {"completions": Completions()})()

    import openai

    monkeypatch.setattr(openai, "OpenAI", FakeClient)
    schema = {"type": "object", "additionalProperties": False, "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}
    with caplog.at_level("WARNING"):
        first = OpenAIClient(api_key="test-key", model="fake").complete(
            name="route", schema=schema, system="s", user="u"
        )
        second = OpenAIClient(api_key="test-key", model="fake").complete(
            name="answer", schema=schema, system="s", user="u"
        )
    assert "temperature" not in calls[0]
    assert calls[0]["reasoning_effort"] == "none"
    assert "reasoning_effort" not in calls[1]
    assert "reasoning_effort" not in calls[2]
    assert first.reasoning_effort is None
    assert second.reasoning_effort is None
    assert caplog.text.count("omitting it") == 1
    llm._reasoning_rejected = False
    llm._reasoning_logged = False


def test_insufficient_evidence_counts_as_a_decline():
    path = Path(__file__).resolve().parents[2] / "eval" / "run_dev.py"
    spec = importlib.util.spec_from_file_location("run_dev_scoring", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module._is_decline("declined")
    assert module._is_decline("insufficient_evidence")
    assert not module._is_decline("answered")
    assert not module._is_decline("answered_fallback")
    assert module._value_present("0.045", ["0.0450", "4.50%"])
    assert module._value_present("0.004", ["0.0040"])
    assert module._value_present("50000.0000", ["50000"])
    assert not module._value_present("0.045", ["0.0375"])


def test_missing_key_is_unavailable():
    with pytest.raises(LLMUnavailable):
        OpenAIClient(api_key="").complete(name="route", schema={}, system="s", user="u")


def test_g1_drops_an_unknown_id():
    kept, dropped = citation_lock(
        [_claim("The expense ratio is 0.58%.", fact_ids=[1]), _claim("Also 0.58%.", fact_ids=[99])],
        {1},
        set(),
    )
    assert dropped == 1
    assert kept[0]["fact_ids"] == [1]
    result = finish(
        "ratio",
        _decision(),
        [_ratio()],
        [],
        Scripted(data=_answer(
            _claim("The expense ratio is 0.58%.", fact_ids=[1]),
            _claim("The expense ratio is 0.58%.", fact_ids=[99]),
        )),
    )
    assert result["status"] == "answered"
    assert result["gates"]["g1"]["dropped"] == 1
    assert len(result["claims"]) == 1


def test_first_failing_claim_blocks_the_answer():
    result = finish(
        "ratio",
        _decision(),
        [_ratio()],
        [],
        Scripted(data=_answer(
            _claim("The ratio is 9%.", fact_ids=[1]),
            _claim("The expense ratio is 0.58%.", fact_ids=[1]),
        )),
    )
    assert result["status"] == "insufficient_evidence"
    assert result["claims"] == []
    assert result["gates"]["g4"]["pass"] is True
    assert removal_reason([{"n": 1}, {"n": 2}], [{"n": 2}]) == "the first claim failed"
    half = finish(
        "ratio",
        _decision(),
        [_ratio()],
        [],
        Scripted(data=_answer(
            _claim("The expense ratio is 0.58%.", fact_ids=[1]),
            _claim("The ratio is 9%.", fact_ids=[1]),
            _claim("The ratio is 8%.", fact_ids=[1]),
        )),
    )
    assert half["status"] == "insufficient_evidence"
    assert half["claims"] == []


def test_g4_blocks_a_fund_with_no_evidence():
    model = Scripted(data=_answer(_claim("The expense ratio is 0.58%.", fact_ids=[1])))
    result = finish("ratio", _decision(), [], [], model)
    assert result["status"] == "insufficient_evidence"
    assert result["gates"]["g4"]["pass"] is False
    assert model.calls == 0
    covered = finish("nope", _decision(), [], [], model, uncovered=["NOTAFUND"])
    assert covered["gates"]["g4"]["reason"] == "fund not covered"
    assert model.calls == 0
    weak = g4_check(_decision("text"), [], [{"passage_id": 7, "score": 0.001, "content": "risk"}], 0.015)
    assert weak == (False, "no passage scored at least 0.015")


def test_llm_down_returns_a_cited_table_or_excerpts():
    down = Scripted(fail=True)
    number = finish("ratio", _decision(), [_ratio()], [], down)
    assert number["status"] == "answered_fallback"
    assert "0.58%" in number["answer"]
    assert number["claims"][0]["citations"][0]["accession"] == "0000051931-26-001095"
    text = finish(
        "risk",
        _decision("text"),
        [],
        [{"passage_id": 7, "score": 0.02, "section": "risk", "content": "The fund holds 50 stocks.", "accession_number": "A", "fund_name": "Growth"}],
        down,
    )
    assert text["status"] == "insufficient_evidence"


def test_correction_and_confirmation_pass_when_the_filed_number_is_copied():
    result = finish(
        "Is the expense ratio 1%? The expense ratio is 0.58%.",
        _decision(),
        [_ratio()],
        [],
        Scripted(data=_answer(
            _claim("The expense ratio is 0.58%.", fact_ids=[1], kind="correction"),
            _claim("The expense ratio is 0.58%.", fact_ids=[1], kind="confirmation"),
        )),
    )
    assert result["status"] == "answered"
    kinds = [claim["kind"] for claim in result["claims"]]
    assert "correction" in kinds
    assert "confirmation" in kinds
    assert "0.58%" in result["answer"]
    assert result["model"] == "fake"
    assert result["prompt_version"] == PROMPT_VERSION


class _G3Off:
    g3_enabled = False
    g3_mode = "off"
    g3_min_entailment = 0.5
    g4_min_score = 0.015


def _passage_only(text, content):
    return (
        _claim(text, passage_ids=[7], kind="text"),
        {
            "passage_id": 7,
            "score": 0.9,
            "section": "risk",
            "content": content,
            "accession_number": "A",
            "fund_name": "Example Fund",
        },
    )


def test_g2_skips_a_passage_only_below_investment_grade_claim(monkeypatch):
    monkeypatch.setattr("app.ask.get_settings", lambda: _G3Off())
    claim, passage = _passage_only(
        "The fund may invest up to 20% of its assets in below-investment-grade securities.",
        "Below investment-grade securities risk.",
    )
    result = apply_gates([claim], [], [passage])
    assert result["claims"] == [claim]
    assert result["gates"]["g2"]["dropped"] == 0


def test_g2_skips_a_passage_only_diversification_claim(monkeypatch):
    monkeypatch.setattr("app.ask.get_settings", lambda: _G3Off())
    claim, passage = _passage_only(
        "The fund is diversified and invests at least 80% of its net assets in equities.",
        "The fund invests primarily in equities.",
    )
    result = apply_gates([claim], [], [passage])
    assert result["claims"] == [claim]
    assert result["gates"]["g2"]["dropped"] == 0


def test_a_correction_checks_the_filed_figure_and_not_the_users(monkeypatch):
    monkeypatch.setattr("app.ask.get_settings", lambda: _G3Off())
    claim = _claim("The expense ratio is 0.58%, not 1.30%.", fact_ids=[1], kind="correction")
    result = apply_gates([claim], [_ratio()], [])
    assert result["claims"] == [claim]
    assert result["gates"]["g2"]["dropped"] == 0


def test_a_claim_that_says_the_evidence_is_missing_is_dropped(monkeypatch):
    monkeypatch.setattr("app.ask.get_settings", lambda: _G3Off())
    claim = _claim(
        "The provided evidence does not state what percentage of the fund is invested in Apple.",
        fact_ids=[1],
    )
    result = apply_gates([claim], [_ratio()], [])
    assert result["claims"] == []
    assert result["removed"] == "the first claim failed"
    assert result["gates"]["g3"]["drops"][0]["reason"] == "the claim says the evidence is missing"


def test_a_class_label_does_not_pull_in_every_fund(monkeypatch):
    pimco = ShareClassRef("C1", "PTTAX", "PIMCO Total Return Fund", "A", True, "S1")
    other = ShareClassRef("C2", "ABALX", "American Balanced Fund", "Class A", True, "S2")

    def fake_resolve(mention, conn):
        if mention == "Class A":
            return [pimco, other]
        return [pimco]

    monkeypatch.setattr("app.ask.named_tickers", lambda question, conn: [])
    monkeypatch.setattr("app.ask.resolve", fake_resolve)
    decision = RouteDecision(
        route="mixed",
        fund_mentions=["PIMCO Total Return Fund", "Class A"],
        metrics=[MetricRequest("expense_ratio")],
    )
    refs, uncovered = _resolve_all(
        "What does PIMCO Total Return Fund invest in, and what is its expense ratio for Class A?",
        decision,
        None,
    )
    assert [ref.class_id for ref in refs] == ["C1"]
    assert uncovered == []


def test_an_expense_example_assumption_is_not_a_premise():
    question = (
        "In the prospectus expense example, what would a $10,000 investment in PRGFX "
        "cost over 3 years, assuming a 5% annual return?"
    )
    year3 = {
        "fact_id": 3,
        "tag": "ExpenseExampleYear03",
        "value": Decimal("211"),
        "unit": "USD",
        "class_id": "C1",
        "dcml": 0,
        "metrics": ["expense_example"],
    }
    year10 = {**year3, "fact_id": 10, "tag": "ExpenseExampleYear10", "value": Decimal("822")}
    assert premise_claims(question, [year3, year10]) == []
    decision = RouteDecision(route="number", metrics=[MetricRequest("expense_example")])
    result = finish(
        question,
        decision,
        [year3, year10],
        [],
        Scripted(data=_answer(_claim("The 3-year cost is $211.", fact_ids=[3]))),
    )
    assert result["status"] == "answered"
    assert all(claim["kind"] != "correction" for claim in result["claims"])
    assert "$211" in result["answer"]


def test_the_dev_false_premises_are_still_corrected():
    fee = {**_ratio("0.0060"), "fact_id": 2, "tag": "ManagementFeesOverAssets", "dcml": 4}
    ratio = {**_ratio("0.0041"), "tag": "ExpensesOverAssets", "dcml": 4}
    year10 = {
        "fact_id": 10,
        "tag": "ExpenseExampleYear10",
        "value": Decimal("1888"),
        "unit": "USD",
        "class_id": "C1",
        "dcml": 0,
        "metrics": ["expense_example"],
    }
    cheaper = {**year10, "fact_id": 11, "value": Decimal("115")}
    stated = [
        ("MFS International Equity Fund (MIEJX) charges a 1.30% management fee. What is its total annual expense ratio?", [fee]),
        ("The prospectus example shows BlackRock Technology Opportunities Fund (BGSAX) costing $3,398 over 10 years. What does it show for 5 years?", [year10]),
        ("I read that Dodge & Cox Income Fund (DODIX) has an expense ratio of 1.21%. How much of that is the management fee?", [ratio]),
        ("The prospectus example shows Vanguard Total International Stock Index Fund (VTIAX) costing $69 over 10 years. What does it show for 5 years?", [cheaper]),
    ]
    for question, facts in stated:
        claims = premise_claims(question, facts)
        assert claims and claims[0]["kind"] == "correction", question


def test_a_ticker_pins_the_share_class_and_the_fee_passes_g2(monkeypatch):
    specs = {
        "LDLVX": ("C000156628", "Class R6", "0.0025", "ManagementFeesOverAssets", "management_fee", "The management fee is 0.25%."),
        "CGFAX": ("C000025073", "Class 529-A", "0.0062", "ExpensesOverAssets", "expense_ratio", "The expense ratio is 0.62%."),
        "CAIFX": ("C000068596", "Class F-2", "0.0037", "ExpensesOverAssets", "expense_ratio", "The expense ratio is 0.37%."),
    }

    def fake_tickers(question, conn):
        for ticker, (class_id, class_name, *_rest) in specs.items():
            if ticker in question:
                return [ShareClassRef(class_id, ticker, "Fund", class_name, False, "S1")]
        return []

    def fail_resolve(mention, conn):
        raise AssertionError(mention)

    monkeypatch.setattr("app.ask.named_tickers", fake_tickers)
    monkeypatch.setattr("app.ask.resolve", fail_resolve)

    def fake_template(conn, name, **params):
        for _ticker, (class_id, _class_name, value, tag, template, _text) in specs.items():
            if params.get("class_id") == class_id and name == template:
                return [{"fact_id": 1, "tag": tag, "value": Decimal(value), "unit": "pure", "class_id": class_id, "dcml": 4}]
        return []

    monkeypatch.setattr("app.ask.execute_template", fake_template)
    for ticker, (class_id, class_name, _value, _tag, template, claim) in specs.items():
        question = f"What fee does {class_name} ({ticker}) charge?"
        decision = RouteDecision(
            route="number",
            fund_mentions=["Fund", class_name, ticker],
            metrics=[MetricRequest(template)],
        )
        refs, uncovered = _resolve_all(question, decision, None)
        assert [ref.class_id for ref in refs] == [class_id]
        assert uncovered == []
        facts = _facts(None, refs, decision)
        assert facts
        assert {fact["class_id"] for fact in facts} == {class_id}
        assert {fact["ticker"] for fact in facts} == {ticker}
        result = finish(question, decision, facts, [], Scripted(data=_answer(_claim(claim, fact_ids=[1]))))
        assert result["status"] == "answered"
        assert result["gates"]["g2"]["dropped"] == 0


def test_class_words_filter_the_named_fund_only(monkeypatch):
    calls = []

    def fake_resolve(mention, conn):
        calls.append(mention)
        if "Lord Abbett" in mention and "R6" in mention:
            return [ShareClassRef("C1", "LDLVX", "Lord Abbett Short Duration Income Fund", "Class R6", False, "S1")]
        return [ShareClassRef(f"C{index}", f"T{index}", "Other", "Class R6", False, f"S{index}") for index in range(3)]

    monkeypatch.setattr("app.ask.named_tickers", lambda question, conn: [])
    monkeypatch.setattr("app.ask.resolve", fake_resolve)
    refs, uncovered = _resolve_all(
        "What is the expense ratio of Lord Abbett Short Duration Income Fund Class R6?",
        RouteDecision(
            route="number",
            fund_mentions=["Lord Abbett Short Duration Income Fund", "Class R6"],
            metrics=[MetricRequest("expense_ratio")],
        ),
        None,
    )
    assert calls == ["Lord Abbett Short Duration Income Fund R6"]
    assert [ref.ticker for ref in refs] == ["LDLVX"]
    assert uncovered == []


def test_an_objective_question_searches_the_objective_section(monkeypatch):
    seen = {}

    def fake_search(q, k=5, series_ids=None, sections=None, conn=None, **kwargs):
        seen["q"] = q
        seen["sections"] = sections
        return []

    monkeypatch.setattr("app.ask.hybrid_search", fake_search)
    decision = RouteDecision(route="text", text_query="risk", fund_mentions=["Dodge & Cox Income Fund"])
    ref = ShareClassRef("C1", "DODIX", "Dodge & Cox Income Fund", "Class I", True, "S1")
    _passages(
        "What is the investment objective of the Dodge & Cox Income Fund?",
        decision,
        [ref],
        type("Conn", (), {"rollback": staticmethod(lambda: None)})(),
    )
    assert seen["sections"] == ["objective"]
    assert "objective" in seen["q"].lower()


def test_a_number_copied_from_a_passage_passes_g2():
    passage = {
        "passage_id": 7,
        "score": 0.02,
        "section": "strategy",
        "content": "The fund invests at least 80% of its net assets in Europe.",
        "accession_number": "A",
        "fund_name": "EUPAC FUND",
    }
    result = finish(
        "What does EUPAC invest in?",
        _decision("text"),
        [],
        [passage],
        Scripted(data=_answer(_claim("The fund invests at least 80% of its net assets in Europe.", passage_ids=[7], kind="text"))),
    )
    assert result["status"] == "answered"
    assert "80%" in result["answer"]
    invented = finish(
        "What does EUPAC invest in?",
        _decision("text"),
        [],
        [passage],
        _Rejects("99%"),
    )
    assert invented["status"] == "insufficient_evidence"


def test_a_recommendation_is_declined_with_the_facts():
    result = finish(
        "Which is better?",
        _decision(recommend=True),
        [_ratio()],
        [],
        Scripted(data=_answer(
            _claim("The expense ratio is 0.58%.", fact_ids=[1]),
            declined="This does not recommend a fund.",
        )),
    )
    assert result["status"] == "declined"
    assert "0.58%" in result["answer"]
    assert "does not recommend" in result["answer"]


def test_values_keep_the_filed_precision():
    assert format_value(_ratio()) == "0.58%"
    assert format_value({"value": Decimal("1259"), "unit": "USD", "tag": "ExpenseExampleYear10"}) == "$1,259"


def test_a_finer_ratio_is_marked_rounded_in_the_sec_data():
    fact = _ratio("0.0001")
    fact["dcml"] = 6
    fact["ticker"] = "FXAIX"
    assert format_value(fact) == "0.01% (rounded in the SEC data)"
    generated = finish(
        "What is the expense ratio of FXAIX?",
        _decision(),
        [fact],
        [],
        Scripted(data=_answer(_claim("FXAIX has expenses of 0.01%.", fact_ids=[1]))),
    )
    fallback = finish("What is the expense ratio of FXAIX?", _decision(), [fact], [], Scripted(fail=True))
    assert "0.01% (rounded in the SEC data)" in generated["answer"]
    assert "0.01% (rounded in the SEC data)" in fallback["answer"]
    assert format_value({**fact, "dcml": 4}) == "0.01%"


def test_citations_include_the_filing_cik():
    fact = _ratio()
    fact["cik"] = "0000051931"
    fact["fund_name"] = "Growth Fund of America"
    fact["metrics"] = ["expense_ratio"]
    passage = {
        "passage_id": 9,
        "section": "Strategy",
        "content": "The fund invests primarily in Europe.",
        "accession_number": "0000051931-26-000586",
        "fund_name": "EUPAC FUND",
        "filed_at": "2026-01-02",
        "cik": "51931",
        "score": 1.0,
    }
    result = finish(
        "What does the fund invest in?",
        _decision(route="mixed"),
        [fact],
        [passage],
        Scripted(
            data=_answer(
                _claim("The expense ratio is 0.58%.", fact_ids=[1]),
                _claim("It invests primarily in Europe.", passage_ids=[9]),
            )
        ),
    )
    fact_cite, passage_cite = result["claims"][0]["citations"][0], result["claims"][1]["citations"][0]
    assert fact_cite["cik"] == "0000051931"
    assert fact_cite["fund"] == "Growth Fund of America"
    assert passage_cite["cik"] == "51931"
    assert passage_cite["text"] == "The fund invests primarily in Europe."
    assert passage_cite["filed"] == "2026-01-02"


def test_stated_numbers_are_corrected_or_confirmed_at_filed_precision():
    fee = {**_ratio("0.0060"), "fact_id": 2, "tag": "ManagementFeesOverAssets", "dcml": 4}
    ratio = {**_ratio("0.0096"), "dcml": 4}
    above = premise_claims("The fund charges a 1.30% management fee.", [fee])
    below = premise_claims("The fund charges a 0.40% management fee.", [fee])
    equal = premise_claims("The fund has an expense ratio of 0.96%.", [ratio])
    rounded = premise_claims(
        "The fund has an expense ratio of 0.96%.",
        [{**ratio, "value": Decimal("0.00958"), "dcml": 4}],
    )
    assert above[0]["kind"] == "correction" and "not 1.30%" in above[0]["text"]
    assert below[0]["kind"] == "correction" and "not 0.40%" in below[0]["text"]
    assert equal[0]["kind"] == "confirmation"
    assert rounded[0]["kind"] == "confirmation"
    assert premise_claims("What is the expense ratio of AGTHX?", [ratio]) == []
    result = finish(
        "The fund charges a 1.30% management fee. What is the total expense ratio?",
        _decision(),
        [fee, ratio],
        [],
        Scripted(data=_answer(_claim("The expense ratio is 0.96%.", fact_ids=[1]))),
    )
    assert result["status"] == "answered"
    assert result["claims"][0]["kind"] == "correction"
    assert result["claims"][0]["citations"][0]["fact_id"] == 2
    assert "0.96%" in result["claims"][1]["text"]


def test_a_waiver_question_loads_the_waiver_and_both_ratios():
    decision = route_by_rules(
        "After fee waivers, what is the net expense ratio, and how large is the waiver?"
    )
    names = {metric.template for metric in decision.metrics}
    assert "fee_waiver" in names
    assert "expense_ratio" in names


def test_mixed_route_answers_whichever_side_has_evidence():
    passage = {
        "passage_id": 7,
        "score": 0.02,
        "section": "principal_risk",
        "content": "Below investment-grade securities risk.",
        "accession_number": "A",
        "fund_name": "Dodge & Cox Income Fund",
    }
    decision = RouteDecision(route="mixed", text_query="below investment grade")
    result = finish(
        "Can the fund hold below-investment-grade bonds, and what risk does that carry?",
        decision,
        [],
        [passage],
        Scripted(data=_answer(_claim("Below investment-grade securities risk.", passage_ids=[7], kind="text"))),
    )
    assert result["status"] == "answered"
    assert result["gates"]["g4"]["pass"] is True
    assert result["declined_part"] == "Not answered from a filed figure."
    blocked = g4_check(decision, [], [{"passage_id": 1, "score": 0.001, "content": "x"}], 0.015)
    assert blocked[0] is False


def test_a_class_filing_replaces_the_series_value_even_when_it_is_zero():
    series = {"tag": "MaximumSalesChargeImposedOnPurchasesOverOfferingPrice", "class_id": None, "value": Decimal("0.05"), "fact_id": 1}
    filed_zero = {"tag": "MaximumSalesChargeImposedOnPurchasesOverOfferingPrice", "class_id": "C1", "value": Decimal("0"), "fact_id": 2}
    assert [fact["fact_id"] for fact in class_over_series([series, filed_zero])] == [2]
    assert class_over_series([series]) == [series]
    assert format_value(filed_zero) == "0%"


def test_empty_question_is_rejected():
    assert client.post("/v1/ask", json={"question": ""}).status_code == 422
    assert client.post("/v1/ask", json={"question": "   "}).status_code == 422
    assert client.post("/v1/ask", json={"question": "x" * 501}).status_code == 422
    assert "/v1/ask" in client.get("/openapi.json").json()["paths"]

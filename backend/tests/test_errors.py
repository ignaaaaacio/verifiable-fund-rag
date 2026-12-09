"""Database and unexpected failures on the query routes."""

import logging

from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeout

from app.main import app

client = TestClient(app)
_BODY = {
    "error": "database_unavailable",
    "message": "The fund database is temporarily unavailable. Please try again.",
}


class _Down:
    def connect(self):
        raise OperationalError("down", None, None, Exception("connection refused"))


def _routes(monkeypatch) -> None:
    down = _Down()
    for target in ("app.db.get_engine", "app.api.facts.get_engine", "app.api.search.get_engine"):
        monkeypatch.setattr(target, lambda down=down: down)


def test_a_down_engine_returns_503(monkeypatch):
    _routes(monkeypatch)
    response = client.post("/v1/ask", json={"question": "What is the expense ratio of AGTHX?"})
    assert response.status_code == 503
    assert response.json() == _BODY
    facts = client.get("/v1/facts", params={"template": "expense_ratio", "ticker": "AGTHX"})
    assert facts.status_code == 503
    assert facts.json() == _BODY
    search = client.get("/v1/search", params={"q": "expense ratio"})
    assert search.status_code == 503
    assert search.json() == _BODY


def test_a_pool_timeout_returns_503(monkeypatch):
    class Pool:
        def connect(self):
            raise PoolTimeout("pool")

    monkeypatch.setattr("app.db.get_engine", lambda: Pool())
    response = client.post("/v1/ask", json={"question": "What is the expense ratio of AGTHX?"})
    assert response.status_code == 503
    assert response.json() == _BODY


def test_an_unexpected_error_returns_500_without_the_trace(monkeypatch, caplog):
    def boom(question, conn=None, llm=None):
        raise RuntimeError("SECRET_TRACE_MARKER")

    monkeypatch.setattr("app.api.ask.answer_question", boom)
    quiet = TestClient(app, raise_server_exceptions=False)
    with caplog.at_level(logging.ERROR, logger="app.main"):
        response = quiet.post("/v1/ask", json={"question": "What is the expense ratio of AGTHX?"})
    assert response.status_code == 500
    assert response.json() == {"error": "internal_error"}
    assert "SECRET_TRACE_MARKER" not in response.text
    assert "Traceback" not in response.text
    assert "SECRET_TRACE_MARKER" in caplog.text


def test_health_stays_up_when_the_database_is_down(monkeypatch):
    _routes(monkeypatch)
    response = client.get("/v1/health")
    assert response.status_code == 200
    body = response.json()
    assert body["database"] is False
    assert body["status"] == "degraded"
